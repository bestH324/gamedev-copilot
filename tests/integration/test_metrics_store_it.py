"""第十步 metric_records 集成测试：窗口计算、upsert、基线回退（需要本地 PG）。"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from core.events import TaskCreatedPayload
from core.metric_store import MetricStore
from core.models import MetricRecord, Project, Task, TaskEvent
from shared.enums import EventType, MetricId, TaskLevel, TaskState

pytestmark = pytest.mark.integration


@pytest.fixture
def metric_project(migrated_db: str) -> UUID:
    engine = create_engine(migrated_db)
    try:
        with Session(engine, expire_on_commit=False) as session:
            project = Project(
                key=f"metric-{uuid4().hex[:8]}", name="Metrics 测试", engine="unity"
            )
            session.add(project)
            session.commit()
            return project.id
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


def _seed_task(
    dsn: str,
    project_id: UUID,
    *,
    trace: str,
    created_at: datetime,
    delivered: bool,
    level: str = "L2",
) -> UUID:
    """直接写任务与事件：集成测试要控制 created_at，不能用 StateStore 的 now()。"""
    engine = create_engine(dsn)
    try:
        with Session(engine, expire_on_commit=False) as session:
            task = Task(
                project_id=project_id,
                title="指标测试任务",
                requirement="指标测试",
                level=level,
                level_source="rule:test",
                state=TaskState.PENDING.value,
                trace_id=trace,
                rev=1,
                created_by="test",
                created_at=created_at,
                updated_at=created_at,
            )
            session.add(task)
            session.flush()

            rev = 1
            rows: list[TaskEvent] = []

            def add(
                event_type: EventType,
                payload: dict[str, object],
                *,
                offset: int,
                node: str | None = None,
                attempt: int | None = None,
            ) -> None:
                nonlocal rev
                rev += 1
                rows.append(
                    TaskEvent(
                        task_id=task.id,
                        rev=rev,
                        type=event_type.value,
                        idempotency_key=f"{trace}:{rev}",
                        payload=payload,
                        actor="test",
                        trace_id=trace,
                        node_id=node,
                        attempt=attempt,
                        created_at=created_at + timedelta(seconds=offset),
                    )
                )

            add(
                EventType.TASK_CREATED,
                TaskCreatedPayload(
                    project_id=project_id,
                    task_no=f"TASK-{task.id.hex[:8].upper()}",
                    title=task.title,
                    requirement=task.requirement,
                    level=TaskLevel(level),
                    level_source="rule:test",
                ).model_dump(mode="json"),
                offset=0,
            )
            if delivered:
                add(
                    EventType.NODE_STARTED,
                    {"node": "N1"},
                    offset=60,
                    node="N1",
                    attempt=1,
                )
                add(
                    EventType.NODE_COMPLETED,
                    {
                        "node": "N1",
                        "status": "succeeded",
                        "summary": "ok",
                        "facts": {},
                    },
                    offset=120,
                    node="N1",
                    attempt=1,
                )
                add(
                    EventType.NODE_STARTED,
                    {"node": "R6"},
                    offset=180,
                    node="R6",
                    attempt=1,
                )
                add(
                    EventType.NODE_COMPLETED,
                    {
                        "node": "R6",
                        "status": "succeeded",
                        "summary": "approve",
                        "facts": {"verdict": "approve", "issues": []},
                    },
                    offset=240,
                    node="R6",
                    attempt=1,
                )
                add(
                    EventType.NODE_STARTED,
                    {"node": "G2"},
                    offset=300,
                    node="G2",
                    attempt=1,
                )
                add(
                    EventType.NODE_COMPLETED,
                    {
                        "node": "G2",
                        "status": "succeeded",
                        "summary": "pass",
                        "facts": {"verdict": "pass", "blocking_issues": []},
                    },
                    offset=360,
                    node="G2",
                    attempt=1,
                )
                add(
                    EventType.CHAIN_RESULT_PROMOTED,
                    {
                        "chain_id": "chain.commit",
                        "stage": "delivered",
                        "branch": "feat/test",
                        "commit_sha": "a" * 40,
                        "trace_id": trace,
                        "pr_id": "pr_test",
                    },
                    offset=420,
                )
                task.state = TaskState.DELIVERED.value
            else:
                add(
                    EventType.NODE_STARTED,
                    {"node": "N2"},
                    offset=60,
                    node="N2",
                    attempt=1,
                )
                add(
                    EventType.NODE_FAILED,
                    {
                        "node": "N2",
                        "error_class": "ModelSchemaError",
                        "message": "schema",
                    },
                    offset=120,
                    node="N2",
                    attempt=1,
                )
                task.state = TaskState.FAILED.value
            task.rev = rev
            task.updated_at = rows[-1].created_at
            session.add_all(rows)
            session.commit()
            return task.id
    finally:
        engine.dispose()


async def test_compute_window_and_record_upsert(
    migrated_db: str,
    db: async_sessionmaker[AsyncSession],
    metric_project: UUID,
) -> None:
    now = datetime.now(UTC)
    start, end = now - timedelta(days=7), now
    _seed_task(
        migrated_db,
        metric_project,
        trace=f"GDC-IT-OK-{uuid4().hex[:6]}",
        created_at=now - timedelta(hours=2),
        delivered=True,
    )
    _seed_task(
        migrated_db,
        metric_project,
        trace=f"GDC-IT-FAIL-{uuid4().hex[:6]}",
        created_at=now - timedelta(hours=1),
        delivered=False,
    )

    store = MetricStore(db)
    window = await store.compute_window(start, end, project_id=metric_project)

    assert window.task_count == 2
    assert window.values[MetricId.TASK_SUCCESS_RATE.value] == pytest.approx(0.5)
    assert window.sample_sizes[MetricId.TASK_SUCCESS_RATE.value] == 2
    assert window.values[MetricId.FIRST_PASS_RATE.value] == pytest.approx(1.0)
    assert window.values[MetricId.AVG_DURATION_MS.value] > 0
    assert window.values[MetricId.AVG_ROUNDS.value] == pytest.approx(1.0)

    first = await store.record_window(start, end, project_id=metric_project)
    second = await store.record_window(start, end, project_id=metric_project)

    assert len(first) == 4
    assert len(second) == 4
    records, total = await store.list_records(
        project_id=metric_project, start=start, end=end
    )
    assert total == 4
    assert {item.metric_id for item in records} == {
        MetricId.TASK_SUCCESS_RATE,
        MetricId.FIRST_PASS_RATE,
        MetricId.AVG_DURATION_MS,
        MetricId.AVG_ROUNDS,
    }
    assert all(item.source == "events" for item in records)


async def test_baseline_prefers_previous_window_events(
    migrated_db: str,
    db: async_sessionmaker[AsyncSession],
    metric_project: UUID,
) -> None:
    now = datetime.now(UTC)
    start, end = now - timedelta(days=7), now
    _seed_task(
        migrated_db,
        metric_project,
        trace=f"GDC-IT-PREV-{uuid4().hex[:6]}",
        created_at=now - timedelta(days=9),
        delivered=True,
    )

    store = MetricStore(db)
    baseline = await store.baseline(start, end, project_id=metric_project)

    assert baseline.source == "events:prev"
    assert baseline.values[MetricId.TASK_SUCCESS_RATE.value] == pytest.approx(1.0)
    assert baseline.window_end == start


async def test_baseline_falls_back_to_recorded_window(
    migrated_db: str,
    db: async_sessionmaker[AsyncSession],
    metric_project: UUID,
) -> None:
    now = datetime.now(UTC)
    start, end = now - timedelta(days=7), now
    prev_start, prev_end = start - (end - start), start

    engine = create_engine(migrated_db)
    try:
        with Session(engine) as session:
            session.add(
                MetricRecord(
                    project_id=metric_project,
                    metric_id=MetricId.TASK_SUCCESS_RATE.value,
                    window_start=prev_start,
                    window_end=prev_end,
                    value=0.6,
                    unit="ratio",
                    sample_size=5,
                    source="events",
                )
            )
            session.commit()
    finally:
        engine.dispose()

    store = MetricStore(db)
    baseline = await store.baseline(start, end, project_id=metric_project)

    assert baseline.source == "records:window"
    assert baseline.values[MetricId.TASK_SUCCESS_RATE.value] == pytest.approx(0.6)
    assert baseline.sample_sizes[MetricId.TASK_SUCCESS_RATE.value] == 5


def test_metric_record_rejects_unknown_metric_id(
    migrated_db: str, metric_project: UUID
) -> None:
    engine = create_engine(migrated_db)
    try:
        with Session(engine) as session:
            session.add(
                MetricRecord(
                    project_id=metric_project,
                    metric_id="unknown.metric",
                    window_start=datetime.now(UTC) - timedelta(days=1),
                    window_end=datetime.now(UTC),
                    value=1.0,
                    unit="ratio",
                    sample_size=1,
                    source="events",
                )
            )
            with pytest.raises(IntegrityError):
                session.flush()
    finally:
        engine.dispose()


async def test_load_traces_uses_replayed_state(
    migrated_db: str,
    db: async_sessionmaker[AsyncSession],
    metric_project: UUID,
) -> None:
    now = datetime.now(UTC)
    trace = f"GDC-IT-STATE-{uuid4().hex[:6]}"
    task_id = _seed_task(
        migrated_db,
        metric_project,
        trace=trace,
        created_at=now - timedelta(hours=1),
        delivered=True,
    )

    store = MetricStore(db)
    traces = await store.load_traces(
        now - timedelta(days=1), now, project_id=metric_project
    )

    matching = next(item for item in traces if item.task_id == task_id)
    assert matching.state is TaskState.DELIVERED
    assert matching.trace_id == trace
    assert len(matching.events) > 1
