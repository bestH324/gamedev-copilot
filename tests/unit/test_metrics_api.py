"""第十步接口契约：`/metrics`、窗口记录、四层归因、Golden 回归。"""

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from metrics_fixtures import delivered_trace, failed_trace
from support import PROJECT_ID

from api.deps import get_metric_store
from api.main import app
from core.metrics import (
    BaselineSnapshot,
    MetricRecordView,
    summarize_window,
)
from shared.enums import MetricId

TRACES = [
    delivered_trace(trace_id="GDC-API-OK"),
    failed_trace(trace_id="GDC-API-FAIL"),
]


class FakeMetricStore:
    def __init__(self) -> None:
        self.recorded: list[dict[str, object]] = []

    async def compute_window(self, start, end, *, project_id=None):
        return summarize_window(TRACES, start, end, project_id=PROJECT_ID)

    async def baseline(self, start, end, *, project_id=None):
        return BaselineSnapshot(
            values={MetricId.TASK_SUCCESS_RATE.value: 1.0},
            sample_sizes={MetricId.TASK_SUCCESS_RATE.value: 2},
            source="events:prev",
            window_start=start - (end - start),
            window_end=start,
        )

    async def record_window(self, start, end, *, project_id, source="events"):
        self.recorded.append(
            {"project_id": project_id, "start": start, "end": end, "source": source}
        )
        return [
            MetricRecordView(
                record_id=UUID("00000000-0000-0000-0000-000000000001"),
                project_id=project_id,
                metric_id=MetricId.TASK_SUCCESS_RATE,
                window_start=start,
                window_end=end,
                value=0.5,
                unit="ratio",
                sample_size=2,
                source=source,
                dimensions={},
                computed_at=datetime.now(UTC),
            )
        ]

    async def list_records(self, *, project_id=None, start=None, end=None, limit=200):
        return [], 0


@pytest.fixture
def client() -> Iterator[tuple[TestClient, FakeMetricStore]]:
    store = FakeMetricStore()
    app.dependency_overrides[get_metric_store] = lambda: store
    try:
        with TestClient(app) as test_client:
            yield test_client, store
    finally:
        app.dependency_overrides.clear()


def test_metrics_endpoint_returns_four_values(
    client: tuple[TestClient, FakeMetricStore],
) -> None:
    response = client[0].get(f"/v1/metrics?project_id={PROJECT_ID}&window=7d")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["baseline_source"] == "events:prev"
    assert [item["metric_id"] for item in body["values"]] == [
        "task.success_rate",
        "capability.codegen.first_pass_rate",
        "latency.avg_task_ms",
        "efficiency.avg_rounds",
    ]
    success = body["values"][0]
    assert success["value"] == 0.5
    assert success["baseline"] == 1.0
    assert success["status"] == "anomaly"
    assert [item["metric_id"] for item in body["anomalies"]] == ["task.success_rate"]


def test_metrics_alias_matches_v1(client: tuple[TestClient, FakeMetricStore]) -> None:
    alias = client[0].get("/metrics")
    canonical = client[0].get("/v1/metrics")

    assert alias.status_code == 200
    assert alias.json()["values"] == canonical.json()["values"]


def test_metrics_rejects_bad_window(client: tuple[TestClient, FakeMetricStore]) -> None:
    response = client[0].get("/v1/metrics?window=7x")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_attribution_endpoint_returns_four_layers(
    client: tuple[TestClient, FakeMetricStore],
) -> None:
    response = client[0].get(
        "/v1/metrics/attribution",
        params={"metric_id": "task.success_rate", "project_id": str(PROJECT_ID)},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "anomaly"
    assert [layer["layer"] for layer in body["layers"]] == ["L1", "L2", "L3", "L4"]
    assert body["layers"][1]["data"]["node"] == "N2"
    assert body["root_causes"][0]["code"] == "K3"
    assert body["anomaly_id"].startswith("an_")


def test_record_window_writes_metric_records(
    client: tuple[TestClient, FakeMetricStore],
) -> None:
    response = client[0].post(
        "/v1/metrics/windows",
        json={"project_id": str(PROJECT_ID), "window": "7d"},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["recorded"] == 1
    assert body["items"][0]["metric_id"] == "task.success_rate"
    assert client[1].recorded[0]["source"] == "events"


def test_record_window_rejects_start_without_end(
    client: tuple[TestClient, FakeMetricStore],
) -> None:
    response = client[0].post(
        "/v1/metrics/windows",
        json={
            "project_id": str(PROJECT_ID),
            "start": "2026-12-01T00:00:00Z",
        },
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_records_query_returns_envelope(
    client: tuple[TestClient, FakeMetricStore],
) -> None:
    response = client[0].get(f"/v1/metrics/records?project_id={PROJECT_ID}")

    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0, "limit": 200}


def test_golden_endpoints(client: tuple[TestClient, FakeMetricStore]) -> None:
    golden_set = client[0].get("/v1/golden")
    assert golden_set.status_code == 200
    assert len(golden_set.json()["cases"]) == 5

    run = client[0].post("/v1/golden/run")
    assert run.status_code == 200
    body = run.json()
    assert body["total"] == 5
    assert body["passed"] == 5
    assert body["all_passed"] is True
