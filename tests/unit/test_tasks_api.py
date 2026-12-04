"""任务接口单测：路由、契约与错误信封；用 FakeStateStore 隔离数据库。"""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from api.deps import get_state_store
from api.main import app
from core.errors import ProjectNotFound, RevisionConflict, TaskNotFound
from core.replay import TaskView
from core.statestore import AppendResult, CreateResult
from shared.enums import TaskLevel, TaskState

TASK_ID = UUID("8c1d2a44-5e6f-4a0b-9d21-c3b7e8f0a412")
PROJECT_ID = UUID("5e1d2a44-5e6f-4a0b-9d21-c3b7e8f0a413")
CREATED_AT = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
TRACE_ID = "GDC-TASK-8C1D2A44-a1b2c3d"


def _view(rev: int = 1, state: TaskState = TaskState.PENDING) -> TaskView:
    return TaskView(
        task_id=TASK_ID,
        project_id=PROJECT_ID,
        task_no="TASK-8C1D2A44",
        trace_id=TRACE_ID,
        title="修复技能冷却负值导致的空引用",
        requirement="技能冷却为负时读取剩余时间会空引用",
        level=TaskLevel.L2,
        level_source="rule:default_l2",
        state=state,
        rev=rev,
        context={},
        created_at=CREATED_AT,
        event_count=rev,
    )


class FakeStateStore:
    def __init__(self) -> None:
        self.view = _view()
        self.created = True
        self.error: Exception | None = None
        self.received_spec: Any = None
        self.received_idempotency_key: str | None = None

    async def create_task(
        self,
        spec: Any,
        *,
        actor: str = "manager",
        idempotency_key: str | None = None,
    ) -> CreateResult:
        self.received_spec = spec
        self.received_idempotency_key = idempotency_key
        self._raise_if_needed()
        return CreateResult(view=self.view, created=self.created)

    async def replay(self, task_id: UUID, at_rev: int | None = None) -> TaskView:
        self._raise_if_needed()
        return self.view

    async def append(
        self,
        task_id: UUID,
        event_type: Any,
        payload: dict[str, Any],
        **kwargs: Any,
    ) -> AppendResult:
        self._raise_if_needed()
        return AppendResult(event_id=uuid4(), rev=self.view.rev + 1, created=True)

    def _raise_if_needed(self) -> None:
        if self.error is not None:
            raise self.error


@pytest.fixture
def fake_store() -> FakeStateStore:
    return FakeStateStore()


@pytest.fixture
def client(fake_store: FakeStateStore) -> Iterator[TestClient]:
    app.dependency_overrides[get_state_store] = lambda: fake_store
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _create_payload() -> dict[str, Any]:
    return {
        "project_id": str(PROJECT_ID),
        "title": "修复技能冷却负值导致的空引用",
        "requirement": "技能冷却为负时读取剩余时间会空引用",
    }


def test_create_task_returns_201_and_replayed_state(
    client: TestClient, fake_store: FakeStateStore
) -> None:
    response = client.post(
        "/v1/tasks", json=_create_payload(), headers={"Idempotency-Key": "demo-1"}
    )

    assert response.status_code == 201
    body = response.json()
    assert body["id"] == str(TASK_ID)
    assert body["state"] == "PENDING"
    assert body["rev"] == 1
    assert body["trace_id"] == TRACE_ID
    assert body["event_count"] == 1
    assert fake_store.received_idempotency_key == "demo-1"


def test_create_task_idempotent_replay_returns_200(
    client: TestClient, fake_store: FakeStateStore
) -> None:
    fake_store.created = False

    response = client.post("/v1/tasks", json=_create_payload())

    assert response.status_code == 200
    assert response.json()["id"] == str(TASK_ID)


def test_get_task_returns_detail(client: TestClient) -> None:
    response = client.get(f"/v1/tasks/{TASK_ID}")

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(TASK_ID)
    assert body["state"] == "PENDING"
    assert body["rev"] == 1


def test_get_missing_task_returns_404_envelope(
    client: TestClient, fake_store: FakeStateStore
) -> None:
    fake_store.error = TaskNotFound(TASK_ID)

    response = client.get(f"/v1/tasks/{TASK_ID}")

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "NOT_FOUND"
    assert error["details"]["task_id"] == str(TASK_ID)


def test_create_with_missing_project_returns_404(
    client: TestClient, fake_store: FakeStateStore
) -> None:
    fake_store.error = ProjectNotFound(PROJECT_ID)

    response = client.post("/v1/tasks", json=_create_payload())

    assert response.status_code == 404
    assert response.json()["error"]["details"]["project_id"] == str(PROJECT_ID)


def test_command_accepts_update_context(client: TestClient) -> None:
    response = client.post(
        f"/v1/tasks/{TASK_ID}/commands",
        json={
            "command": "UpdateTaskContext",
            "base_rev": 1,
            "payload": {"engine": "unity-2022.3"},
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["accepted"] is True
    assert body["rev"] == 2


def test_command_with_stale_base_rev_returns_409(
    client: TestClient, fake_store: FakeStateStore
) -> None:
    fake_store.error = RevisionConflict(
        TASK_ID, expected=1, current=2, trace_id=TRACE_ID
    )

    response = client.post(
        f"/v1/tasks/{TASK_ID}/commands",
        json={"command": "UpdateTaskContext", "base_rev": 1, "payload": {}},
    )

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "STATE_CONFLICT"
    assert error["details"] == {"expected_rev": 1, "current_rev": 2}
    assert error["trace_id"] == TRACE_ID


def test_command_rejects_unknown_command(client: TestClient) -> None:
    response = client.post(
        f"/v1/tasks/{TASK_ID}/commands",
        json={"command": "DropDatabase", "base_rev": 1},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_create_rejects_invalid_body_with_envelope(client: TestClient) -> None:
    response = client.post("/v1/tasks", json={"title": ""})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert error["details"]["errors"]
