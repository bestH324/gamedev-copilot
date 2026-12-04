"""统一 diff 工具测试：生成、解析、越界防护、试应用。"""

import pytest

from core.demo_project import DEMO_FILES, DEMO_SKILL_BUGGY, DEMO_SKILL_FIXED, DEMO_SKILL_PATH
from core.patch import (
    PatchError,
    check_patch_applies,
    make_unified_diff,
    normalize_diff,
    summarize_diff,
)


def test_make_diff_parses_and_applies() -> None:
    patch = make_unified_diff(DEMO_SKILL_PATH, DEMO_SKILL_BUGGY, DEMO_SKILL_FIXED)

    stats = check_patch_applies(patch, DEMO_FILES)

    assert stats.paths == (DEMO_SKILL_PATH,)
    assert stats.files[0].status == "modified"
    assert stats.additions == 2
    assert stats.deletions == 1


def test_normalize_strips_markdown_fence() -> None:
    raw = "```diff\n" + make_unified_diff(
        DEMO_SKILL_PATH, DEMO_SKILL_BUGGY, DEMO_SKILL_FIXED
    ) + "```"

    normalized = normalize_diff(raw)

    assert normalized.startswith("diff --git ")
    assert normalized.endswith("\n")
    assert "```" not in normalized
    assert summarize_diff(normalized).additions == 2


def test_new_file_patch_applies_without_pre_image() -> None:
    patch = """--- /dev/null
+++ b/Assets/Scripts/Battle/Guard.cs
@@ -0,0 +1,2 @@
+// guard
+// created by test
"""

    stats = check_patch_applies(patch, {})

    assert stats.files[0].status == "added"
    assert stats.additions == 2


def test_rejects_path_traversal() -> None:
    patch = """--- a/../evil.cs
+++ b/../evil.cs
@@ -1 +1 @@
-x
+y
"""

    with pytest.raises(PatchError, match="越界"):
        summarize_diff(patch)


def test_rejects_binary_or_headerless_text() -> None:
    with pytest.raises(PatchError):
        normalize_diff("not a patch")
    with pytest.raises(PatchError):
        summarize_diff("--- a/x\n+++ b/x\n")
