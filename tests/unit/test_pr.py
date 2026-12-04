"""G6 PR 描述测试：九段结构、Trace-ID、回滚命令、证据不造假。"""

from datetime import UTC, datetime

from commit_fixtures import TASK_NO, demo_generation, make_plan, make_workspace, review_inputs
from review_fixtures import FIXED_PATCH
from support import TASK_ID, TRACE_ID

from core.commit import CommitFile, CommitResult, HookResult
from core.commit_message import build_commit_draft
from core.pr import build_pull_request
from shared.enums import CommitType, HookStatus

SECTION_TITLES = [
    "变更概述",
    "改动清单",
    "关键实现",
    "视觉证据",
    "性能证据",
    "测试说明",
    "风险与回滚",
    "热更标记",
    "追溯",
]


def _build(tmp_path):
    workspace = make_workspace(tmp_path)
    scope, _, report, gate = review_inputs(FIXED_PATCH)
    plan = make_plan(workspace=workspace, patch_hash=scope.review_hash)
    draft = build_commit_draft(
        task_id=TASK_ID,
        task_no=TASK_NO,
        trace_id=TRACE_ID,
        title="修复技能冷却负值导致的空引用",
        requirement="技能冷却为负时读取剩余时间会空引用",
        commit_type=CommitType.FIX,
        scope=scope,
        review=report,
        gate=gate,
        patch_hash=scope.review_hash,
        generation=demo_generation(),
    )
    commit = CommitResult(
        commit_sha="a" * 40,
        tree_sha="b" * 40,
        branch=plan.branch,
        base_branch="main",
        base_sha=plan.base_sha,
        message=draft.message,
        trace_id=TRACE_ID,
        patch_hash=plan.patch_hash,
        files=[
            CommitFile(
                path="Assets/Scripts/Battle/Skill.cs",
                status="modified",
                additions=2,
                deletions=1,
            )
        ],
        additions=2,
        deletions=1,
        hooks=[
            HookResult(
                hook="H5",
                name="提交消息规范",
                status=HookStatus.PASS,
                detail="ok",
            )
        ],
        author_name="GDC Demo",
        author_email="demo@gdc.local",
        created_at=datetime.now(UTC),
    )
    pr = build_pull_request(
        task_id=TASK_ID,
        task_no=TASK_NO,
        trace_id=TRACE_ID,
        title="修复技能冷却负值导致的空引用",
        requirement="技能冷却为负时读取剩余时间会空引用",
        plan=plan,
        commit=commit,
        draft=draft,
        review=report,
        gate=gate,
        generation=demo_generation(),
    )
    return pr, commit, plan, report, gate


def test_pr_has_exactly_nine_sections_in_order(tmp_path) -> None:
    pr, *_ = _build(tmp_path)

    assert [section.index for section in pr.sections] == list(range(1, 10))
    assert [section.title for section in pr.sections] == SECTION_TITLES
    for section in pr.sections:
        assert section.content.strip()


def test_pr_markdown_carries_trace_id_and_rollback(tmp_path) -> None:
    pr, commit, *_ = _build(tmp_path)

    assert pr.head_sha == commit.commit_sha
    assert pr.markdown.count(TRACE_ID) >= 2
    assert f"Trace-ID: `{TRACE_ID}`" in pr.markdown
    assert f"git revert {commit.commit_sha}" in pr.markdown
    assert pr.rollback_command == f"git revert {commit.commit_sha}"
    assert pr.idempotency_key == f"{TASK_ID}:{commit.commit_sha}"
    assert pr.markdown.splitlines()[0] == "# fix(battle): 修复技能冷却负值导致的空引用"


def test_evidence_sections_are_honest(tmp_path) -> None:
    pr, *_ = _build(tmp_path)
    by_title = {section.title: section.content for section in pr.sections}

    assert "不适用" in by_title["视觉证据"]
    assert "不适用" in by_title["性能证据"]
    assert "未执行" in by_title["测试说明"]
    assert "TODO" not in pr.markdown
    assert "截图：" not in pr.markdown


def test_files_and_traceability_details(tmp_path) -> None:
    pr, commit, plan, report, gate = _build(tmp_path)
    by_title = {section.title: section.content for section in pr.sections}

    assert "`Assets/Scripts/Battle/Skill.cs`" in by_title["改动清单"]
    assert "+2 / -1" in by_title["改动清单"]
    assert report.report_id in by_title["追溯"]
    assert gate.gate_id in by_title["追溯"]
    assert plan.branch in by_title["追溯"]
    assert commit.commit_sha in by_title["追溯"]
