from collections.abc import Iterator
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from api.main import app
from api.routers import health as health_router
from shared import __version__


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


def test_health_returns_ok(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "gdc-api"
    assert body["version"] == __version__
    assert datetime.fromisoformat(body["time"]).tzinfo is not None


def test_root_points_to_docs_and_health(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert response.json()["docs"] == "/docs"


def test_v1_health_reports_ok_when_database_reachable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _up(timeout_s: float = 2.0) -> bool:
        return True

    monkeypatch.setattr(health_router, "ping_database", _up)

    response = client.get("/v1/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["checks"]["database"] == "ok"


def test_v1_health_degrades_when_database_unreachable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _down(timeout_s: float = 2.0) -> bool:
        return False

    monkeypatch.setattr(health_router, "ping_database", _down)

    response = client.get("/v1/health")

    assert response.status_code == 200
    assert response.json()["status"] == "degraded"
    assert response.json()["checks"]["database"] == "down"


def test_version_reports_contract_version(client: TestClient) -> None:
    response = client.get("/v1/version")

    assert response.status_code == 200
    body = response.json()
    assert body["api"] == "v1"
    assert body["app_version"] == __version__
    assert body["schema_version"] is None
