"""界面操作（第九步）：重试节点 / 跳过节点。

两个操作都只通过 `StateStore` 写事件，不直接改任务投影：

- **重试**：按节点所在链路从该节点起重跑（上游复用已落盘产物），失败重试
  仍由 `NodeExecutor` 负责；节点 attempt 从历史值继续编号。
- **跳过**：写一条 `DecisionRecorded(decision=skip_node)`，C-Code 链路据此停在
  该节点、下游降级；评审/提交链路需要它时必须先重试。跳过必须带理由，
  否则会变成绕过质量门禁的快捷键（第 12.15.6 章）。
"""

from dataclasses import dataclass
from uuid import UUID

from chain.codegen import run_codegen_chain
from chain.commit import run_commit_chain
from chain.executor import NodeRunRecord
from chain.review import run_review_chain
from core.artifacts import ArtifactStore
from core.commit import CommitWorkspace
from core.errors import NodeActionError
from core.model_client import ModelClient
from core.nodeview import get_node, node_status, skip_decision
from core.retrieval import Retriever
from core.statestore import StateStore
from shared.enums import EventType, NodeStatus, TaskState

# 允许"跳过"的节点状态：待执行 / 失败 / 等待人工（第 12.15.6 章）
_SKIPPABLE = {
    NodeStatus.PENDING.value,
    NodeStatus.FAILED.value,
    NodeStatus.BLOCKED.value,
}


@dataclass(frozen=True)
class RetryOutcome:
    node: str
    rev: int
    state: TaskState
    summary: str
    nodes: tuple[NodeRunRecord, ...] = ()


@dataclass(frozen=True)
class SkipOutcome:
    node: str
    rev: int
    event_id: UUID
    created: bool
    reason: str


async def retry_node(
    task_id: UUID,
    node: str,
    *,
    store: StateStore,
    artifacts: ArtifactStore,
    model: ModelClient,
    retriever: Retriever | None,
    workspace: CommitWorkspace,
    warning_threshold: int = 5,
) -> RetryOutcome:
    """从指定节点起重跑所在链路；返回本次真正执行的节点记录。"""
    spec = get_node(node)
    if spec.chain == "codegen":
        codegen = await run_codegen_chain(
            task_id,
            store=store,
            model=model,
            artifacts=artifacts,
            retriever=retriever,
            force_from=node,
        )
        records = codegen.nodes
    elif spec.chain == "review":
        review = await run_review_chain(
            task_id,
            store=store,
            artifacts=artifacts,
            warning_threshold=warning_threshold,
            force_from=node,
        )
        records = review.nodes
    else:
        commit = await run_commit_chain(
            task_id,
            store=store,
            artifacts=artifacts,
            workspace=workspace,
            force_from=node,
        )
        records = commit.nodes

    view = await store.replay(task_id)
    summary = "；".join(
        f"{record.node_id} {record.status} {record.duration_ms}ms" for record in records
    )
    return RetryOutcome(
        node=node,
        rev=view.rev,
        state=view.state,
        summary=summary or f"{node} 已是最新，无需重跑",
        nodes=tuple(records),
    )


async def skip_node(
    task_id: UUID,
    node: str,
    reason: str,
    *,
    store: StateStore,
) -> SkipOutcome:
    """标记跳过；必须带理由，重复跳过返回首次事件（幂等）。"""
    get_node(node)
    text = reason.strip()
    if not text:
        raise NodeActionError("跳过节点必须填写理由（用于审计与门禁豁免追踪）")

    view = await store.replay(task_id)
    events = await store.events(task_id)
    status = node_status(events, node)

    if status == NodeStatus.SKIPPED.value:
        decision = skip_decision(events, node)
        if decision is None:
            raise NodeActionError("节点状态与跳过记录不一致，请刷新后重试")
        return SkipOutcome(
            node=node,
            rev=decision.rev,
            event_id=decision.event_id,
            created=False,
            reason=str(decision.payload.get("reason", text)),
        )

    if status not in _SKIPPABLE:
        raise NodeActionError(f"节点 {node} 当前状态为 {status}，不允许跳过")

    result = await store.append(
        task_id,
        EventType.DECISION_RECORDED,
        {
            "decision": "skip_node",
            "node": node,
            "reason": text,
            "skipped_by": "user",
        },
        actor="human",
        node_id=node,
        idempotency_key=f"{view.trace_id}:skip_node:{node}:r{view.rev}",
    )
    return SkipOutcome(
        node=node,
        rev=result.rev,
        event_id=result.event_id,
        created=result.created,
        reason=text,
    )


__all__ = ["RetryOutcome", "SkipOutcome", "retry_node", "skip_node"]
