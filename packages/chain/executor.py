"""节点执行器：顺序跑、写事件、失败重试一次（第 16.2 章第四步）。

执行器只管生命周期，不判断节点内部逻辑：
- 每个节点先写 `NodeStarted(attempt=N)`，再执行；
- 失败写 `NodeFailed`，同一节点最多 attempt=2；
- 成功写 `NodeCompleted`，附带产物引用、证据与耗时/ token。
同一个 `task_id` 的事件 rev 由 StateStore 串行分配，执行器不持有状态。
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from time import perf_counter
from typing import Any
from uuid import UUID

from chain.state import ChainState, CodegenNode
from core.artifacts import ArtifactRef
from core.events import NodeCompletedPayload, NodeFailedPayload, NodeStartedPayload
from core.statestore import AppendResult, StateStore
from shared.enums import EventType

logger = logging.getLogger(__name__)

_MAX_ERROR_LENGTH = 2000


@dataclass(frozen=True)
class NodeRunRecord:
    node_id: str
    title: str
    status: str
    attempts: int
    rev: int
    summary: str
    duration_ms: int
    artifacts: list[ArtifactRef] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)


class NodeExecutionError(Exception):
    """节点重试后仍失败；任务已写 NodeFailed，状态为 FAILED。"""

    def __init__(
        self,
        task_id: UUID,
        node_id: str,
        attempts: int,
        message: str,
        cause: Exception | None = None,
    ) -> None:
        super().__init__(f"节点 {node_id} 连续 {attempts} 次失败：{message}")
        self.task_id = task_id
        self.node_id = node_id
        self.attempts = attempts
        self.message = message
        self.cause = cause


class NodeExecutor:
    def __init__(
        self,
        store: StateStore,
        *,
        chain_id: str,
        max_attempts: int = 2,
        attempt_offsets: Mapping[str, int] | None = None,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts 至少为 1")
        self._store = store
        self._chain_id = chain_id
        self._max_attempts = max_attempts
        # 重试时从历史 attempt 继续编号；首跑为空，attempt 从 1 开始
        self._attempt_offsets = dict(attempt_offsets or {})

    async def run(
        self,
        task_id: UUID,
        nodes: list[CodegenNode],
        state: ChainState,
    ) -> list[NodeRunRecord]:
        records: list[NodeRunRecord] = []
        for node in nodes:
            records.append(await self._run_node(task_id, node, state))
        return records

    async def _run_node(
        self,
        task_id: UUID,
        node: CodegenNode,
        state: ChainState,
    ) -> NodeRunRecord:
        offset = self._attempt_offsets.get(node.node_id, 0)
        for attempt in range(1, self._max_attempts + 1):
            attempt_no = offset + attempt
            await self._append(
                task_id,
                EventType.NODE_STARTED,
                NodeStartedPayload(node=node.node_id, title=node.title).model_dump(mode="json"),
                node.node_id,
                attempt_no,
            )
            started_at = perf_counter()
            try:
                product = await node.run(state)
                if product.node != node.node_id:
                    raise ValueError(
                        f"节点产物归属错误：{product.node} != {node.node_id}"
                    )
            except Exception as exc:  # noqa: BLE001 - 节点失败要转事件并决定是否重试
                duration_ms = int((perf_counter() - started_at) * 1000)
                message = _short_error(exc)
                await self._append(
                    task_id,
                    EventType.NODE_FAILED,
                    NodeFailedPayload(
                        node=node.node_id,
                        error_class=type(exc).__name__,
                        message=message,
                        retryable=attempt < self._max_attempts,
                    ).model_dump(mode="json"),
                    node.node_id,
                    attempt_no,
                )
                if attempt >= self._max_attempts:
                    raise NodeExecutionError(
                        task_id, node.node_id, attempt_no, message, cause=exc
                    ) from exc
                logger.warning(
                    "node %s attempt %d failed (%s), retrying",
                    node.node_id,
                    attempt_no,
                    message,
                )
                continue

            duration_ms = int((perf_counter() - started_at) * 1000)
            metrics = {
                **product.metrics,
                "duration_ms": duration_ms,
                "attempts": attempt_no,
            }
            completed = await self._append(
                task_id,
                EventType.NODE_COMPLETED,
                NodeCompletedPayload(
                    node=node.node_id,
                    status=product.status,
                    summary=product.summary,
                    artifacts=product.artifacts,
                    evidence=product.evidence,
                    facts=product.facts,
                    metrics=metrics,
                    reuse_hint=product.reuse_hint,
                ).model_dump(mode="json"),
                node.node_id,
                attempt_no,
            )
            return NodeRunRecord(
                node_id=node.node_id,
                title=node.title,
                status=product.status.value,
                attempts=attempt_no,
                rev=completed.rev,
                summary=product.summary,
                duration_ms=duration_ms,
                artifacts=list(product.artifacts),
                metrics=metrics,
            )

        # 逻辑上不可达：range 最后一项必 continue 或 raise
        raise AssertionError("节点执行器循环异常结束")

    async def _append(
        self,
        task_id: UUID,
        event_type: EventType,
        payload: dict[str, Any],
        node_id: str,
        attempt: int,
    ) -> AppendResult:
        return await self._store.append(
            task_id,
            event_type,
            payload,
            actor=f"node.{node_id}",
            chain_id=self._chain_id,
            node_id=node_id,
            attempt=attempt,
        )


def _short_error(exc: Exception) -> str:
    message = str(exc).strip() or exc.__class__.__name__
    return message[:_MAX_ERROR_LENGTH]
