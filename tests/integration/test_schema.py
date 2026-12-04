"""迁移与三张表的集成测试（需要本地 PostgreSQL）。

库的准备在 tests/integration/conftest.py：重建 gdc_test 并跑到 head。
默认跳过；运行：pytest -m integration
"""

from datetime import UTC, datetime
from uuid import UUID

import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.models import MetricRecord, Project, Task, TaskEvent

pytestmark = pytest.mark.integration


def _make_task(project_id: UUID, *, suffix: str, state: str = "PENDING") -> Task:
    return Task(
        project_id=project_id,
        title="修复技能冷却负值导致的空引用",
        requirement="技能冷却为负时，读取冷却剩余时间会空引用",
        level="L2",
        level_source="rule:cross_module+config_change",
        state=state,
        trace_id=f"GDC-{suffix}-a1b2c3d",
    )


def test_migration_creates_three_tables(migrated_db: str) -> None:
    engine = create_engine(migrated_db)
    try:
        table_names = set(inspect(engine).get_table_names())
    finally:
        engine.dispose()

    assert {"projects", "tasks", "task_events"} <= table_names


def test_event_roundtrip_with_defaults(migrated_db: str) -> None:
    engine = create_engine(migrated_db)
    try:
        with Session(engine) as session:
            project = Project(key="demo", name="Demo", engine="unity")
            session.add(project)
            session.flush()

            task = _make_task(project.id, suffix="t1")
            session.add(task)
            session.flush()

            session.add_all(
                [
                    TaskEvent(
                        task_id=task.id,
                        rev=1,
                        type="TaskCreated",
                        idempotency_key="t1:TaskCreated",
                        actor="manager",
                        trace_id=task.trace_id,
                        payload={"level": "L2"},
                    ),
                    TaskEvent(
                        task_id=task.id,
                        rev=2,
                        type="PlanGenerated",
                        idempotency_key="t1:PlanGenerated",
                        actor="manager",
                        trace_id=task.trace_id,
                    ),
                ]
            )
            session.commit()

            assert task.rev == 1
            assert task.created_at.tzinfo is not None

            events = session.scalars(
                select(TaskEvent)
                .where(TaskEvent.task_id == task.id)
                .order_by(TaskEvent.rev)
            ).all()
            assert [event.type for event in events] == ["TaskCreated", "PlanGenerated"]
            assert events[0].payload == {"level": "L2"}
            # payload 的服务端默认值生效
            assert events[1].payload == {}
    finally:
        engine.dispose()


@pytest.mark.parametrize("bad_state", ["DONE", "pending"])
def test_invalid_state_is_rejected(migrated_db: str, bad_state: str) -> None:
    engine = create_engine(migrated_db)
    try:
        with Session(engine) as session:
            project = Project(key=f"p_{bad_state}", name="P", engine="unity")
            session.add(project)
            session.flush()

            session.add(_make_task(project.id, suffix=f"bad_{bad_state}", state=bad_state))
            with pytest.raises(IntegrityError):
                session.flush()
    finally:
        engine.dispose()


def test_duplicate_idempotency_key_is_rejected(migrated_db: str) -> None:
    engine = create_engine(migrated_db)
    try:
        with Session(engine) as session:
            project = Project(key="p_idem", name="P", engine="unity")
            session.add(project)
            session.flush()

            task = _make_task(project.id, suffix="t_idem")
            session.add(task)
            session.flush()

            session.add(
                TaskEvent(
                    task_id=task.id,
                    rev=1,
                    type="TaskCreated",
                    idempotency_key="dup-key",
                    actor="manager",
                    trace_id=task.trace_id,
                )
            )
            session.flush()

            session.add(
                TaskEvent(
                    task_id=task.id,
                    rev=2,
                    type="TaskCreated",
                    idempotency_key="dup-key",
                    actor="manager",
                    trace_id=task.trace_id,
                )
            )
            with pytest.raises(IntegrityError):
                session.flush()
    finally:
        engine.dispose()


def test_metric_records_table_and_unique_window(migrated_db: str) -> None:
    engine = create_engine(migrated_db)
    try:
        columns = {column["name"] for column in inspect(engine).get_columns("metric_records")}
        assert {
            "id",
            "project_id",
            "metric_id",
            "window_start",
            "window_end",
            "value",
            "unit",
            "sample_size",
            "source",
            "dimensions",
            "computed_at",
        } <= columns

        with Session(engine) as session:
            project = Project(key="p_metric_schema", name="P", engine="unity")
            session.add(project)
            session.flush()
            start = datetime(2026, 12, 1, tzinfo=UTC)
            end = datetime(2026, 12, 8, tzinfo=UTC)
            row = MetricRecord(
                project_id=project.id,
                metric_id="task.success_rate",
                window_start=start,
                window_end=end,
                value=0.5,
                unit="ratio",
                sample_size=2,
                source="events",
            )
            session.add(row)
            session.commit()

            session.add(
                MetricRecord(
                    project_id=project.id,
                    metric_id="task.success_rate",
                    window_start=start,
                    window_end=end,
                    value=0.6,
                    unit="ratio",
                    sample_size=3,
                    source="events",
                )
            )
            with pytest.raises(IntegrityError):
                session.flush()
    finally:
        engine.dispose()
