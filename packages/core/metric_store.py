"""`metric_records` 读写与窗口查询（第 16.2 章第十步）。

职责边界：
- 事件 → `WindowMetrics`：`load_traces` 只读 `tasks` / `task_events`；
- `record_window` 把四个数写成 `metric_records`，同一窗口重复写是 upsert；
- `baseline` 优先用上一窗口的事件现算，没有事件时回退到已记录窗口，
  来源写进 `BaselineSnapshot.source`，不让"和上周比"变成黑盒。

本模块不实现归因，也不碰 HTTP；纯计算在 `core.metrics`。
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.db import get_session_factory
from core.metrics import (
    DEFINITIONS,
    BaselineSnapshot,
    MetricRecordView,
    TaskTrace,
    WindowMetrics,
    previous_window,
    summarize_window,
)
from core.models import MetricRecord, Task, TaskEvent
from core.replay import EventView, fold_events
from shared.enums import MetricId, TaskLevel, TaskState


class MetricStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession] | None = None) -> None:
        self._session_factory = session_factory or get_session_factory()

    async def load_traces(
        self,
        start: datetime,
        end: datetime,
        *,
        project_id: UUID | None = None,
    ) -> list[TaskTrace]:
        """窗口内创建的任务 + 完整事件流；一次查询拿齐，避免逐任务 N+1。"""
        async with self._session_factory() as session:
            conditions = [Task.created_at >= start, Task.created_at < end]
            if project_id is not None:
                conditions.append(Task.project_id == project_id)
            tasks = (
                await session.scalars(
                    select(Task).where(*conditions).order_by(Task.created_at)
                )
            ).all()
            if not tasks:
                return []

            rows = (
                await session.scalars(
                    select(TaskEvent)
                    .where(TaskEvent.task_id.in_([task.id for task in tasks]))
                    .order_by(TaskEvent.task_id, TaskEvent.rev)
                )
            ).all()

        grouped: dict[UUID, list[EventView]] = defaultdict(list)
        for row in rows:
            grouped[row.task_id].append(_to_event_view(row))

        traces: list[TaskTrace] = []
        for task in tasks:
            events = tuple(grouped.get(task.id, ()))
            state = TaskState(task.state)
            if events:
                try:
                    state = fold_events(events).state
                except ValueError:
                    # 事件不完整时退回投影，不让一条坏数据拖垮整窗指标
                    state = TaskState(task.state)
            traces.append(
                TaskTrace(
                    task_id=task.id,
                    trace_id=task.trace_id,
                    title=task.title,
                    level=TaskLevel(task.level),
                    state=state,
                    created_at=task.created_at,
                    events=events,
                )
            )
        return traces

    async def compute_window(
        self,
        start: datetime,
        end: datetime,
        *,
        project_id: UUID | None = None,
    ) -> WindowMetrics:
        traces = await self.load_traces(start, end, project_id=project_id)
        return summarize_window(traces, start, end, project_id=project_id)

    async def record_window(
        self,
        start: datetime,
        end: datetime,
        *,
        project_id: UUID,
        source: str = "events",
    ) -> list[MetricRecordView]:
        """把窗口的四个数写进 `metric_records`；无样本的指标不落行。"""
        window = await self.compute_window(start, end, project_id=project_id)
        rows = [
            {
                "project_id": project_id,
                "metric_id": metric_id,
                "window_start": start,
                "window_end": end,
                "value": value,
                "unit": DEFINITIONS[MetricId(metric_id)].unit,
                "sample_size": window.sample_sizes.get(metric_id, 0),
                "source": source,
                "dimensions": {},
            }
            for metric_id, value in window.values.items()
        ]
        if not rows:
            return []

        statement = pg_insert(MetricRecord).values(rows)
        statement = statement.on_conflict_do_update(
            constraint="uq_metric_records_window",
            set_={
                "value": statement.excluded.value,
                "unit": statement.excluded.unit,
                "sample_size": statement.excluded.sample_size,
                "source": statement.excluded.source,
                "dimensions": statement.excluded.dimensions,
                "computed_at": func.now(),
            },
        )
        async with self._session_factory() as session:
            await session.execute(statement)
            await session.commit()

        records, _ = await self.list_records(
            project_id=project_id, start=start, end=end, limit=100
        )
        return records

    async def list_records(
        self,
        *,
        project_id: UUID | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 200,
    ) -> tuple[list[MetricRecordView], int]:
        """按窗口查询：`window_start` / `window_end` 都按包含处理边界无关紧要，
        因为一次写入的窗口边界完全相等。"""
        conditions = []
        if project_id is not None:
            conditions.append(MetricRecord.project_id == project_id)
        if start is not None:
            conditions.append(MetricRecord.window_start >= start)
        if end is not None:
            conditions.append(MetricRecord.window_end <= end)

        async with self._session_factory() as session:
            total = await session.scalar(
                select(func.count()).select_from(MetricRecord).where(*conditions)
            )
            rows = (
                await session.scalars(
                    select(MetricRecord)
                    .where(*conditions)
                    .order_by(
                        MetricRecord.window_end.desc(),
                        MetricRecord.metric_id,
                    )
                    .limit(limit)
                )
            ).all()
        return [_to_record_view(row) for row in rows], int(total or 0)

    async def baseline(
        self,
        start: datetime,
        end: datetime,
        *,
        project_id: UUID | None = None,
    ) -> BaselineSnapshot:
        """上一窗口基线：事件现算优先，其次已记录窗口，最后最近一条记录。"""
        prev_start, prev_end = previous_window(start, end)
        previous = await self.compute_window(
            prev_start, prev_end, project_id=project_id
        )
        if previous.values:
            return BaselineSnapshot(
                values=previous.values,
                sample_sizes=previous.sample_sizes,
                source="events:prev",
                window_start=prev_start,
                window_end=prev_end,
            )

        if project_id is None:
            return BaselineSnapshot()

        records, _ = await self.list_records(
            project_id=project_id, start=prev_start, end=prev_end, limit=100
        )
        if records:
            return _baseline_from_records(records, source="records:window")

        recent, _ = await self.list_records(project_id=project_id, limit=200)
        if not recent:
            return BaselineSnapshot()
        latest_end = recent[0].window_end
        same_window = [item for item in recent if item.window_end == latest_end]
        return _baseline_from_records(same_window, source="records:last")


def _baseline_from_records(
    records: Sequence[MetricRecordView],
    *,
    source: str,
) -> BaselineSnapshot:
    values = {item.metric_id.value: item.value for item in records}
    samples = {item.metric_id.value: item.sample_size for item in records}
    return BaselineSnapshot(
        values=values,
        sample_sizes=samples,
        source=source,
        window_start=min(item.window_start for item in records),
        window_end=max(item.window_end for item in records),
    )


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


def _to_record_view(row: MetricRecord) -> MetricRecordView:
    return MetricRecordView(
        record_id=row.id,
        project_id=row.project_id,
        metric_id=MetricId(row.metric_id),
        window_start=row.window_start,
        window_end=row.window_end,
        value=row.value,
        unit=row.unit,
        sample_size=row.sample_size,
        source=row.source,
        dimensions=dict(row.dimensions or {}),
        computed_at=row.computed_at,
    )


__all__ = ["MetricStore"]
