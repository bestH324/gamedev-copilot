"""工作区接口契约：文件树 + 文本预览（左栏）。"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support import PROJECT_ID

from api.deps import get_demo_repo_path
from api.main import app
from api.routers.files import read_index_meta


def _repo(root: Path) -> Path:
    (root / "Assets" / "Battle").mkdir(parents=True)
    (root / "Assets" / "Battle" / "Skill.cs").write_text(
        "namespace Battle { class Skill {} }\n", encoding="utf-8"
    )
    (root / "README.md").write_text("# demo repo\n", encoding="utf-8")
    return root


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    repo = _repo(tmp_path)
    app.dependency_overrides[get_demo_repo_path] = lambda: repo
    app.dependency_overrides[read_index_meta] = lambda: (True, {"Assets/Battle/Skill.cs": 2})
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_tree_merges_disk_and_index(client: TestClient, tmp_path: Path) -> None:
    response = client.get(f"/v1/projects/{PROJECT_ID}/files")

    assert response.status_code == 200
    body = response.json()
    assert body["root"] == tmp_path.name
    assert body["total"] == 2
    assert body["index_available"] is True
    by_path = {item["path"]: item for item in body["items"]}
    assert by_path["Assets/Battle/Skill.cs"]["indexed"] is True
    assert by_path["Assets/Battle/Skill.cs"]["symbols"] == 2
    assert by_path["Assets/Battle/Skill.cs"]["lang"] == "csharp"
    assert by_path["README.md"]["indexed"] is False


def test_tree_degrades_when_index_unavailable(client: TestClient) -> None:
    app.dependency_overrides[read_index_meta] = lambda: (False, {})

    body = client.get(f"/v1/projects/{PROJECT_ID}/files").json()

    assert body["index_available"] is False
    assert all(item["indexed"] is False for item in body["items"])


def test_content_returns_text(client: TestClient) -> None:
    response = client.get(
        f"/v1/projects/{PROJECT_ID}/files/content",
        params={"path": "Assets/Battle/Skill.cs"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["lang"] == "csharp"
    assert "class Skill" in body["text"]
    assert body["truncated"] is False


@pytest.mark.parametrize("bad", ["../outside.txt", "Assets/../../outside.txt"])
def test_content_rejects_escape(client: TestClient, bad: str) -> None:
    response = client.get(f"/v1/projects/{PROJECT_ID}/files/content", params={"path": bad})

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_content_missing_file(client: TestClient) -> None:
    response = client.get(
        f"/v1/projects/{PROJECT_ID}/files/content", params={"path": "Assets/Nope.cs"}
    )

    assert response.status_code == 404
