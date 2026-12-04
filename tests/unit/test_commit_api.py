"""`POST/GET /v1/tasks/{id}/commit` 与 `GET .../pr` 契约测试。"""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from commit_fixtures import make_workspace
from fastapi.testclient import TestClient
from review_fixtures import EMPTY_PATCH
from support import TASK_ID, FakeStateStore

from api.deps import get_artifacts, get_commit_workspace, get_state_store
from api.main import app
from chain.codegen import run_codegen_chain
from chain.review import run_review_chain
from core.artifacts import LocalArtifactStore
from core.commit import CommitWorkspace
from core.model_client import MockModel


def _prepare(
    tmp_path: Path,
    *,
    patch: str | None = None,
    review: bool = True,
) -> tuple[FakeStateStore, LocalArtifactStore, CommitWorkspace]:
    store = FakeStateStore()
    artifacts = LocalArtifactStore(tmp_path / "artifacts")
    workspace = make_workspace(tmp_path)
    asyncio.run(
        run_codegen_chain(
            TASK_ID,
            store=store,  # type: ignore[arg-type]
            model=MockModel(),
            artifacts=artifacts,
        )
    )
    if patch is not None:
        asyncio.run(artifacts.put_text(TASK_ID, "patch.diff", patch, kind="text/x-diff"))
    if review:
        asyncio.run(
            run_review_chain(
                TASK_ID,
                store=store,  # type: ignore[arg-type]
                artifacts=artifacts,
            )
        )
    return store, artifacts, workspace


@contextmanager
def _client(
    store: FakeStateStore,
    artifacts: LocalArtifactStore,
    workspace: CommitWorkspace,
) -> Iterator[TestClient]:
    app.dependency_overrides[get_state_store] = lambda: store
    app.dependency_overrides[get_artifacts] = lambda: artifacts
    app.dependency_overrides[get_commit_workspace] = lambda: workspace
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with _client(*_prepare(tmp_path)) as test_client:
        yield test_client


def test_post_commit_returns_commit_and_pr(client: TestClient) -> None:
    response = client.post(f"/v1/tasks/{TASK_ID}/commit")

    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "DELIVERED"
    assert len(body["commit"]["commit_sha"]) == 40
    assert body["branch"].startswith("fix/0.1.0/TASK-8C1D2A44-")
    assert [section["index"] for section in body["pr"]["sections"]] == list(range(1, 10))
    assert body["pr"]["head_sha"] == body["commit"]["commit_sha"]
    assert body["pr"]["trace_id"] == body["trace_id"]


def test_get_commit_reads_latest_artifacts(client: TestClient) -> None:
    created = client.post(f"/v1/tasks/{TASK_ID}/commit").json()

    response = client.get(f"/v1/tasks/{TASK_ID}/commit")

    assert response.status_code == 200
    body = response.json()
    assert body["commit"]["commit_sha"] == created["commit"]["commit_sha"]
    assert body["pr"]["pr_id"] == created["pr"]["pr_id"]


def test_get_pr_returns_markdown(client: TestClient) -> None:
    created = client.post(f"/v1/tasks/{TASK_ID}/commit").json()

    response = client.get(f"/v1/tasks/{TASK_ID}/pr")

    assert response.status_code == 200
    assert created["trace_id"] in response.text
    assert response.text.startswith("# fix(battle):")
    assert "## 9. 追溯" in response.text


def test_commit_404_before_first_run(tmp_path: Path) -> None:
    with _client(*_prepare(tmp_path)) as test_client:
        response = test_client.get(f"/v1/tasks/{TASK_ID}/commit")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_commit_409_without_review(tmp_path: Path) -> None:
    with _client(*_prepare(tmp_path, review=False)) as test_client:
        response = test_client.post(f"/v1/tasks/{TASK_ID}/commit")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "STATE_CONFLICT"
    assert "评审" in response.json()["error"]["message"]


def test_blocked_gate_returns_409_with_blocking(tmp_path: Path) -> None:
    with _client(*_prepare(tmp_path, patch=EMPTY_PATCH)) as test_client:
        response = test_client.post(f"/v1/tasks/{TASK_ID}/commit")

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "STATE_CONFLICT"
    assert error["details"]["blocking"]
