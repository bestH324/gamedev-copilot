"""四个核心指标：从事件算，不从二次埋点算（第 16.2 章第十步 / 第 11.6.1 章）。

口径（全部只依赖 `TaskTrace`，不查库、不读产物）：

| 指标 | 分母 | 分子 |
|---|---|---|
| `task.success_rate` | 已评估任务（已结束，或评审/门禁已明确阻断） | 成功状态 |
| `capability.codegen.first_pass_rate` | 完成过 R6 的任务 | 首次 R6（attempt=1）approve |
| `latency.avg_task_ms` | 已结束任务 | 创建到最后一条事件的墙钟耗时 |
| `efficiency.avg_rounds` | 已执行任务（至少一条 NodeStarted） | 节点最大 attempt |

异常检测只有一条规则（第 16.2 章）：higher_better 比上一窗口低 10%（或
lower_better 高 10%）即异常。上一窗口为空时回退到 `metric_records` 里最近一条
基线；两者都没有则标 `no_baseline`，不猜。
"""

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from core.replay import EventView
from shared.enums import (
    EventType,
    MetricId,
    MetricStatus,
    TaskLevel,
    TaskState,
)

# 异常阈值：严格按第 16.2 章"比上周低 10% 就算异常"
ANOMALY_THRESHOLD = 0.10
# 窗口只开日/小时两种粒度，Demo 不做任意区间
MAX_WINDOW_DAYS = 90
WINDOW_RE = re.compile(r"^(\d+)([dh])$")

TERMINAL_STATES = frozenset(
    {
        TaskState.DELIVERED,
        TaskState.SUCCEEDED,
        TaskState.FAILED,
        TaskState.ROLLED_BACK,
        TaskState.ESCALATED,
    }
)
SUCCESS_STATES = frozenset({TaskState.DELIVERED, TaskState.SUCCEEDED})
# 没走到终态，但质量门禁已经给出否定结论：仍然计入成功率分母
EVALUATED_FAILURE_KINDS = frozenset({"GateBlocked", "ReviewRejected"})


@dataclass(frozen=True)
class MetricDefinition:
    """指标契约的精简版（第 11.4 章七要素中 Demo 用得到的部分）。"""

    metric_id: MetricId
    label: str
    layer: str
    definition: str
    formula: str
    unit: str
    direction: str


DEFINITIONS: dict[MetricId, MetricDefinition] = {
    MetricId.TASK_SUCCESS_RATE: MetricDefinition(
        metric_id=MetricId.TASK_SUCCESS_RATE,
        label="任务成功率",
        layer="business",
        definition="窗口内已评估任务中，状态为已交付或已完成的占比",
        formula="succeeded / evaluated",
        unit="ratio",
        direction="higher_better",
    ),
    MetricId.FIRST_PASS_RATE: MetricDefinition(
        metric_id=MetricId.FIRST_PASS_RATE,
        label="首轮通过率",
        layer="capability",
        definition="完成过评审的任务中，首次 R6（attempt=1）verdict=approve 的占比",
        formula="first_pass_approve / reviewed_tasks",
        unit="ratio",
        direction="higher_better",
    ),
    MetricId.AVG_DURATION_MS: MetricDefinition(
        metric_id=MetricId.AVG_DURATION_MS,
        label="平均耗时",
        layer="engineering",
        definition="已结束任务从创建到最后一条事件的墙钟耗时均值",
        formula="mean(task_duration_ms)",
        unit="ms",
        direction="lower_better",
    ),
    MetricId.AVG_ROUNDS: MetricDefinition(
        metric_id=MetricId.AVG_ROUNDS,
        label="平均轮次",
        layer="capability",
        definition="已执行任务的最大节点 attempt 均值（1 表示无重试）",
        formula="mean(max_attempt)",
        unit="count",
        direction="lower_better",
    ),
}


@dataclass(frozen=True)
class TaskTrace:
    """一个任务在指标计算里的全部输入：任务投影 + 完整事件流。"""

    task_id: UUID
    trace_id: str
    title: str
    level: TaskLevel
    state: TaskState
    created_at: datetime
    events: tuple[EventView, ...]


class TaskMetrics(BaseModel):
    """单任务派生指标；归因四层直接消费它。"""

    model_config = ConfigDict(extra="forbid")

    task_id: UUID
    trace_id: str
    title: str
    level: TaskLevel
    state: TaskState
    success: bool
    executed: bool
    finished: bool
    evaluated: bool
    first_pass: bool | None = None
    rounds: int | None = None
    duration_ms: int | None = None
    first_failed_node: str | None = None
    failure_kind: str | None = None
    error_classes: list[str] = Field(default_factory=list)
    node_attempts: dict[str, int] = Field(default_factory=dict)
    gate_verdict: str | None = None
    gate_blocking_checks: list[str] = Field(default_factory=list)
    review_verdict: str | None = None
    review_rule_ids: list[str] = Field(default_factory=list)


