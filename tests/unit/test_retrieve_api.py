"""`POST /v1/retrieve` 契约测试：不连库，替换 StateStore 与 Retriever。"""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from api.deps import get_retriever, get_state_store
from api.main import app
from core.code_parser import iter_repo_files, parse_file
from core.demo_project import DEMO_FILES
from core.indexer import IndexedSymbol, IndexStats
from core.replay import TaskView
from core.retrieval import Retriever
from shared.enums import TaskLevel, TaskState

TASK_ID = UUID("8c1d2a44-5e6f-4a0b-9d21-c3b7e8f0a412")
PROJECT_ID = UUID("5e1d2a44-5e6f-4a0b-9d21-c3b7e8f0a413")


class StaticIndexer:
    def __init__(self, symbols: list[IndexedSymbol]) -> None:
        self._symbols = symbols

    async def ensure_indexed(self, project_id, root, *, force=False) -> IndexStats:
        return IndexStats(
            project_id=project_id,
            root=str(root),
            files=1,
            symbols=len(self._symbols),
            index_ver="iv_api",
            changed=False,
            duration_ms=0,
        )

    async def load_symbols(self, project_id) -> list[IndexedSymbol]:
        return list(self._symbols)

    async def index_ver(self, project_id) -> str | None:
        return "iv_api"


class FakeStateStore:
    def __init__(self, view: TaskView) -> None:
        self.view = view

    async def replay(self, task_id: UUID, at_rev: int | None = None) -> TaskView:
        return self.view


def _view() -> TaskView:
    return TaskView(
        task_id=TASK_ID,
        project_id=PROJECT_ID,
        task_no="TASK-8C1D2A44",
        trace_id="GDC-TASK-8C1D2A44-a1b2c3d",
        title="修复技能冷却负值导致的空引用",
        requirement="技能冷却为负时读取剩余时间会空引用",
        level=TaskLevel.L2,
        level_source="rule:default_l2",
        state=TaskState.PENDING,
        rev=1,
        context={},
        created_at=datetime(2026, 12, 4, 9, 0, tzinfo=UTC),
        event_count=1,
    )


def _symbols(root: Path) -> list[IndexedSymbol]:
    result: list[IndexedSymbol] = []
    for path, lang in iter_repo_files(root):
        parsed = parse_file(root, path, lang)
        for symbol in parsed.symbols:
            result.append(
                IndexedSymbol(
                    symbol_id=uuid4(),
                    file_id=uuid4(),
                    path=parsed.path,
                    lang=parsed.lang,
                    fqn=symbol.fqn,
                    kind=symbol.kind,
                    signature=symbol.signature,
                    docstring=symbol.docstring,
                    modifiers=symbol.modifiers,
                    start_line=symbol.start_line,
                    end_line=symbol.end_line,
                )
            )
    return result


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    for relative, content in DEMO_FILES.items():
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")

    retriever = Retriever(
        StaticIndexer(_symbols(tmp_path)),
        tmp_path,
        budget_tokens=140,
    )
    app.dependency_overrides[get_state_store] = lambda: FakeStateStore(_view())
    app.dependency_overrides[get_retriever] = lambda: retriever
    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()


def test_retrieve_returns_fragments_contract(client: TestClient) -> None:
    response = client.post(
        "/v1/retrieve",
        json={
            "task_id": str(TASK_ID),
            "node": "N1",
            "overrides": {"query": "技能冷却负值导致的空引用"},
            "budget": {"tokens": 140},
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["index_ver"] == "iv_api"
    assert body["req_id"].startswith("rq_")
    assert body["frag_set_id"].startswith("fs_")

    fragments = body["fragments"]
    assert fragments[0]["frag_id"] == "fr_req"
    code = [item for item in fragments if item["scope"] == "project"]
    assert code
    assert all(item["sources"] for item in code)
    assert all(item["score"] > 0 for item in code)
    assert all(item["consume_kind"] == "code_snippet" for item in code)
    assert any(item["payload"]["symbol"] == "Battle.Skill.CoolDown" for item in code)
    assert body["stats"]["routes"]["R1"] > 0
    assert body["stats"]["routes"]["R5"] > 0
    assert body["dropped"]
    assert all(item["reason"] for item in body["dropped"])


def test_retrieve_rejects_missing_task_id(client: TestClient) -> None:
    response = client.post("/v1/retrieve", json={"node": "N1"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_retrieve_defaults_to_requirement_query(client: TestClient) -> None:
    response = client.post(
        "/v1/retrieve",
        json={"task_id": str(TASK_ID)},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["fragments"][0]["payload"]["content"] == "技能冷却为负时读取剩余时间会空引用"
    assert any(item["payload"]["symbol"] == "Battle.Skill.CoolDown" for item in body["fragments"])
