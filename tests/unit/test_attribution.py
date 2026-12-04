"""第十步四层归因：切片 → 首个失败节点 → 错误类型 → 根因候选。"""

from datetime import timedelta

from metrics_fixtures import T0, delivered_trace, failed_trace, gate_blocked_trace

from core.attribution import attribute
from core.metrics import (
    BaselineSnapshot,
    build_metric_values,
    summarize_window,
)
from shared.enums import MetricId, MetricStatus, TaskLevel


def _metric_window(traces, *, baseline: float = 1.0):
    window = summarize_window(traces, T0, T0 + timedelta(days=1))
    values = build_metric_values(
        window,
        BaselineSnapshot(
            values={MetricId.TASK_SUCCESS_RATE.value: baseline},
            sample_sizes={MetricId.TASK_SUCCESS_RATE.value: 2},
            source="events:prev",
            window_start=T0 - timedelta(days=1),
            window_end=T0,
        ),
    )
    metric = next(
        item for item in values if item.metric_id is MetricId.TASK_SUCCESS_RATE
    )
    return window, metric


def test_attribution_has_four_layers_and_root_cause() -> None:
    traces = [
        delivered_trace(trace_id="GDC-OK", level=TaskLevel.L1),
        failed_trace(trace_id="GDC-FAIL-1"),
        failed_trace(trace_id="GDC-FAIL-2"),
    ]
    window, metric = _metric_window(traces, baseline=1.0)

    assert metric.status is MetricStatus.ANOMALY
    report = attribute(metric, window)

    assert [layer.layer for layer in report.layers] == ["L1", "L2", "L3", "L4"]
    assert report.layers[0].data["slice"] == "L2"
    assert report.layers[1].data["node"] == "N2"
    assert report.layers[1].data["count"] == 2
    assert report.layers[2].data["family"] == "C"
    assert report.layers[2].data["error_type"] == "ModelSchemaError"
    assert report.layers[3].data["selected"] == "K3"
    assert report.root_causes[0].code.value == "K3"
    assert report.root_causes[0].action.target == "prompt.codegen.n2"
    assert "K3" in report.conclusion
    assert any(evidence.startswith("task:GDC-FAIL") for evidence in report.layers[1].evidence)


def test_gate_block_maps_to_game_family_and_knowledge_root_cause() -> None:
    window, metric = _metric_window([gate_blocked_trace(check="meta_check")])

    report = attribute(metric, window)

    assert metric.status is MetricStatus.ANOMALY
    assert report.layers[2].data["family"] == "G"
    assert report.layers[2].data["checks"] == ["meta_check"]
    assert report.layers[3].data["selected"] == "K9"
    assert report.root_causes[0].action.type == "knowledge_entry"


def test_no_anomaly_still_returns_four_layers_without_root_causes() -> None:
    window, metric = _metric_window([delivered_trace()], baseline=1.0)

    assert metric.status is MetricStatus.OK
    report = attribute(metric, window)

    assert [layer.layer for layer in report.layers] == ["L1", "L2", "L3", "L4"]
    assert all(layer.confidence == 0.0 for layer in report.layers)
    assert report.root_causes == []
    assert "未触发异常" in report.conclusion


def test_no_sample_does_not_invent_attribution() -> None:
    window, metric = _metric_window([], baseline=1.0)

    assert metric.status is MetricStatus.NO_SAMPLE
    report = attribute(metric, window)

    assert len(report.layers) == 4
    assert report.root_causes == []
    assert report.conclusion.startswith("任务成功率未触发异常")