class WindowMetrics(BaseModel):
    """一个窗口的聚合结果；`traces` 给归因用，接口响应里不返回明细。"""

    model_config = ConfigDict(extra="forbid")

    project_id: UUID | None = None
    window_start: datetime
    window_end: datetime
    task_count: int = 0
    traces: list[TaskMetrics] = Field(default_factory=list)
    values: dict[str, float] = Field(default_factory=dict)
    sample_sizes: dict[str, int] = Field(default_factory=dict)


class BaselineSnapshot(BaseModel):
    """上一窗口的基线；来源必须写明，避免"和上周比"变成空话。"""

    model_config = ConfigDict(extra="forbid")

    values: dict[str, float] = Field(default_factory=dict)
    sample_sizes: dict[str, int] = Field(default_factory=dict)
    source: str = "none"
    window_start: datetime | None = None
    window_end: datetime | None = None


class MetricValue(BaseModel):
    """一个指标 + 基线 + 状态的完整视图；界面四张卡直接用。"""

    model_config = ConfigDict(extra="forbid")

    metric_id: MetricId
    label: str
    layer: str
    definition: str
    formula: str
    unit: str
    direction: str
    value: float | None = None
    baseline: float | None = None
    delta: float | None = None
    change: float | None = None
    status: MetricStatus
    sample_size: int = 0


class MetricsSnapshot(BaseModel):
    """`GET /metrics` 的响应：四个数 + 基线与异常标记。"""

    model_config = ConfigDict(extra="forbid")

    project_id: UUID | None = None
    window_label: str
    window_start: datetime
    window_end: datetime
    baseline_window_start: datetime | None = None
    baseline_window_end: datetime | None = None
    baseline_source: str = "none"
    task_count: int = 0
    values: list[MetricValue] = Field(default_factory=list)
    anomalies: list[MetricValue] = Field(default_factory=list)
    computed_at: datetime


class MetricRecordView(BaseModel):
    """`metric_records` 的一行；按窗口查询时返回。"""

    model_config = ConfigDict(extra="forbid")

    record_id: UUID
    project_id: UUID
    metric_id: MetricId
    window_start: datetime
    window_end: datetime
    value: float
    unit: str
    sample_size: int
    source: str
    dimensions: dict[str, Any] = Field(default_factory=dict)
    computed_at: datetime


def parse_window(label: str, *, now: datetime | None = None) -> tuple[datetime, datetime]:
    """把 `7d` / `24h` 解析成左闭右开窗口；非法值直接报错，不静默取默认。"""
    match = WINDOW_RE.match(label.strip())
    if match is None:
        raise ValueError(f"窗口格式应为 7d 或 24h：{label!r}")
    amount = int(match.group(1))
    unit = match.group(2)
    if amount <= 0:
        raise ValueError("窗口长度必须大于 0")
    delta = timedelta(days=amount) if unit == "d" else timedelta(hours=amount)
    if delta > timedelta(days=MAX_WINDOW_DAYS):
        raise ValueError(f"窗口最长 {MAX_WINDOW_DAYS} 天")
    end = now or datetime.now(UTC)
    return end - delta, end


def previous_window(window_start: datetime, window_end: datetime) -> tuple[datetime, datetime]:
    """紧邻的上一窗口，长度相同；Demo 的"上周"就是它。"""
    length = window_end - window_start
    return window_start - length, window_start


def anomaly_id(metric_id: MetricId, window_start: datetime, window_end: datetime) -> str:
    """确定性 ID：同一指标同一窗口点开的是同一份结论。"""
    raw = f"{metric_id.value}:{window_start.isoformat()}:{window_end.isoformat()}"
    return "an_" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def _first_completed(events: Sequence[EventView], node: str) -> EventView | None:
    for event in events:
        if event.type == EventType.NODE_COMPLETED.value and event.node_id == node:
            return event
    return None


def _last_completed(events: Sequence[EventView], node: str) -> EventView | None:
    found: EventView | None = None
    for event in events:
        if event.type == EventType.NODE_COMPLETED.value and event.node_id == node:
            found = event
    return found


def _first_failed(events: Sequence[EventView]) -> EventView | None:
    for event in events:
        if event.type == EventType.NODE_FAILED.value:
            return event
    return None


