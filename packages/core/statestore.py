"""StateStore：事件的唯一写入口，视图的唯一读入口（第 5.3 / 5.6 章）。

写：追加事件 + 维护 tasks 投影（state / rev / updated_at），三件事同一事务。
读：按 task_id 取事件流，折叠成 TaskView。

并发：单写者模型下不对任务加分布式锁，用 `SELECT ... FOR UPDATE` 行锁串行化
同一任务的追加；`base_rev` 不匹配抛 RevisionConflict；`idempotency_key` 命中
直接返回首次结果，不重复追加。
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.db import get_session_factory
from core.errors import ProjectNotFound, RevisionConflict, TaskNotFound
from core.events import TaskCreatedPayload, validate_event_payload
from core.models import Project, Task, TaskEvent
from core.replay import EventView, TaskView, fold_events, state_after
from core.tasks import (
    TaskSpec,
    make_idempotency_key,
    make_task_no,
    make_trace_id,
    resolve_level,
)
from shared.enums import EventType, TaskState


@dataclass(frozen=True)
class CreateResult:
    view: TaskView
    created: bool


@dataclass(frozen=True)
class AppendResult:
    event_id: UUID
    rev: int
    created: bool


class StateStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession] | None = None) -> None:
        self._session_factory = session_factory or get_session_factory()

    async def create_task(
        self,
        spec: TaskSpec,
        *,
        actor: str = "manager",
        idempotency_key: str | None = None,
    ) -> CreateResult:
        """创建任务：一条 tasks + 一条 TaskCreated 事件。"""
        async with self._session_factory() as session:
            if idempotency_key is not None:
                existing = await self._find_event(session, idempotency_key)
                if existing is not None:
                    view = await self._replay_in(session, existing.task_id)
                    return CreateResult(view=view, created=False)

            if not await self._project_exists(session, spec.project_id):
                raise ProjectNotFound(spec.project_id)

            task_id = uuid4()
            task_no = make_task_no(task_id)
            trace_id = make_trace_id(task_no, spec.requirement)
            level, level_source = resolve_level(spec)
            key = idempotency_key or f"{trace_id}:{EventType.TASK_CREATED.value}"
            payload = TaskCreatedPayload(
                project_id=spec.project_id,
                task_no=task_no,
                title=spec.title,
                requirement=spec.requirement,
                level=level,
                level_source=level_source,
                external_ref=spec.external_ref,
            )

            task = Task(
                id=task_id,
                project_id=spec.project_id,
                external_ref=spec.external_ref,
                title=spec.title,
                requirement=spec.requirement,
                level=level.value,
                level_source=level_source,
                state=TaskState.PENDING.value,
                trace_id=trace_id,
                rev=1,
                created_by=actor,
            )
            session.add(task)
            await session.flush()
            session.add(
                TaskEvent(
                    task_id=task_id,
                    rev=1,
                    type=EventType.TASK_CREATED.value,
                    base_rev=0,
                    idempotency_key=key,
                    payload=payload.model_dump(mode="json"),
                    actor=actor,
                    trace_id=trace_id,
                )
            )

            try:
                await session.commit()
            except IntegrityError:
                # 同一幂等键的并发创建：回滚后返回先写入的那条
                await session.rollback()
                if idempotency_key is not None:
                    existing = await self._find_event(session, idempotency_key)
                    if existing is not None:
                        view = await self._replay_in(session, existing.task_id)
                        return CreateResult(view=view, created=False)
                raise

            view = await self._replay_in(session, task_id)
            return CreateResult(view=view, created=True)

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
        """追加一条事件；返回 rev 与 event_id，不返回完整视图。"""
        normalized = validate_event_payload(event_type, payload)

        async with self._session_factory() as session:
            if idempotency_key is not None:
                existing = await self._find_event(session, idempotency_key)
                if existing is not None:
                    return AppendResult(
                        event_id=existing.event_id,
                        rev=existing.rev,
                        created=False,
                    )

            task = await session.get(Task, task_id, with_for_update=True)
            if task is None:
                raise TaskNotFound(task_id)
            if base_rev is not None and task.rev != base_rev:
                raise RevisionConflict(
                    task_id,
                    expected=base_rev,
                    current=task.rev,
                    trace_id=task.trace_id,
                )

            previous_rev = task.rev
            task.rev = previous_rev + 1
            task.state = state_after(event_type, TaskState(task.state)).value
            task.updated_at = datetime.now(UTC)
            key = idempotency_key or make_idempotency_key(
                task.trace_id, event_type.value, task.rev
            )

            event = TaskEvent(
                task_id=task_id,
                rev=task.rev,
                type=event_type.value,
                base_rev=previous_rev,
                idempotency_key=key,
                payload=normalized,
                actor=actor,
                trace_id=task.trace_id,
                chain_id=chain_id,
                node_id=node_id,
                attempt=attempt,
            )
            session.add(event)

            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                if idempotency_key is not None:
                    existing = await self._find_event(session, idempotency_key)
                    if existing is not None:
                        return AppendResult(
                            event_id=existing.event_id,
                            rev=existing.rev,
                            created=False,
                        )
                current = await self._current_rev(session, task_id)
                if current is None:
                    raise TaskNotFound(task_id) from None
                raise RevisionConflict(
                    task_id,
                    expected=previous_rev,
                    current=current,
                ) from None

            return AppendResult(event_id=event.event_id, rev=event.rev, created=True)

    async def replay(self, task_id: UUID, at_rev: int | None = None) -> TaskView:
        async with self._session_factory() as session:
            return await self._replay_in(session, task_id, at_rev)

    async def events(self, task_id: UUID, *, after_rev: int = 0) -> list[EventView]:
        """按 rev 升序读取事件流；给节点执行器判断"哪些节点已完成"。"""
        async with self._session_factory() as session:
            rows = (
                await session.scalars(
                    select(TaskEvent)
                    .where(TaskEvent.task_id == task_id, TaskEvent.rev > after_rev)
                    .order_by(TaskEvent.rev)
                )
            ).all()
            if not rows and after_rev == 0:
                exists = await session.scalar(select(Task.id).where(Task.id == task_id))
                if exists is None:
                    raise TaskNotFound(task_id)
            return [self._to_event_view(row) for row in rows]

    async def _replay_in(
        self,
        session: AsyncSession,
        task_id: UUID,
        at_rev: int | None = None,
    ) -> TaskView:
        statement = select(TaskEvent).where(TaskEvent.task_id == task_id)
        if at_rev is not None:
            statement = statement.where(TaskEvent.rev <= at_rev)
        rows = (await session.scalars(statement.order_by(TaskEvent.rev))).all()
        if not rows:
            raise TaskNotFound(task_id)
        return fold_events([self._to_event_view(row) for row in rows])

    @staticmethod
    def _to_event_view(row: TaskEvent) -> EventView:
        return EventView(
            event_id=row.event_id,
            task_id=row.task_id,
            rev=row.rev,
            type=row.type,
            payload=row.payload,
            actor=row.actor,
            trace_id=row.trace_id,
            created_at=row.created_at,
            chain_id=row.chain_id,
            node_id=row.node_id,
            attempt=row.attempt,
        )

    @staticmethod
    async def _find_event(session: AsyncSession, idempotency_key: str) -> TaskEvent | None:
        return await session.scalar(
            select(TaskEvent).where(TaskEvent.idempotency_key == idempotency_key)
        )

    @staticmethod
    async def _project_exists(session: AsyncSession, project_id: UUID) -> bool:
        found = await session.scalar(select(Project.id).where(Project.id == project_id))
        return found is not None

    @staticmethod
    async def _current_rev(session: AsyncSession, task_id: UUID) -> int | None:
        return await session.scalar(select(Task.rev).where(Task.id == task_id))
