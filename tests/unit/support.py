"""测试替身：不连数据库的 StateStore，按真实规则折叠事件。"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from core.events import validate_event_payload
from core.replay import EventView, TaskView, fold_events
from core.statestore import AppendResult, ProjectView, TaskSummaryView
from shared.enums import EventType

TASK_ID = UUID("8c1d2a44-5e6f-4a0b-9d21-c3b7e8f0a412")
PROJECT_ID = UUID("5e1d2a44-5e6f-4a0b-9d21-c3b7e8f0a413")
TRACE_ID = "GDC-TASK-8C1D2A44-a1b2c3d"
CREATED_AT = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)

CREATED_PAYLOAD = {
    "project_id": str(PROJECT_ID),
    "task_no": "TASK-8C1D2A44",
    "title": "修复技能冷却负值导致的空引用",
    "requirement": "技能冷却为负时读取剩余时间会空引用",
    "level": "L2",
    "level_source": "rule:default_l2",
    "external_ref": None,
}


def _created_event() -> EventView:
    return EventView(
        event_id=uuid4(),
        task_id=TASK_ID,
        rev=1,
        type=EventType.TASK_CREATED.value,
        payload=CREATED_PAYLOAD,
        actor="manager",
        trace_id=TRACE_ID,
        created_at=CREATED_AT,
    )


class FakeStateStore:
    def __init__(self) -> None:
        self.events_log: list[EventView] = [_created_event()]
        # 与真实 StateStore 对齐：同一 idempotency_key 只落一条事件
        self._idempotency: dict[str, EventView] = {}

    async def replay(self, task_id: UUID, at_rev: int | None = None) -> TaskView:
        events = self.events_log
        if at_rev is not None:
            events = [event for event in events if event.rev <= at_rev]
        return fold_events(events)

    async def events(self, task_id: UUID, *, after_rev: int = 0) -> list[EventView]:
        return [event for event in self.events_log if event.rev > after_rev]

    async def list_projects(self) -> list[ProjectView]:
        return [
            ProjectView(
                project_id=PROJECT_ID,
                key="demo",
                name="Demo 项目",
                engine="unity",
                engine_version="2022.3.45f1",
                current_version=None,
            )
        ]

    async def list_tasks(
        self,
        *,
        project_id: UUID | None = None,
        state: Any = None,
        query: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[TaskSummaryView], int]:
        view = await self.replay(TASK_ID)
        if project_id is not None and view.project_id != project_id:
            return [], 0
        if state is not None and view.state != state:
            return [], 0
        if query:
            needle = query.strip().lower()
            haystack = (
                f"{view.title} {view.trace_id} {view.task_id} {view.task_no}".lower()
            )
            if needle not in haystack:
                return [], 0
        item = TaskSummaryView(
            task_id=view.task_id,
            project_id=view.project_id,
            task_no=view.task_no,
            title=view.title,
            level=view.level,
            state=view.state,
            rev=view.rev,
            trace_id=view.trace_id,
            created_at=view.created_at,
            updated_at=view.created_at,
        )
        return [item][offset : offset + limit], 1

    async def append(
        self,
        task_id: UUID,
        event_type: EventType,
        payload: dict[str, Any],
        *,
        actor: str = "manager",
        base_rev: int | None = None,
        idempotency_key: str | None = None,
        chain_id: str | None = None,
        node_id: str | None = None,
        attempt: int | None = None,
    ) -> AppendResult:
        if idempotency_key is not None:
            existing_event = self._idempotency.get(idempotency_key)
            if existing_event is not None:
                return AppendResult(
                    event_id=existing_event.event_id,
                    rev=existing_event.rev,
                    created=False,
                )
        rev = self.events_log[-1].rev + 1
        event = EventView(
            event_id=uuid4(),
            task_id=task_id,
            rev=rev,
            type=event_type.value,
            payload=validate_event_payload(event_type, payload),
            actor=actor,
            trace_id=TRACE_ID,
            created_at=CREATED_AT,
            chain_id=chain_id,
            node_id=node_id,
            attempt=attempt,
        )
        self.events_log.append(event)
        if idempotency_key is not None:
            self._idempotency[idempotency_key] = event
        return AppendResult(event_id=event.event_id, rev=rev, created=True)


def event_types(store: FakeStateStore) -> list[str]:
    return [event.type for event in store.events_log]