def task_metrics(trace: TaskTrace) -> TaskMetrics:
    """单任务：成功、首轮通过、耗时、轮次、首个失败节点与错误类型。"""
    events = trace.events
    started = [event for event in events if event.type == EventType.NODE_STARTED.value]
    executed = bool(started)
    success = trace.state in SUCCESS_STATES
    finished = trace.state in TERMINAL_STATES

    rounds = max((event.attempt or 1) for event in started) if started else None
    node_attempts: dict[str, int] = {}
    for event in started:
        node = event.node_id
        if node:
            node_attempts[node] = max(node_attempts.get(node, 0), event.attempt or 1)
    duration_ms = None
    if finished and events:
        elapsed = events[-1].created_at - trace.created_at
        duration_ms = max(0, int(elapsed.total_seconds() * 1000))

    first_review = _first_completed(events, "R6")
    review_verdict = None
    review_rule_ids: list[str] = []
    first_pass: bool | None = None
    if first_review is not None:
        facts = first_review.payload.get("facts") or {}
        verdict = facts.get("verdict")
        review_verdict = verdict if isinstance(verdict, str) else None
        first_pass = (first_review.attempt or 1) == 1 and review_verdict == "approve"
        for issue in facts.get("issues") or []:
            if isinstance(issue, dict):
                rule_id = issue.get("rule_id")
                if isinstance(rule_id, str) and rule_id not in review_rule_ids:
                    review_rule_ids.append(rule_id)

    last_gate = _last_completed(events, "G2")
    gate_verdict = None
    gate_blocking_checks: list[str] = []
    if last_gate is not None:
        facts = last_gate.payload.get("facts") or {}
        verdict = facts.get("verdict")
        gate_verdict = verdict if isinstance(verdict, str) else None
        for issue in facts.get("blocking_issues") or []:
            if isinstance(issue, dict):
                check = issue.get("check")
                if isinstance(check, str) and check not in gate_blocking_checks:
                    gate_blocking_checks.append(check)

    failed = _first_failed(events)
    error_classes: list[str] = []
    for event in events:
        if event.type != EventType.NODE_FAILED.value:
            continue
        error_class = str(event.payload.get("error_class") or "")
        if error_class and error_class not in error_classes:
            error_classes.append(error_class)

    failure_kind: str | None = None
    if not success:
        if failed is not None:
            failure_kind = str(failed.payload.get("error_class") or "NodeFailed")
        elif gate_verdict == "block":
            failure_kind = "GateBlocked"
        elif review_verdict == "reject":
            failure_kind = "ReviewRejected"
        elif not executed:
            failure_kind = "NotExecuted"
        else:
            failure_kind = "Incomplete"

    evaluated = finished or failure_kind in EVALUATED_FAILURE_KINDS
    return TaskMetrics(
        task_id=trace.task_id,
        trace_id=trace.trace_id,
        title=trace.title,
        level=trace.level,
        state=trace.state,
        success=success,
        executed=executed,
        finished=finished,
        evaluated=evaluated,
        first_pass=first_pass,
        rounds=rounds,
        duration_ms=duration_ms,
        first_failed_node=(
            failed.node_id if failed is not None and failed.node_id else None
        ),
        failure_kind=failure_kind,
        error_classes=error_classes,
        node_attempts=node_attempts,
        gate_verdict=gate_verdict,
        gate_blocking_checks=gate_blocking_checks,
        review_verdict=review_verdict,
        review_rule_ids=review_rule_ids,
    )


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def summarize_window(
    traces: Sequence[TaskTrace],
    window_start: datetime,
    window_end: datetime,
    *,
    project_id: UUID | None = None,
) -> WindowMetrics:
    """把一个窗口内的任务折成四个数；没有样本的指标不出现 value。"""
    metrics = [task_metrics(trace) for trace in traces]
    evaluated = [item for item in metrics if item.evaluated]
    succeeded = [item for item in evaluated if item.success]
    reviewed = [item for item in metrics if item.first_pass is not None]
    first_pass = [item for item in reviewed if item.first_pass]
    durations = [
        item.duration_ms
        for item in metrics
        if item.finished and item.duration_ms is not None
    ]
    rounds = [item.rounds for item in metrics if item.rounds is not None]

    values: dict[str, float] = {}
    sample_sizes: dict[str, int] = {}
    if evaluated:
        values[MetricId.TASK_SUCCESS_RATE.value] = len(succeeded) / len(evaluated)
        sample_sizes[MetricId.TASK_SUCCESS_RATE.value] = len(evaluated)
    if reviewed:
        values[MetricId.FIRST_PASS_RATE.value] = len(first_pass) / len(reviewed)
        sample_sizes[MetricId.FIRST_PASS_RATE.value] = len(reviewed)
    if durations:
        values[MetricId.AVG_DURATION_MS.value] = _mean([float(item) for item in durations])
        sample_sizes[MetricId.AVG_DURATION_MS.value] = len(durations)
    if rounds:
        values[MetricId.AVG_ROUNDS.value] = _mean([float(item) for item in rounds])
        sample_sizes[MetricId.AVG_ROUNDS.value] = len(rounds)

    return WindowMetrics(
        project_id=project_id,
        window_start=window_start,
        window_end=window_end,
        task_count=len(metrics),
        traces=metrics,
        values=values,
        sample_sizes=sample_sizes,
    )


