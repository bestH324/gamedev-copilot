"""G4 提交测试：临时索引隔离、分支前进、钩子失败全回滚、工作区不被污染。"""

from pathlib import Path

import pytest
from commit_fixtures import make_plan, make_workspace, review_inputs
from review_fixtures import FIXED_PATCH
from support import TASK_ID, TRACE_ID

from core.commit import (
    CommitWorkspace,
    commit_patch,
    run_hooks,
)
from core.commit_message import CommitDraft, build_commit_draft
from core.demo_project import DEMO_SKILL_BUGGY, DEMO_SKILL_PATH
from core.errors import CommitHookError
from core.git_repo import branch_sha, log_subjects, run_git
from core.patch import make_unified_diff
from shared.enums import CommitType


def _draft(patch: str = FIXED_PATCH) -> CommitDraft:
    scope, _, report, gate = review_inputs(patch)
    return build_commit_draft(
        task_id=TASK_ID,
        task_no="TASK-8C1D2A44",
        trace_id=TRACE_ID,
        title="修复技能冷却负值导致的空引用",
        requirement="技能冷却为负时读取剩余时间会空引用",
        commit_type=CommitType.FIX,
        scope=scope,
        review=report,
        gate=gate,
        patch_hash=scope.review_hash,
    )


def _bare_show(workspace: CommitWorkspace, rev: str, path: str) -> str:
    result = run_git(
        ["--git-dir", str(workspace.bare_repo.resolve()), "show", f"{rev}:{path}"],
        cwd=workspace.bare_repo.resolve().parent,
    )
    return result.stdout


def test_commit_writes_object_and_advances_branch(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    scope, _, _, _ = review_inputs(FIXED_PATCH)
    plan = make_plan(workspace=workspace, patch_hash=scope.review_hash)
    draft = _draft()

    result = commit_patch(
        workspace=workspace,
        plan=plan,
        draft=draft,
        patch_text=FIXED_PATCH,
        scope=scope,
    )

    assert len(result.commit_sha) == 40
    assert result.tree_sha
    assert result.branch == plan.branch
    assert branch_sha(workspace.bare_repo, plan.branch) == result.commit_sha
    assert "Mathf.Max(0, next)" in _bare_show(workspace, result.commit_sha, DEMO_SKILL_PATH)
    assert log_subjects(workspace.bare_repo, grep=TRACE_ID)


def test_commit_does_not_touch_worktree_or_staging_area(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    readme = workspace.source_repo / "README.md"
    readme.write_text("local edit\n", encoding="utf-8")
    scope, _, _, _ = review_inputs(FIXED_PATCH)
    plan = make_plan(workspace=workspace, patch_hash=scope.review_hash)

    commit_patch(
        workspace=workspace,
        plan=plan,
        draft=_draft(),
        patch_text=FIXED_PATCH,
        scope=scope,
    )

    assert readme.read_text(encoding="utf-8") == "local edit\n"
    assert (workspace.source_repo / DEMO_SKILL_PATH).read_text(
        encoding="utf-8"
    ) == DEMO_SKILL_BUGGY
    status = run_git(["status", "--porcelain"], cwd=workspace.source_repo).stdout
    staged = run_git(["diff", "--cached", "--name-only"], cwd=workspace.source_repo).stdout
    assert "README.md" in status
    assert staged.strip() == ""


def test_hook_failure_rolls_back_and_leaves_branch_at_base(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    scope, _, _, _ = review_inputs(FIXED_PATCH)
    plan = make_plan(workspace=workspace, patch_hash=scope.review_hash)
    broken = _draft().model_copy(update={"message": "fix(battle): 没有 Trace-ID\n"})

    with pytest.raises(CommitHookError) as excinfo:
        commit_patch(
            workspace=workspace,
            plan=plan,
            draft=broken,
            patch_text=FIXED_PATCH,
            scope=scope,
        )

    assert "H5" in excinfo.value.failed
    assert branch_sha(workspace.bare_repo, plan.branch) == plan.base_sha
    # 裸仓库里仍然只有基线一个提交：失败的钩子没有留下半提交
    assert len(log_subjects(workspace.bare_repo)) == 1


def test_secret_in_added_lines_blocks_commit(tmp_path: Path) -> None:
    secret_patch = make_unified_diff(
        DEMO_SKILL_PATH,
        DEMO_SKILL_BUGGY,
        DEMO_SKILL_BUGGY.replace(
            "public int CoolDown { get; private set; }",
            'public int CoolDown { get; private set; }\n\n'
            '        private const string ApiKey = "abcdef1234567890";',
        ),
    )
    workspace = make_workspace(tmp_path)
    scope, _, report, gate = review_inputs(secret_patch)
    plan = make_plan(workspace=workspace, patch_hash=scope.review_hash)
    draft = build_commit_draft(
        task_id=TASK_ID,
        task_no="TASK-8C1D2A44",
        trace_id=TRACE_ID,
        title="提交敏感信息",
        requirement="密钥被写进代码",
        commit_type=CommitType.FIX,
        scope=scope,
        review=report,
        gate=gate,
        patch_hash=scope.review_hash,
    )

    with pytest.raises(CommitHookError) as excinfo:
        commit_patch(
            workspace=workspace,
            plan=plan,
            draft=draft,
            patch_text=secret_patch,
            scope=scope,
        )

    assert excinfo.value.failed == ["H9"]


def test_large_patch_blocks_commit(tmp_path: Path) -> None:
    workspace = make_workspace(tmp_path)
    small = CommitWorkspace(
        source_repo=workspace.source_repo,
        bare_repo=workspace.bare_repo,
        max_patch_bytes=10,
    )
    scope, _, _, _ = review_inputs(FIXED_PATCH)
    plan = make_plan(workspace=small, patch_hash=scope.review_hash)

    with pytest.raises(CommitHookError) as excinfo:
        commit_patch(
            workspace=small,
            plan=plan,
            draft=_draft(),
            patch_text=FIXED_PATCH,
            scope=scope,
        )

    assert "H8" in excinfo.value.failed


def test_run_hooks_returns_all_nine_with_honest_statuses() -> None:
    scope, _, _, _ = review_inputs(FIXED_PATCH)
    hooks = run_hooks(
        patch_text=FIXED_PATCH,
        message=_draft().message,
        trace_id=TRACE_ID,
        scope=scope,
        max_patch_bytes=2_000_000,
    )

    assert [item.hook for item in hooks] == [f"H{index}" for index in range(1, 10)]
    statuses = {item.hook: item.status.value for item in hooks}
    assert statuses["H5"] == "pass"
    assert statuses["H6"] == "pass"
    assert statuses["H7"] == "pass"
    assert statuses["H8"] == "pass"
    assert statuses["H9"] == "pass"
    assert statuses["H3"] == "skipped"
    assert all(item.detail for item in hooks)
