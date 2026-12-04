"""指标/归因测试共用的任务事件流构造；口径与真实执行器一致。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from core.metrics import TaskTrace
from core.replay import EventView
from shared.enums import EventType, TaskLevel, TaskState

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def _event(
    task_id,
    trace_id: str,
    rev: int,
    event_type: EventType,
    payload: dict[str, object] | None = None,
    *,
    node: str | None = None,
    attempt: int | None = None,
    at: datetime | None = None,
) -> EventView:
    return EventView(
        event_id=uuid4(),
        task_id=task_id,
        rev=rev,
        type=event_type.value,
        payload=payload or {},
        actor="test",
        trace_id=trace_id,
        created_at=at or T0 + timedelta(seconds=rev * 10),
        node_id=node,
        attempt=attempt,
    )


def make_trace(
    events: list[EventView],
    *,
    task_id,
    trace_id: str,
    state: TaskState,
    level: TaskLevel,
    created_at: datetime = T0,
) -> TaskTrace:
    return TaskTrace(
        task_id=task_id,
        trace_id=trace_id,
        title="修复技能冷却负值",
        level=level,
        state=state,
        created_at=created_at,
        events=tuple(events),
    )


def delivered_trace(
    *,
    task_id=None,
    trace_id: str = "GDC-TASK-TEST-OK",
    verdict: str = "approve",
    review_attempt: int = 1,
    level: TaskLevel = TaskLevel.L2,
) -> TaskTrace:
    task_id = task_id or uuid4()
    events = [
        _event(task_id, trace_id, 1, EventType.TASK_CREATED, at=T0),
        _event(task_id, trace_id, 2, EventType.NODE_STARTED, {"node": "N1"}, node="N1", attempt=1),
        _event(
            task_id,
            trace_id,
            3,
            EventType.NODE_COMPLETED,
            {"node": "N1", "facts": {}, "metrics": {"duration_ms": 1000}},
            node="N1",
            attempt=1,
        ),
        _event(task_id, trace_id, 4, EventType.NODE_STARTED, {"node": "N2"}, node="N2", attempt=1),
        _event(
            task_id,
            trace_id,
            5,
            EventType.NODE_COMPLETED,
            {"node": "N2", "facts": {}, "metrics": {"duration_ms": 2000}},
            node="N2",
            attempt=1,
        ),
        _event(
            task_id,
            trace_id,
            6,
            EventType.NODE_STARTED,
            {"node": "R6"},
            node="R6",
            attempt=review_attempt,
        ),
        _event(
            task_id,
            trace_id,
            7,
            EventType.NODE_COMPLETED,
            {
                "node": "R6",
                "facts": {"verdict": verdict, "issues": []},
                "metrics": {"duration_ms": 500},
            },
            node="R6",
            attempt=review_attempt,
        ),
        _event(task_id, trace_id, 8, EventType.NODE_STARTED, {"node": "G2"}, node="G2", attempt=1),
        _event(
            task_id,
            trace_id,
            9,
            EventType.NODE_COMPLETED,
            {
                "node": "G2",
                "facts": {"verdict": "pass", "blocking_issues": []},
                "metrics": {"duration_ms": 200},
            },
            node="G2",
            attempt=1,
        ),
        _event(
            task_id,
            trace_id,
            10,
            EventType.CHAIN_RESULT_PROMOTED,
            {"chain_id": "chain.commit", "stage": "delivered"},
            at=T0 + timedelta(minutes=11),
        ),
    ]
    return make_trace(
        events,
        task_id=task_id,
        trace_id=trace_id,
        state=TaskState.DELIVERED,
        level=level,
    )


def failed_trace(
    *,
    task_id=None,
    trace_id: str = "GDC-TASK-TEST-FAIL",
    node: str = "N2",
    error_class: str = "ModelSchemaError",
    level: TaskLevel = TaskLevel.L2,
) -> TaskTrace:
    task_id = task_id or uuid4()
    events = [
        _event(task_id, trace_id, 1, EventType.TASK_CREATED, at=T0),
        _event(task_id, trace_id, 2, EventType.NODE_STARTED, {"node": "N1"}, node="N1", attempt=1),
        _event(
            task_id,
            trace_id,
            3,
            EventType.NODE_COMPLETED,
            {"node": "N1", "facts": {}, "metrics": {"duration_ms": 800}},
            node="N1",
            attempt=1,
        ),
        _event(task_id, trace_id, 4, EventType.NODE_STARTED, {"node": node}, node=node, attempt=1),
        _event(
            task_id,
            trace_id,
            5,
            EventType.NODE_FAILED,
            {"node": node, "error_class": error_class, "message": "失败"},
            node=node,
            attempt=1,
            at=T0 + timedelta(minutes=5),
        ),
    ]
    return make_trace(
        events,
        task_id=task_id,
        trace_id=trace_id,
        state=TaskState.FAILED,
        level=level,
    )


def gate_blocked_trace(
    *,
    check: str = "meta_check",
    task_id=None,
    trace_id: str = "GDC-TASK-TEST-GATE",
    level: TaskLevel = TaskLevel.L2,
) -> TaskTrace:
    task_id = task_id or uuid4()
    events = [
        _event(task_id, trace_id, 1, EventType.TASK_CREATED, at=T0),
        _event(task_id, trace_id, 2, EventType.NODE_STARTED, {"node": "N6"}, node="N6", attempt=1),
        _event(
            task_id,
            trace_id,
            3,
            EventType.NODE_COMPLETED,
            {"node": "N6", "facts": {}, "metrics": {"duration_ms": 700}},
            node="N6",
            attempt=1,
        ),
        _event(task_id, trace_id, 4, EventType.NODE_STARTED, {"node": "G2"}, node="G2", attempt=1),
        _event(
            task_id,
            trace_id,
            5,
            EventType.NODE_COMPLETED,
            {
                "node": "G2",
                "status": "blocked",
                "facts": {
                    "verdict": "block",
                    "blocking_issues": [{"check": check, "message": "阻断"}],
                },
                "metrics": {"duration_ms": 300},
            },
            node="G2",
            attempt=1,
            at=T0 + timedelta(minutes=4),
        ),
    ]
    return make_trace(
        events,
        task_id=task_id,
        trace_id=trace_id,
        state=TaskState.RUNNING,
        level=level,
    )


def running_trace(
    *,
    task_id=None,
    trace_id: str = "GDC-TASK-TEST-RUN",
    level: TaskLevel = TaskLevel.L2,
) -> TaskTrace:
    task_id = task_id or uuid4()
    events = [
        _event(task_id, trace_id, 1, EventType.TASK_CREATED, at=T0),
        _event(task_id, trace_id, 2, EventType.NODE_STARTED, {"node": "N1"}, node="N1", attempt=1),
    ]
    return make_trace(
        events,
        task_id=task_id,
        trace_id=trace_id,
        state=TaskState.RUNNING,
        level=level,
    )
