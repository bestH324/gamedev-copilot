from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from core.replay import EventView, fold_events
from shared.enums import EventType, TaskLevel, TaskState

TASK_ID = UUID("8c1d2a44-5e6f-4a0b-9d21-c3b7e8f0a412")
TRACE_ID = "GDC-TASK-8C1D2A44-a1b2c3d"
CREATED_AT = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)

CREATED_PAYLOAD = {
    "project_id": "5e1d2a44-5e6f-4a0b-9d21-c3b7e8f0a413",
    "task_no": "TASK-8C1D2A44",
    "title": "修复技能冷却负值导致的空引用",
    "requirement": "技能冷却为负时读取剩余时间会空引用",
    "level": "L2",
    "level_source": "rule:default_l2",
    "external_ref": None,
}


def _event(rev: int, event_type: EventType, payload: dict | None = None) -> EventView:
    return EventView(
        event_id=uuid4(),
        task_id=TASK_ID,
        rev=rev,
        type=event_type.value,
        payload=payload or {},
        actor="manager",
        trace_id=TRACE_ID,
        created_at=CREATED_AT,
    )


def test_fold_task_created_gives_pending_rev1() -> None:
    view = fold_events([_event(1, EventType.TASK_CREATED, CREATED_PAYLOAD)])

    assert view.task_id == TASK_ID
    assert view.task_no == "TASK-8C1D2A44"
    assert view.title == CREATED_PAYLOAD["title"]
    assert view.level is TaskLevel.L2
    assert view.state is TaskState.PENDING
    assert view.rev == 1
    assert view.event_count == 1
    assert view.context == {}


def test_fold_context_update_merges_without_state_change() -> None:
    events = [
        _event(1, EventType.TASK_CREATED, CREATED_PAYLOAD),
        _event(2, EventType.TASK_CONTEXT_UPDATED, {"patch": {"engine": "unity"}}),
        _event(
            3,
            EventType.TASK_CONTEXT_UPDATED,
            {"patch": {"engine": "unity-2022.3", "module": "battle"}},
        ),
    ]

    view = fold_events(events)

    assert view.state is TaskState.PENDING
    assert view.rev == 3
    assert view.event_count == 3
    assert view.context == {"engine": "unity-2022.3", "module": "battle"}


def test_fold_node_lifecycle_transitions() -> None:
    events = [
        _event(1, EventType.TASK_CREATED, CREATED_PAYLOAD),
        _event(2, EventType.PLAN_GENERATED, {"nodes": ["N1", "N2", "N6"]}),
        _event(3, EventType.NODE_STARTED, {"node": "N1"}),
        _event(4, EventType.NODE_COMPLETED, {"node": "N1"}),
    ]

    view = fold_events(events)

    assert view.state is TaskState.RUNNING
    assert view.rev == 4

    failed = fold_events([*events, _event(5, EventType.NODE_FAILED, {"node": "N2"})])
    assert failed.state is TaskState.FAILED


def test_fold_rejects_empty_stream() -> None:
    with pytest.raises(ValueError):
        fold_events([])


def test_fold_rejects_stream_not_started_by_task_created() -> None:
    with pytest.raises(ValueError):
        fold_events([_event(1, EventType.NODE_STARTED, {"node": "N1"})])
