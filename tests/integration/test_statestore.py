"""StateStore 集成测试：写入、幂等、乐观锁、重放（需要本地 PostgreSQL）。"""

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from core.errors import ProjectNotFound, RevisionConflict, TaskNotFound
from core.models import Project, Task, TaskEvent
from core.statestore import StateStore
from core.tasks import TaskSpec
from shared.enums import EventType, TaskState

pytestmark = pytest.mark.integration


@pytest.fixture(scope="session")
def store_project_id(migrated_db: str) -> str:
    engine = create_engine(migrated_db)
    try:
        with Session(engine, expire_on_commit=False) as session:
            project = session.scalar(
                select(Project).where(Project.key == "store-project")
            )
            if project is None:
                project = Project(key="store-project", name="StateStore 测试", engine="unity")
                session.add(project)
                session.commit()
            return str(project.id)
    finally:
        engine.dispose()


@pytest.fixture
async def db(migrated_db: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(migrated_db, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.fixture
async def store(db: async_sessionmaker[AsyncSession]) -> StateStore:
    return StateStore(db)


def _spec(project_id: str, requirement: str = "技能冷却为负时读取剩余时间会空引用") -> TaskSpec:
    return TaskSpec(
        project_id=UUID(project_id),
        title="修复技能冷却负值导致的空引用",
        requirement=requirement,
    )


async def test_create_writes_task_row_and_single_event(
    store: StateStore, db: async_sessionmaker[AsyncSession], store_project_id: str
) -> None:
    result = await store.create_task(_spec(store_project_id))

    assert result.created
    view = result.view
    assert view.state is TaskState.PENDING
    assert view.rev == 1
    assert view.event_count == 1
    assert view.level_source == "rule:default_l2"
    assert view.trace_id.startswith(f"GDC-{view.task_no}-")

    async with db() as session:
        task = await session.get(Task, view.task_id)
        assert task is not None
        assert task.state == "PENDING"
        assert task.rev == 1
        assert task.trace_id == view.trace_id

        events = (
            await session.scalars(
                select(TaskEvent).where(TaskEvent.task_id == view.task_id)
            )
        ).all()
        assert len(events) == 1
        event = events[0]
        assert event.type == EventType.TASK_CREATED.value
        assert event.rev == 1
        assert event.base_rev == 0
        assert event.idempotency_key == f"{view.trace_id}:TaskCreated"
        assert event.payload["title"] == "修复技能冷却负值导致的空引用"


async def test_create_is_idempotent_by_key(
    store: StateStore, db: async_sessionmaker[AsyncSession], store_project_id: str
) -> None:
    key = f"it-{uuid4()}:TaskCreated"
    spec = _spec(store_project_id, "幂等创建：同一 key 只落一条任务")

    first = await store.create_task(spec, idempotency_key=key)
    second = await store.create_task(spec, idempotency_key=key)

    assert first.created
    assert second.created is False
    assert second.view.task_id == first.view.task_id
    assert second.view.rev == 1

    async with db() as session:
        task_count = await session.scalar(
            select(func.count()).select_from(Task).where(Task.id == first.view.task_id)
        )
        event_count = await session.scalar(
            select(func.count())
            .select_from(TaskEvent)
            .where(TaskEvent.task_id == first.view.task_id)
        )
    assert task_count == 1
    assert event_count == 1


async def test_append_bumps_rev_and_updates_projection(
    store: StateStore, db: async_sessionmaker[AsyncSession], store_project_id: str
) -> None:
    created = await store.create_task(_spec(store_project_id, "追加事件：rev 递增与投影同步"))

    appended = await store.append(
        created.view.task_id,
        EventType.TASK_CONTEXT_UPDATED,
        {"patch": {"engine": "unity-2022.3", "module": "battle"}},
        base_rev=1,
    )

    assert appended.created
    assert appended.rev == 2

    view = await store.replay(created.view.task_id)
    assert view.rev == 2
    assert view.state is TaskState.PENDING
    assert view.context == {"engine": "unity-2022.3", "module": "battle"}
    assert view.event_count == 2

    async with db() as session:
        task = await session.get(Task, created.view.task_id)
        assert task is not None
        assert task.rev == 2
        assert task.state == "PENDING"


async def test_append_with_stale_base_rev_conflicts(
    store: StateStore, store_project_id: str
) -> None:
    created = await store.create_task(_spec(store_project_id, "乐观锁：旧 base_rev 必须冲突"))
    await store.append(
        created.view.task_id,
        EventType.TASK_CONTEXT_UPDATED,
        {"patch": {"a": 1}},
        base_rev=1,
    )

    with pytest.raises(RevisionConflict) as excinfo:
        await store.append(
            created.view.task_id,
            EventType.TASK_CONTEXT_UPDATED,
            {"patch": {"b": 2}},
            base_rev=1,
        )

    assert excinfo.value.expected == 1
    assert excinfo.value.current == 2


async def test_plan_event_moves_task_to_planned(
    store: StateStore, store_project_id: str
) -> None:
    created = await store.create_task(_spec(store_project_id, "规划事件：PENDING → PLANNED"))

    await store.append(
        created.view.task_id,
        EventType.PLAN_GENERATED,
        {"nodes": ["N1", "N2", "N6"]},
        base_rev=1,
    )

    view = await store.replay(created.view.task_id)
    assert view.state is TaskState.PLANNED
    assert view.rev == 2


async def test_replay_at_rev_returns_historical_view(
    store: StateStore, store_project_id: str
) -> None:
    created = await store.create_task(_spec(store_project_id, "按 rev 回放历史视图"))
    task_id = created.view.task_id

    await store.append(
        task_id, EventType.TASK_CONTEXT_UPDATED, {"patch": {"a": 1}}, base_rev=1
    )
    await store.append(
        task_id, EventType.TASK_CONTEXT_UPDATED, {"patch": {"b": 2}}, base_rev=2
    )

    at_1 = await store.replay(task_id, at_rev=1)
    at_2 = await store.replay(task_id, at_rev=2)
    latest = await store.replay(task_id)

    assert at_1.rev == 1
    assert at_1.context == {}
    assert at_1.event_count == 1
    assert at_2.rev == 2
    assert at_2.context == {"a": 1}
    assert latest.rev == 3
    assert latest.context == {"a": 1, "b": 2}


async def test_append_is_idempotent_by_key(
    store: StateStore, store_project_id: str
) -> None:
    created = await store.create_task(_spec(store_project_id, "幂等追加：同一 key 不重复写"))
    key = f"it-{uuid4()}:ctx"

    first = await store.append(
        created.view.task_id,
        EventType.TASK_CONTEXT_UPDATED,
        {"patch": {"a": 1}},
        base_rev=1,
        idempotency_key=key,
    )
    second = await store.append(
        created.view.task_id,
        EventType.TASK_CONTEXT_UPDATED,
        {"patch": {"a": 1}},
        base_rev=1,
        idempotency_key=key,
    )

    assert first.created
    assert second.created is False
    assert second.rev == first.rev
    assert second.event_id == first.event_id

    view = await store.replay(created.view.task_id)
    assert view.event_count == 2
    assert view.rev == 2


async def test_missing_task_and_project_raise(
    store: StateStore, store_project_id: str
) -> None:
    missing = uuid4()

    with pytest.raises(TaskNotFound):
        await store.replay(missing)
    with pytest.raises(TaskNotFound):
        await store.events(missing)
    with pytest.raises(TaskNotFound):
        await store.append(missing, EventType.NODE_STARTED, {"node": "N1"})
    with pytest.raises(ProjectNotFound):
        await store.create_task(_spec(str(uuid4()), "项目不存在"))
