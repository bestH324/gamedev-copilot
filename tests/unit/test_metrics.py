"""第十步指标计算：单任务口径、窗口四个数、10% 异常规则。"""

from datetime import UTC, datetime, timedelta

import pytest
from metrics_fixtures import T0, delivered_trace, failed_trace, running_trace

from core.metrics import (
    BaselineSnapshot,
    anomaly_id,
    build_metric_values,
    build_snapshot,
    evaluate_status,
    parse_window,
    previous_window,
    summarize_window,
    task_metrics,
)
from shared.enums import MetricId, MetricStatus


def test_delivered_task_metrics() -> None:
    metrics = task_metrics(delivered_trace())

    assert metrics.success is True
    assert metrics.finished is True
    assert metrics.evaluated is True
    assert metrics.executed is True
    assert metrics.first_pass is True
    assert metrics.review_verdict == "approve"
    assert metrics.gate_verdict == "pass"
    assert metrics.rounds == 1
    assert metrics.duration_ms == 11 * 60 * 1000
    assert metrics.first_failed_node is None
    assert metrics.failure_kind is None


def test_failed_task_keeps_first_failed_node_and_error() -> None:
    metrics = task_metrics(failed_trace())

    assert metrics.success is False
    assert metrics.finished is True
    assert metrics.evaluated is True
    assert metrics.failure_kind == "ModelSchemaError"
    assert metrics.first_failed_node == "N2"
    assert metrics.error_classes == ["ModelSchemaError"]
    assert metrics.first_pass is None
    assert metrics.duration_ms == 5 * 60 * 1000


def test_running_task_is_not_evaluated() -> None:
    metrics = task_metrics(running_trace())

    assert metrics.success is False
    assert metrics.finished is False
    assert metrics.evaluated is False
    assert metrics.executed is True
    assert metrics.failure_kind == "Incomplete"
    assert metrics.duration_ms is None


def test_first_pass_false_when_review_was_retried() -> None:
    metrics = task_metrics(delivered_trace(review_attempt=2))

    assert metrics.success is True
    assert metrics.first_pass is False


def test_summarize_window_computes_four_values() -> None:
    traces = [
        delivered_trace(),
        failed_trace(),
        running_trace(),
    ]

    window = summarize_window(traces, T0, T0 + timedelta(days=1))

    assert window.task_count == 3
    assert window.values[MetricId.TASK_SUCCESS_RATE.value] == pytest.approx(0.5)
    assert window.sample_sizes[MetricId.TASK_SUCCESS_RATE.value] == 2
    assert window.values[MetricId.FIRST_PASS_RATE.value] == pytest.approx(1.0)
    assert window.sample_sizes[MetricId.FIRST_PASS_RATE.value] == 1
    assert window.values[MetricId.AVG_DURATION_MS.value] == pytest.approx(
        (11 * 60 * 1000 + 5 * 60 * 1000) / 2
    )
    assert window.sample_sizes[MetricId.AVG_DURATION_MS.value] == 2
    assert window.values[MetricId.AVG_ROUNDS.value] == pytest.approx(1.0)
    assert window.sample_sizes[MetricId.AVG_ROUNDS.value] == 3


@pytest.mark.parametrize(
    ("direction", "value", "baseline", "sample", "expected"),
    [
        ("higher_better", 0.9, 1.0, 1, MetricStatus.ANOMALY),
        ("higher_better", 0.91, 1.0, 1, MetricStatus.OK),
        ("higher_better", 0.0, 1.0, 1, MetricStatus.ANOMALY),
        ("lower_better", 110.0, 100.0, 1, MetricStatus.ANOMALY),
        ("lower_better", 109.0, 100.0, 1, MetricStatus.OK),
        ("higher_better", 0.5, None, 1, MetricStatus.NO_BASELINE),
        ("higher_better", 0.5, 1.0, 0, MetricStatus.NO_SAMPLE),
        ("higher_better", None, 1.0, 0, MetricStatus.NO_SAMPLE),
    ],
)
def test_evaluate_status_uses_ten_percent_rule(
    direction: str,
    value: float | None,
    baseline: float | None,
    sample: int,
    expected: MetricStatus,
) -> None:
    assert (
        evaluate_status(direction, value, baseline, sample_size=sample) is expected
    )


def test_parse_window_and_previous_window() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)

    start, end = parse_window("7d", now=now)
    prev_start, prev_end = previous_window(start, end)

    assert end == now
    assert end - start == timedelta(days=7)
    assert prev_end == start
    assert start - prev_start == timedelta(days=7)


@pytest.mark.parametrize("raw", ["7", "0d", "d7", "91d", "7m", ""])
def test_parse_window_rejects_bad_values(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_window(raw)


def test_snapshot_marks_anomaly_against_baseline() -> None:
    window = summarize_window(
        [delivered_trace(), failed_trace()], T0, T0 + timedelta(days=1)
    )
    baseline = BaselineSnapshot(
        values={MetricId.TASK_SUCCESS_RATE.value: 1.0},
        sample_sizes={MetricId.TASK_SUCCESS_RATE.value: 2},
        source="events:prev",
        window_start=T0 - timedelta(days=1),
        window_end=T0,
    )

    values = build_metric_values(window, baseline)
    by_id = {item.metric_id: item for item in values}
    assert by_id[MetricId.TASK_SUCCESS_RATE].status is MetricStatus.ANOMALY
    assert by_id[MetricId.AVG_ROUNDS].status is MetricStatus.NO_BASELINE

    snapshot = build_snapshot(window, baseline, window_label="7d")
    assert snapshot.baseline_source == "events:prev"
    assert [item.metric_id for item in snapshot.anomalies] == [
        MetricId.TASK_SUCCESS_RATE
    ]


def test_anomaly_id_is_stable() -> None:
    first = anomaly_id(MetricId.TASK_SUCCESS_RATE, T0, T0 + timedelta(days=7))
    second = anomaly_id(MetricId.TASK_SUCCESS_RATE, T0, T0 + timedelta(days=7))
    other = anomaly_id(MetricId.AVG_ROUNDS, T0, T0 + timedelta(days=7))

    assert first == second
    assert first != other
    assert first.startswith("an_")
