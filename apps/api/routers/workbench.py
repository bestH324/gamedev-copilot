"""工作台接口（第九步）：节点时间线、节点详情、运行链路、交付页、应用补丁。

这些接口只服务界面，不引入新的业务规则：

- 节点状态与操作可用性由 `core.nodeview` 从事件推导，前端不重复实现状态机；
- `POST /run` 等价 `gdc task run`（N1/N2/N6），失败仍由执行器写 `NodeFailed`；
- `POST /patch/apply` 把 `patch.diff` 应用到 `data/demo-repo`，三道闸门：
  工作区必须干净、`git apply --check` 通过、然后才落盘；应用成功写一条
  `DecisionRecorded` 留痕；
- `GET /delivery` 返回 PR 报告与三个效能数（耗时 / token / 评审问题）。
"""

from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends

from api.deps import (
    get_artifacts,
    get_demo_repo_path,
    get_model,
    get_retriever,
    get_state_store,
)
from api.schemas import (
    ChainNodeRun,
    DeliveryResponse,
    NodeListResponse,
    PatchApplyResponse,
    RunResponse,
)
from chain.codegen import run_codegen_chain
from chain.commit import (
    PR_MARKDOWN,
    load_commit_result,
    load_delivery_report,
    load_pull_request,
)
from chain.patches import read_task_patch
from core.artifacts import LocalArtifactStore
from core.model_client import ModelClient
from core.nodeview import (
    EfficiencySummary,
    NodeDetail,
    build_node_cards,
    build_node_detail,
    summarize_efficiency,
)
from core.patch import apply_patch_to_worktree
from core.retrieval import Retriever
from core.review import compute_review_hash
from core.statestore import StateStore
from shared.enums import EventType

router = APIRouter(prefix="/v1/tasks", tags=["workbench"])


@router.get(
    "/{task_id}/nodes",
    response_model=NodeListResponse,
    summary="节点时间线（12 个节点卡）",
)
async def list_nodes(
    task_id: UUID,
    store: Annotated[StateStore, Depends(get_state_store)],
) -> NodeListResponse:
    view = await store.replay(task_id)
    events = await store.events(task_id)
    return NodeListResponse(
        task_id=task_id,
        rev=view.rev,
        items=build_node_cards(events),
    )


@router.get(
    "/{task_id}/nodes/{node}",
    response_model=NodeDetail,
    summary="节点详情（概览/输入/输出/日志 + 可用操作）",
)
async def get_node(
    task_id: UUID,
    node: str,
    store: Annotated[StateStore, Depends(get_state_store)],
    artifacts: Annotated[LocalArtifactStore, Depends(get_artifacts)],
) -> NodeDetail:
    view = await store.replay(task_id)
    events = await store.events(task_id)
    return await build_node_detail(
        task_id,
        node,
        events=events,
        artifacts=artifacts,
        trace_id=view.trace_id,
    )


@router.post(
    "/{task_id}/run",
    response_model=RunResponse,
    summary="运行代码链路（N1/N2/N6，等价 gdc task run）",
)
async def run_codegen(
    task_id: UUID,
    store: Annotated[StateStore, Depends(get_state_store)],
    artifacts: Annotated[LocalArtifactStore, Depends(get_artifacts)],
    model: Annotated[ModelClient, Depends(get_model)],
    retriever: Annotated[Retriever, Depends(get_retriever)],
) -> RunResponse:
    result = await run_codegen_chain(
        task_id,
        store=store,
        model=model,
        artifacts=artifacts,
        retriever=retriever,
    )
    view = await store.replay(task_id)
    return RunResponse(
        task_id=task_id,
        trace_id=view.trace_id,
        state=result.state,
        rev=view.rev,
        nodes=[
            ChainNodeRun(
                node=record.node_id,
                title=record.title,
                status=record.status,
                attempts=record.attempts,
                duration_ms=record.duration_ms,
                summary=record.summary,
            )
            for record in result.nodes
        ],
        skipped=result.skipped,
        stopped_at=result.stopped_at,
        patch_ref=result.patch_ref,
    )


@router.post(
    "/{task_id}/patch/apply",
    response_model=PatchApplyResponse,
    summary="把 patch.diff 应用到 data/demo-repo 工作区",
)
async def apply_patch(
    task_id: UUID,
    store: Annotated[StateStore, Depends(get_state_store)],
    artifacts: Annotated[LocalArtifactStore, Depends(get_artifacts)],
    repo: Annotated[Path, Depends(get_demo_repo_path)],
) -> PatchApplyResponse:
    view = await store.replay(task_id)
    events = await store.events(task_id)
    patch, _ = await read_task_patch(task_id, events, artifacts)
    outcome = apply_patch_to_worktree(repo, patch)

    event_id = None
    rev = view.rev
    if outcome.applied:
        # 应用补丁是不可逆的外部副作用，必须留痕（第 5 章 DecisionRecorded）
        patch_hash = compute_review_hash(patch)
        result = await store.append(
            task_id,
            EventType.DECISION_RECORDED,
            {
                "decision": "apply_patch",
                "patch_hash": patch_hash,
                "files": list(outcome.files),
                "applied_by": "user",
            },
            actor="human",
            idempotency_key=f"{view.trace_id}:apply_patch:{patch_hash}",
        )
        event_id = result.event_id
        rev = result.rev

    return PatchApplyResponse(
        applied=outcome.applied,
        already_applied=outcome.already_applied,
        files=list(outcome.files),
        rev=rev,
        event_id=event_id,
    )


@router.get(
    "/{task_id}/delivery",
    response_model=DeliveryResponse,
    summary="交付页：交付报告 + 效能数",
)
async def get_delivery(
    task_id: UUID,
    store: Annotated[StateStore, Depends(get_state_store)],
    artifacts: Annotated[LocalArtifactStore, Depends(get_artifacts)],
) -> DeliveryResponse:
    view = await store.replay(task_id)
    events = await store.events(task_id)
    commit = await load_commit_result(task_id, artifacts)
    pr = await load_pull_request(task_id, artifacts)
    report = await load_delivery_report(task_id, artifacts)
    try:
        markdown = await artifacts.read_text(task_id, PR_MARKDOWN)
    except FileNotFoundError:
        markdown = None

    efficiency = (
        EfficiencySummary.model_validate(report.efficiency)
        if report is not None and report.efficiency
        else summarize_efficiency(events)
    )

    return DeliveryResponse(
        task_id=task_id,
        trace_id=view.trace_id,
        state=view.state,
        branch=commit.branch if commit is not None else None,
        commit=commit,
        pr=pr,
        report=report,
        markdown=markdown,
        efficiency=efficiency,
    )
