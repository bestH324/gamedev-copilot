"""任务接口（第 15.5.2 章）：创建、详情、通用命令。

创建：写 tasks + TaskCreated 事件；Idempotency-Key 命中返回原结果。
详情：读事件流重放出 state / rev（tasks.state 只是投影）。
命令：当前只开 UpdateTaskContext，用于演示 base_rev 乐观锁（409）。
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response, status

from api.deps import get_state_store
from api.schemas import CommandRequest, CommandResponse, CreateTaskRequest, TaskResponse
from core.statestore import StateStore
from core.tasks import TaskSpec
from shared.enums import EventType

router = APIRouter(prefix="/v1/tasks", tags=["tasks"])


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


@router.post("/{task_id}/commands", response_model=CommandResponse)
async def run_command(
    task_id: UUID,
    payload: CommandRequest,
    store: Annotated[StateStore, Depends(get_state_store)],
) -> CommandResponse:
    # 新命令按第 5.4 章加到这里；当前只有上下文更新
    result = await store.append(
        task_id,
        EventType.TASK_CONTEXT_UPDATED,
        {"patch": payload.payload},
        base_rev=payload.base_rev,
        idempotency_key=payload.idempotency_key,
    )
    return CommandResponse(accepted=True, rev=result.rev, event_id=result.event_id)