def evaluate_status(
    direction: str,
    value: float | None,
    baseline: float | None,
    *,
    sample_size: int,
) -> MetricStatus:
    """唯一异常规则：相对上一窗口劣化 10% 即异常（第 16.2 章）。"""
    if sample_size <= 0 or value is None:
        return MetricStatus.NO_SAMPLE
    if baseline is None or baseline == 0:
        return MetricStatus.NO_BASELINE
    change = (value - baseline) / abs(baseline)
    # 边界值（正好 10%）必须算异常，浮点误差用 1e-9 兜住
    if direction == "higher_better" and change <= -ANOMALY_THRESHOLD + 1e-9:
        return MetricStatus.ANOMALY
    if direction == "lower_better" and change >= ANOMALY_THRESHOLD - 1e-9:
        return MetricStatus.ANOMALY
    return MetricStatus.OK


def build_metric_values(
    window: WindowMetrics,
    baseline: BaselineSnapshot,
) -> list[MetricValue]:
    """把窗口 + 基线拼成四张卡；顺序固定，界面不重排。"""
    result: list[MetricValue] = []
    for metric_id, definition in DEFINITIONS.items():
        value = window.values.get(metric_id.value)
        base = baseline.values.get(metric_id.value)
        sample_size = window.sample_sizes.get(metric_id.value, 0)
        delta = None
        change = None
        if value is not None and base is not None:
            delta = value - base
            change = delta / abs(base) if base else None
        result.append(
            MetricValue(
                metric_id=metric_id,
                label=definition.label,
                layer=definition.layer,
                definition=definition.definition,
                formula=definition.formula,
                unit=definition.unit,
                direction=definition.direction,
                value=value,
                baseline=base,
                delta=delta,
                change=change,
                status=evaluate_status(
                    definition.direction,
                    value,
                    base,
                    sample_size=sample_size,
                ),
                sample_size=sample_size,
            )
        )
    return result


def build_snapshot(
    window: WindowMetrics,
    baseline: BaselineSnapshot,
    *,
    window_label: str,
    now: datetime | None = None,
) -> MetricsSnapshot:
    values = build_metric_values(window, baseline)
    return MetricsSnapshot(
        project_id=window.project_id,
        window_label=window_label,
        window_start=window.window_start,
        window_end=window.window_end,
        baseline_window_start=baseline.window_start,
        baseline_window_end=baseline.window_end,
        baseline_source=baseline.source,
        task_count=window.task_count,
        values=values,
        anomalies=[item for item in values if item.status is MetricStatus.ANOMALY],
        computed_at=now or datetime.now(UTC),
    )


def format_value(value: float | None, unit: str) -> str:
    """CLI 与日志用的人类可读值；界面自己按 unit 格式化。"""
    if value is None:
        return "—"
    if unit == "ratio":
        return f"{value * 100:.1f}%"
    if unit == "ms":
        if value >= 1000:
            return f"{value / 1000:.1f}s"
        return f"{int(value)}ms"
    return f"{value:.2f}"


__all__ = [
    "ANOMALY_THRESHOLD",
    "BaselineSnapshot",
    "DEFINITIONS",
    "EVALUATED_FAILURE_KINDS",
    "MAX_WINDOW_DAYS",
    "MetricDefinition",
    "MetricRecordView",
    "MetricValue",
    "MetricsSnapshot",
    "SUCCESS_STATES",
    "TERMINAL_STATES",
    "TaskMetrics",
    "TaskTrace",
    "WindowMetrics",
    "anomaly_id",
    "build_metric_values",
    "build_snapshot",
    "evaluate_status",
    "format_value",
    "parse_window",
    "previous_window",
    "summarize_window",
    "task_metrics",
]
