"""指标接口（第 16.2 章第十步）：四个数、窗口记录、四层归因。

- `GET /metrics` / `GET /v1/metrics`：当前窗口四个数 + 上周基线 + 异常标记；
  指标从事件现算，不读缓存，所以刚跑完的任务立刻可见。
- `POST /v1/metrics/windows`：把窗口结果写进 `metric_records`（upsert）。
- `GET /v1/metrics/records`：按窗口查询已落库记录。
- `GET /v1/metrics/attribution`：异常下钻，返回四层结论。

`/metrics` 是第 16.2 章完成标志里的路径；与 `/health` + `/v1/health` 的
"别名 + 正式路径"约定保持一致。
"""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from api.deps import get_metric_store
from api.schemas import (
    MetricRecordsResponse,
    MetricWindowResponse,
    RecordMetricWindowRequest,
)
from core.attribution import AttributionReport, attribute
from core.errors import MetricInputError
from core.metric_store import MetricStore
from core.metrics import (
    BaselineSnapshot,
    MetricsSnapshot,
    WindowMetrics,
    build_metric_values,
    build_snapshot,
    parse_window,
)
from shared.enums import MetricId

router = APIRouter(tags=["metrics"])


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _bounds(raw: str, *, now: datetime | None = None) -> tuple[datetime, datetime]:
    try:
        return parse_window(raw, now=now)
    except ValueError as exc:
        raise MetricInputError(str(exc)) from exc


async def _compute(
    store: MetricStore,
    *,
    project_id: UUID | None,
    window: str,
    now: datetime | None = None,
) -> tuple[WindowMetrics, BaselineSnapshot, MetricsSnapshot]:
    start, end = _bounds(window, now=now)
    window_metrics = await store.compute_window(start, end, project_id=project_id)
    baseline = await store.baseline(start, end, project_id=project_id)
    snapshot = build_snapshot(window_metrics, baseline, window_label=window)
    return window_metrics, baseline, snapshot


@router.get("/v1/metrics", response_model=MetricsSnapshot, summary="四个核心指标")
@router.get(
    "/metrics",
    response_model=MetricsSnapshot,
    summary="四个核心指标（第 16.2 章路径别名）",
)
async def get_metrics(
    store: Annotated[MetricStore, Depends(get_metric_store)],
    project_id: Annotated[UUID | None, Query()] = None,
    window: Annotated[str, Query(pattern=r"^\d+[dh]$", max_length=8)] = "7d",
) -> MetricsSnapshot:
    _, _, snapshot = await _compute(
        store, project_id=project_id, window=window
    )
    return snapshot


@router.post(
    "/v1/metrics/windows",
    response_model=MetricWindowResponse,
    summary="记录一个指标窗口（写 metric_records）",
)
async def record_metric_window(
    payload: RecordMetricWindowRequest,
    store: Annotated[MetricStore, Depends(get_metric_store)],
) -> MetricWindowResponse:
    if payload.start is not None and payload.end is None:
        raise MetricInputError("给了 start 就必须同时给 end")
    if payload.start is not None and payload.end is not None:
        start = _utc(payload.start)
        end = _utc(payload.end)
        if start >= end:
            raise MetricInputError("start 必须早于 end")
    else:
        # 只有 window（可带 end）时按"以 end 或当前时间为终点"解析
        start, end = _bounds(
            payload.window, now=_utc(payload.end) if payload.end is not None else None
        )

    items = await store.record_window(
        start, end, project_id=payload.project_id, source="events"
    )
    return MetricWindowResponse(
        project_id=payload.project_id,
        window_start=start,
        window_end=end,
        recorded=len(items),
        items=items,
    )


@router.get(
    "/v1/metrics/records",
    response_model=MetricRecordsResponse,
    summary="按窗口查询指标记录",
)
async def list_metric_records(
    store: Annotated[MetricStore, Depends(get_metric_store)],
    project_id: Annotated[UUID | None, Query()] = None,
    window: Annotated[
        str | None, Query(pattern=r"^\d+[dh]$", max_length=8)
    ] = None,
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> MetricRecordsResponse:
    if window is not None:
        lower, upper = _bounds(window)
        start, end = lower, upper
    elif start is not None and end is not None and start >= end:
        raise MetricInputError("start 必须早于 end")
    items, total = await store.list_records(
        project_id=project_id,
        start=_utc(start) if start else None,
        end=_utc(end) if end else None,
        limit=limit,
    )
    return MetricRecordsResponse(items=items, total=total, limit=limit)


@router.get(
    "/v1/metrics/attribution",
    response_model=AttributionReport,
    summary="异常四层归因（切片 → 首个失败节点 → 错误类型 → 根因）",
)
async def get_attribution(
    store: Annotated[MetricStore, Depends(get_metric_store)],
    metric_id: Annotated[MetricId, Query()],
    project_id: Annotated[UUID | None, Query()] = None,
    window: Annotated[str, Query(pattern=r"^\d+[dh]$", max_length=8)] = "7d",
) -> AttributionReport:
    window_metrics, baseline, _ = await _compute(
        store, project_id=project_id, window=window
    )
    values = build_metric_values(window_metrics, baseline)
    metric = next(item for item in values if item.metric_id is metric_id)
    return attribute(metric, window_metrics)
