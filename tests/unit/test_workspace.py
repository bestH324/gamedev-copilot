"""工作区文件纯函数：扫描、语言识别、越界与二进制拒绝。"""

from pathlib import Path

import pytest

from core.errors import WorkspacePathError
from core.workspace import language_of, read_text, resolve_within, scan_files


def make_repo(root: Path) -> Path:
    (root / "Assets" / "Scripts" / "Battle").mkdir(parents=True)
    (root / "Assets" / "Scripts" / "Battle" / "Skill.cs").write_text(
        "class Skill {}\n", encoding="utf-8"
    )
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    (root / "Assets" / "Skill.cs.meta").write_text("guid: 1\n", encoding="utf-8")
    return root


def test_scan_lists_files_with_language(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    files = scan_files(repo)

    assert [item.path for item in files] == [
        "Assets/Scripts/Battle/Skill.cs",
        "Assets/Skill.cs.meta",
        "README.md",
    ]
    by_path = {item.path: item for item in files}
    assert by_path["Assets/Scripts/Battle/Skill.cs"].lang == "csharp"
    assert by_path["README.md"].lang == "markdown"
    meta = repo / "Assets" / "Skill.cs.meta"
    assert by_path["Assets/Skill.cs.meta"].size_bytes == meta.stat().st_size


def test_scan_skips_ignored_and_hidden_dirs(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    for ignored in (".git", "Library", "obj", "node_modules"):
        (repo / ignored).mkdir()
        (repo / ignored / "noise.cs").write_text("// noise\n", encoding="utf-8")

    paths = [item.path for item in scan_files(repo)]

    ignored_prefixes = (".git/", "Library/", "obj/", "node_modules/")
    assert all(not path.startswith(ignored_prefixes) for path in paths)
    assert "Assets/Scripts/Battle/Skill.cs" in paths


def test_scan_missing_root_returns_empty(tmp_path: Path) -> None:
    assert scan_files(tmp_path / "nope") == []


def test_read_text_returns_body_and_truncation(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    text, truncated = read_text(repo, "README.md", max_bytes=4)

    assert text == "# de"
    assert truncated is True


def test_read_text_rejects_binary(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo / "Assets" / "blob.asset").write_bytes(b"\x00\x01\x02binary")

    with pytest.raises(WorkspacePathError, match="二进制"):
        read_text(repo, "Assets/blob.asset")


@pytest.mark.parametrize("bad", ["../secret.txt", "Assets/../../etc/passwd", ""])
def test_resolve_rejects_escape_and_empty(tmp_path: Path, bad: str) -> None:
    repo = make_repo(tmp_path)

    with pytest.raises(WorkspacePathError):
        resolve_within(repo, bad)


def test_read_text_missing_file(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)

    with pytest.raises(WorkspacePathError, match="不存在"):
        read_text(repo, "Assets/Nope.cs")


def test_language_of_unknown_suffix() -> None:
    assert language_of("a.unknown") is None
    assert language_of("a.CS") == "csharp"
