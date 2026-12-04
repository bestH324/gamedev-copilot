"""第九步界面接口测试：任务列表、节点卡/详情、重试与跳过、应用补丁、交付页。

全部用 `FakeStateStore` + 临时产物目录，不连数据库；提交与补丁应用用临时 Git 仓库。
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from commit_fixtures import make_workspace
from fastapi.testclient import TestClient
from support import TASK_ID, TRACE_ID, FakeStateStore

from api.deps import (
    get_artifacts,
    get_commit_workspace,
    get_demo_repo_path,
    get_model,
    get_retriever,
    get_state_store,
)
from api.main import app
from core.artifacts import LocalArtifactStore
from core.commit import CommitWorkspace
from core.demo_project import DEMO_SKILL_PATH
from core.model_client import MockModel
from shared.enums import EventType, NodeStatus


@pytest.fixture
def env(
    tmp_path: Path,
) -> Iterator[tuple[TestClient, FakeStateStore, LocalArtifactStore, CommitWorkspace]]:
    store = FakeStateStore()
    artifacts = LocalArtifactStore(tmp_path / "artifacts")
    workspace = make_workspace(tmp_path)
    app.dependency_overrides[get_state_store] = lambda: store
    app.dependency_overrides[get_artifacts] = lambda: artifacts
    app.dependency_overrides[get_model] = lambda: MockModel()
    # N1 不接检索：走写死上下文兜底，测试不需要数据库里的索引
    app.dependency_overrides[get_retriever] = lambda: None
    app.dependency_overrides[get_commit_workspace] = lambda: workspace
    app.dependency_overrides[get_demo_repo_path] = lambda: workspace.source_repo
    try:
        with TestClient(app) as client:
            yield client, store, artifacts, workspace
    finally:
        app.dependency_overrides.clear()


def _cards(client: TestClient) -> dict[str, dict[str, Any]]:
    payload = client.get(f"/v1/tasks/{TASK_ID}/nodes").json()
    return {card["node"]: card for card in payload["items"]}


def _run(client: TestClient) -> None:
    response = client.post(f"/v1/tasks/{TASK_ID}/run")
    assert response.status_code == 200, response.text


def _command(client: TestClient, command: str, payload: dict[str, Any]) -> Any:
    return client.post(
        f"/v1/tasks/{TASK_ID}/commands",
        json={"command": command, "payload": payload},
    )


def test_ui_page_and_projects(env: tuple[TestClient, FakeStateStore, Any, Any]) -> None:
    client = env[0]
    page = client.get("/ui/")
    assert page.status_code == 200
    assert "节点画布" in page.text
    assert 'id="center-stage"' in page.text

    root = client.get("/")
    assert root.status_code == 200
    assert root.json()["ui"] == "/ui/"

    projects = client.get("/v1/projects").json()
    assert projects["items"][0]["key"] == "demo"


def test_task_list_supports_state_and_trace_search(
    env: tuple[TestClient, FakeStateStore, Any, Any],
) -> None:
    client = env[0]
    body = client.get("/v1/tasks").json()

    assert body["total"] == 1
    assert body["items"][0]["id"] == str(TASK_ID)
    assert body["items"][0]["trace_id"] == TRACE_ID

    assert client.get(f"/v1/tasks?q={TRACE_ID}").json()["total"] == 1
    assert client.get("/v1/tasks?q=TASK-8C1D2A44").json()["total"] == 1
    assert client.get("/v1/tasks?q=not-exists").json()["total"] == 0
    assert client.get("/v1/tasks?state=FAILED").json()["total"] == 0
    assert client.get("/v1/tasks?state=PENDING").json()["total"] == 1


def test_run_exposes_twelve_node_cards(env: tuple[TestClient, FakeStateStore, Any, Any]) -> None:
    client = env[0]
    response = client.post(f"/v1/tasks/{TASK_ID}/run")

    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["node"] for item in body["nodes"]] == ["N1", "N2", "N6"]

    cards = _cards(client)
    assert len(cards) == 12
    assert cards["N1"]["status"] == NodeStatus.SUCCEEDED.value
    assert cards["N1"]["duration_ms"] is not None
    assert cards["N1"]["tokens"]["context"] > 0
    assert cards["N1"]["evidence_count"] > 0
    assert cards["G7"]["status"] == NodeStatus.PENDING.value


def test_node_detail_has_context_input_and_actions(
    env: tuple[TestClient, FakeStateStore, Any, Any],
) -> None:
    client = env[0]
    _run(client)

    detail = client.get(f"/v1/tasks/{TASK_ID}/nodes/N1").json()

    assert detail["status"] == NodeStatus.SUCCEEDED.value
    assert detail["input"]["fragments"]
    assert detail["input"]["used_tokens"] > 0
    actions = {item["id"]: item for item in detail["actions"]}
    assert actions["retry"]["enabled"] is True
    assert actions["skip"]["enabled"] is False
    assert actions["skip"]["reason"]
    assert actions["copy_trace_id"]["enabled"] is True
    assert [item["type"] for item in detail["logs"]] == ["NodeStarted", "NodeCompleted"]


def test_n6_detail_shows_diff_and_apply_action(
    env: tuple[TestClient, FakeStateStore, Any, Any],
) -> None:
    client = env[0]
    _run(client)

    detail = client.get(f"/v1/tasks/{TASK_ID}/nodes/N6").json()

    assert detail["output"]["diff"].startswith("diff --git")
    names = {item["name"] for item in detail["output"]["artifacts"]}
    assert {"patch.diff", "delivery.json"} <= names
    actions = {item["id"]: item for item in detail["actions"]}
    assert actions["apply_patch"]["enabled"] is True


def test_retry_continues_attempt_and_reruns_downstream(
    env: tuple[TestClient, FakeStateStore, Any, Any],
) -> None:
    client, store, _, _ = env
    _run(client)

    response = _command(client, "RetryNode", {"node": "N2"})

    assert response.status_code == 200, response.text
    assert response.json()["accepted"] is True
    cards = _cards(client)
    assert cards["N1"]["attempts"] == 1
    assert cards["N2"]["attempts"] == 2
    assert cards["N6"]["attempts"] == 2

    started = [
        event
        for event in store.events_log
        if event.node_id == "N2" and event.type == EventType.NODE_STARTED.value
    ]
    assert [event.attempt for event in started] == [1, 2]

    detail = client.get(f"/v1/tasks/{TASK_ID}/nodes/N2").json()
    retry = {item["id"]: item for item in detail["actions"]}["retry"]
    assert retry["enabled"] is True


def test_skip_requires_reason_and_stops_codegen(
    env: tuple[TestClient, FakeStateStore, Any, Any],
) -> None:
    client, store, _, _ = env

    missing_reason = _command(client, "SkipNode", {"node": "N1"})
    assert missing_reason.status_code == 422
    assert missing_reason.json()["error"]["code"] == "VALIDATION_ERROR"

    response = _command(client, "SkipNode", {"node": "N1", "reason": "演示跳过上下文装配"})
    assert response.status_code == 200, response.text
    assert _cards(client)["N1"]["status"] == NodeStatus.SKIPPED.value

    run = client.post(f"/v1/tasks/{TASK_ID}/run")
    assert run.status_code == 200
    assert run.json()["skipped"] is True
    assert run.json()["stopped_at"] == "N1"
    assert not any(event.node_id == "N2" for event in store.events_log)

    retried = _command(client, "RetryNode", {"node": "N1"})
    assert retried.status_code == 200, retried.text
    cards = _cards(client)
    assert cards["N1"]["status"] == NodeStatus.SUCCEEDED.value
    assert cards["N2"]["status"] == NodeStatus.SUCCEEDED.value
    assert cards["N6"]["status"] == NodeStatus.SUCCEEDED.value


def test_skip_succeeded_node_is_rejected(
    env: tuple[TestClient, FakeStateStore, Any, Any],
) -> None:
    client = env[0]
    _run(client)

    response = _command(client, "SkipNode", {"node": "N2", "reason": "想跳过"})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "STATE_CONFLICT"


def test_apply_patch_is_idempotent(
    env: tuple[TestClient, FakeStateStore, Any, Any],
) -> None:
    client, store, _, workspace = env
    _run(client)
    target = workspace.source_repo / DEMO_SKILL_PATH
    assert "Mathf.Max" not in target.read_text(encoding="utf-8")

    first = client.post(f"/v1/tasks/{TASK_ID}/patch/apply")

    assert first.status_code == 200, first.text
    body = first.json()
    assert body["applied"] is True
    assert body["already_applied"] is False
    assert body["files"] == [DEMO_SKILL_PATH]
    assert "Mathf.Max" in target.read_text(encoding="utf-8")
    assert any(
        event.type == EventType.DECISION_RECORDED.value
        and event.payload.get("decision") == "apply_patch"
        for event in store.events_log
    )

    second = client.post(f"/v1/tasks/{TASK_ID}/patch/apply")

    assert second.status_code == 200
    assert second.json()["applied"] is False
    assert second.json()["already_applied"] is True


def test_apply_patch_refuses_dirty_worktree(
    env: tuple[TestClient, FakeStateStore, Any, Any],
) -> None:
    client, _, _, workspace = env
    _run(client)
    target = workspace.source_repo / DEMO_SKILL_PATH
    target.write_text(
        target.read_text(encoding="utf-8") + "\n// 手工改动\n", encoding="utf-8"
    )

    response = client.post(f"/v1/tasks/{TASK_ID}/patch/apply")

    assert response.status_code == 409
    assert "未提交改动" in response.json()["error"]["message"]


def test_delivery_page_after_commit(
    env: tuple[TestClient, FakeStateStore, Any, Any],
) -> None:
    client = env[0]
    _run(client)
    assert client.post(f"/v1/tasks/{TASK_ID}/review").status_code == 200

    before = client.get(f"/v1/tasks/{TASK_ID}/delivery").json()
    assert before["report"] is None
    assert before["markdown"] is None
    assert before["efficiency"]["nodes_completed"] == 7
    assert before["efficiency"]["gate_verdict"] == "pass"

    commit = client.post(f"/v1/tasks/{TASK_ID}/commit")
    assert commit.status_code == 200, commit.text
    assert commit.json()["state"] == "DELIVERED"

    after = client.get(f"/v1/tasks/{TASK_ID}/delivery").json()
    report = after["report"]
    assert report is not None
    assert report["trace_id"] == TRACE_ID
    assert report["changes"]["count"] == 1
    assert report["quality"]["gate"]["verdict"] == "pass"
    assert TRACE_ID in after["markdown"]
    assert after["efficiency"]["nodes_completed"] == 12
    assert after["efficiency"]["tokens_total"] > 0
    assert after["efficiency"]["gate_verdict"] == "pass"
    assert _cards(client)["G7"]["status"] == NodeStatus.SUCCEEDED.value


def test_retry_g7_regenerates_report_and_keeps_delivered(
    env: tuple[TestClient, FakeStateStore, Any, Any],
) -> None:
    client = env[0]
    _run(client)
    assert client.post(f"/v1/tasks/{TASK_ID}/review").status_code == 200
    assert client.post(f"/v1/tasks/{TASK_ID}/commit").status_code == 200
    first = client.get(f"/v1/tasks/{TASK_ID}/delivery").json()["report"]
    assert first is not None

    response = _command(client, "RetryNode", {"node": "G7"})

    assert response.status_code == 200, response.text
    body = client.get(f"/v1/tasks/{TASK_ID}").json()
    assert body["state"] == "DELIVERED"
    assert _cards(client)["G7"]["attempts"] == 2
    second = client.get(f"/v1/tasks/{TASK_ID}/delivery").json()["report"]
    assert second is not None
    assert second["report_id"] != first["report_id"]


def test_events_endpoint_returns_lifecycle(
    env: tuple[TestClient, FakeStateStore, Any, Any],
) -> None:
    client = env[0]
    _run(client)

    events = client.get(f"/v1/tasks/{TASK_ID}/events").json()

    assert events["items"][0]["type"] == "TaskCreated"
    assert any(item["node_id"] == "N1" for item in events["items"])
