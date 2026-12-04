"""状态回放：把事件流折成只读视图（第 5.3 章 StateView）。

事件是唯一事实源；tasks.state 只是投影，读路径以本模块的重放结果为准。
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from core.events import TaskCreatedPayload
from shared.enums import EventType, TaskLevel, TaskState


@dataclass(frozen=True)
class EventView:
    event_id: UUID
    task_id: UUID
    rev: int
    type: str
    payload: Mapping[str, Any]
    actor: str
    trace_id: str
    created_at: datetime
    chain_id: str | None = None
    node_id: str | None = None
    attempt: int | None = None


@dataclass(frozen=True)
class TaskView:
    task_id: UUID
    project_id: UUID
    task_no: str
    trace_id: str
    title: str
    requirement: str
    level: TaskLevel
    level_source: str
    state: TaskState
    rev: int
    context: Mapping[str, Any]
    created_at: datetime
    event_count: int
    external_ref: str | None = None


# 状态机里"由事件直接决定"的那部分（第 5.5 章）；其余事件不改变状态
STATE_AFTER_EVENT: dict[EventType, TaskState] = {
    EventType.TASK_CREATED: TaskState.PENDING,
    EventType.PLAN_GENERATED: TaskState.PLANNED,
    EventType.NODE_STARTED: TaskState.RUNNING,
    EventType.NODE_FAILED: TaskState.FAILED,
    # 第八步：提交链路完成、PR 已建 → DELIVERED（半终态，合入才 SUCCEEDED）。
    # Demo 只有 chain.commit 会在 G6 之后发这条事件，其他链路不发。
    EventType.CHAIN_RESULT_PROMOTED: TaskState.DELIVERED,
}


def state_after(event_type: EventType, current: TaskState) -> TaskState:
    return STATE_AFTER_EVENT.get(event_type, current)


def fold_events(events: Sequence[EventView]) -> TaskView:
    """按 rev 顺序折叠事件流；空流或缺 TaskCreated 视为数据损坏。"""
    if not events:
        raise ValueError("空事件流：任务至少应有一条 TaskCreated")

    first = events[0]
    if first.type != EventType.TASK_CREATED.value:
        raise ValueError(f"事件流首条不是 TaskCreated：{first.type}")

    created = TaskCreatedPayload.model_validate(first.payload)
    state = TaskState.PENDING
    context: dict[str, Any] = {}

    for event in events:
        event_type = EventType(event.type)
        state = state_after(event_type, state)
        if event_type is EventType.TASK_CONTEXT_UPDATED:
            patch = event.payload.get("patch")
            if isinstance(patch, Mapping):
                context.update(patch)

    last = events[-1]
    return TaskView(
        task_id=first.task_id,
        project_id=created.project_id,
        task_no=created.task_no,
        trace_id=first.trace_id,
        title=created.title,
        requirement=created.requirement,
        level=created.level,
        level_source=created.level_source,
        state=state,
        rev=last.rev,
        context=context,
        created_at=first.created_at,
        event_count=len(events),
        external_ref=created.external_ref,
    )
