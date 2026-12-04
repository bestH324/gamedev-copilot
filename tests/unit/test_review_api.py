"""`POST/GET /v1/tasks/{id}/review` 契约测试：不连库，替换 StateStore 与产物目录。"""

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support import TASK_ID, FakeStateStore

from api.deps import get_artifacts, get_state_store
from api.main import app
from chain.codegen import run_codegen_chain
from core.artifacts import LocalArtifactStore
from core.model_client import MockModel


def _prepare_task(tmp_path: Path) -> tuple[FakeStateStore, LocalArtifactStore]:
    store = FakeStateStore()
    artifacts = LocalArtifactStore(tmp_path)
    asyncio.run(
        run_codegen_chain(
            TASK_ID,
            store=store,  # type: ignore[arg-type]
            model=MockModel(),
            artifacts=artifacts,
        )
    )
    return store, artifacts


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    store, artifacts = _prepare_task(tmp_path)
    app.dependency_overrides[get_state_store] = lambda: store
    app.dependency_overrides[get_artifacts] = lambda: artifacts
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


def test_post_review_returns_report_and_gate(client: TestClient) -> None:
    response = client.post(f"/v1/tasks/{TASK_ID}/review")

    assert response.status_code == 200
    body = response.json()
    assert body["report"]["verdict"] == "approve"
    assert body["gate"]["verdict"] == "pass"
    assert set(body["gate"]["checks"]) == {
        "incremental_static",
        "review_gate",
        "meta_check",
        "asset_valid",
        "dependency",
    }
    assert body["report"]["review_hash"] == body["gate"]["current_hash"]


def test_get_review_reads_latest_artifacts(client: TestClient) -> None:
    created = client.post(f"/v1/tasks/{TASK_ID}/review").json()
    response = client.get(f"/v1/tasks/{TASK_ID}/review")

    assert response.status_code == 200
    body = response.json()
    assert body["report"]["report_id"] == created["report"]["report_id"]
    assert body["gate"]["gate_id"] == created["gate"]["gate_id"]


def test_review_404_before_first_run(tmp_path: Path) -> None:
    store, artifacts = _prepare_task(tmp_path)
    app.dependency_overrides[get_state_store] = lambda: store
    app.dependency_overrides[get_artifacts] = lambda: artifacts
    try:
        with TestClient(app) as test_client:
            response = test_client.get(f"/v1/tasks/{TASK_ID}/review")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_review_409_without_patch(tmp_path: Path) -> None:
    store = FakeStateStore()
    artifacts = LocalArtifactStore(tmp_path)
    app.dependency_overrides[get_state_store] = lambda: store
    app.dependency_overrides[get_artifacts] = lambda: artifacts
    try:
        with TestClient(app) as test_client:
            response = test_client.post(f"/v1/tasks/{TASK_ID}/review")
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "STATE_CONFLICT"
