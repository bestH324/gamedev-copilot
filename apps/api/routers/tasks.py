"""任务接口（第 15.5.2 章）：列表、创建、详情、事件、通用命令。

创建：写 tasks + TaskCreated 事件；Idempotency-Key 命中返回原结果。
详情：读事件流重放出 state / rev（tasks.state 只是投影）。
列表：左栏任务列表，支持状态筛选与 TraceID / 标题搜索（第 12.4 章）。
命令：`UpdateTaskContext`（原有）、`RetryNode` / `SkipNode`（第九步界面操作）。
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response, status
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError

from api.deps import (
    get_artifacts,
    get_commit_workspace,
    get_model,
    get_retriever,
    get_state_store,
)
from api.schemas import (
    CommandRequest,
    CommandResponse,
    CreateTaskRequest,
    RetryNodePayload,
    SkipNodePayload,
    TaskEventItem,
    TaskEventsResponse,
    TaskListResponse,
    TaskResponse,
    TaskSummary,
)
from chain.ops import retry_node, skip_node
from core.artifacts import LocalArtifactStore
from core.commit import CommitWorkspace
from core.model_client import ModelClient
from core.retrieval import Retriever
from core.statestore import StateStore
from core.tasks import TaskSpec
from shared.enums import EventType, TaskState
from shared.settings import get_settings

router = APIRouter(prefix="/v1/tasks", tags=["tasks"])


@router.get("", response_model=TaskListResponse, summary="任务列表（搜索/筛选/分页）")
async def list_tasks(
    store: Annotated[StateStore, Depends(get_state_store)],
    state_filter: Annotated[TaskState | None, Query(alias="state")] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    project_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> TaskListResponse:
    items, total = await store.list_tasks(
        project_id=project_id,
        state=state_filter,
        query=q,
        limit=limit,
        offset=offset,
    )
    return TaskListResponse(
        items=[TaskSummary.from_view(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("", status_code=status.HTTP_201_CREATED, response_model=TaskResponse)
async def create_task(
    payload: CreateTaskRequest,
    response: Response,
    store: Annotated[StateStore, Depends(get_state_store)],
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", max_length=200)
    ] = None,
) -> TaskResponse:
    spec = TaskSpec(**payload.model_dump())
    result = await store.create_task(spec, idempotency_key=idempotency_key)
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return TaskResponse.from_view(result.view)


@router.get("/{task_id}", response_model=TaskResponse)
async def get_task(
    task_id: UUID,
    store: Annotated[StateStore, Depends(get_state_store)],
) -> TaskResponse:
    view = await store.replay(task_id)
    return TaskResponse.from_view(view)


@router.get(
    "/{task_id}/events",
    response_model=TaskEventsResponse,
    summary="事件流（时间线与日志）",
)
async def list_events(
    task_id: UUID,
    store: Annotated[StateStore, Depends(get_state_store)],
    after_rev: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=2000)] = 500,
) -> TaskEventsResponse:
    view = await store.replay(task_id)
    events = await store.events(task_id, after_rev=after_rev)
    return TaskEventsResponse(
        task_id=task_id,
        rev=view.rev,
        items=[TaskEventItem.from_event(event) for event in events[:limit]],
    )


@router.post("/{task_id}/commands", response_model=CommandResponse)
async def run_command(
    task_id: UUID,
    payload: CommandRequest,
    store: Annotated[StateStore, Depends(get_state_store)],
    artifacts: Annotated[LocalArtifactStore, Depends(get_artifacts)],
    model: Annotated[ModelClient, Depends(get_model)],
    retriever: Annotated[Retriever, Depends(get_retriever)],
    workspace: Annotated[CommitWorkspace, Depends(get_commit_workspace)],
) -> CommandResponse:
    if payload.command == "UpdateTaskContext":
        result = await store.append(
            task_id,
            EventType.TASK_CONTEXT_UPDATED,
            {"patch": payload.payload},
            base_rev=payload.base_rev,
            idempotency_key=payload.idempotency_key,
        )
        return CommandResponse(accepted=True, rev=result.rev, event_id=result.event_id)

    if payload.command == "RetryNode":
        retry = _parse_retry(payload.payload)
        outcome = await retry_node(
            task_id,
            retry.node,
            store=store,
            artifacts=artifacts,
            model=model,
            retriever=retriever,
            workspace=workspace,
            warning_threshold=get_settings().review_warning_threshold,
        )
        return CommandResponse(
            accepted=True,
            rev=outcome.rev,
            summary=outcome.summary,
            state=outcome.state,
        )

    skip = _parse_skip(payload.payload)
    skip_outcome = await skip_node(task_id, skip.node, skip.reason, store=store)
    view = await store.replay(task_id)
    return CommandResponse(
        accepted=True,
        rev=skip_outcome.rev,
        event_id=skip_outcome.event_id,
        summary=f"已跳过 {skip_outcome.node}：{skip_outcome.reason}",
        state=view.state,
    )


def _parse_retry(payload: dict[str, object]) -> RetryNodePayload:
    """命令 payload 的校验错误要落成统一 422 信封，而不是 500。"""
    try:
        return RetryNodePayload.model_validate(payload)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc


def _parse_skip(payload: dict[str, object]) -> SkipNodePayload:
    try:
        return SkipNodePayload.model_validate(payload)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc
