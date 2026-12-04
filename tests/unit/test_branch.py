"""G1 分支命名测试：type/slug 推断、整串正则、分段校验。"""

import pytest
from commit_fixtures import TASK_NO
from support import TRACE_ID

from core.branch import (
    build_branch_plan,
    infer_commit_type,
    make_slug,
    slug_from_symbol,
    slug_from_text,
    validate_branch_name,
)
from shared.enums import CommitType


def test_infer_type_prefers_fix_over_feat() -> None:
    assert infer_commit_type("修复技能冷却负值导致的空引用", "") is CommitType.FIX
    assert infer_commit_type("新增技能冷却配置", "") is CommitType.FEAT
    assert infer_commit_type("重构战斗结算", "") is CommitType.REFACTOR
    assert infer_commit_type("优化战斗帧耗时", "") is CommitType.PERF
    assert infer_commit_type("随便改点东西", "") is CommitType.FIX  # Demo 默认值


def test_slug_from_symbol_takes_last_two_segments() -> None:
    assert slug_from_symbol("Battle.Skill.CoolDown") == "skill-cooldown"
    assert slug_from_symbol("Skill") == "skill"
    assert slug_from_symbol(None) == ""


def test_slug_from_english_title_and_fallback() -> None:
    assert slug_from_text("Fix skill cooldown") == "fix-skill-cooldown"
    assert slug_from_text("修复技能冷却负值") == ""
    assert make_slug("修复技能冷却负值", None, TASK_NO) == "task-8c1d2a44"
    assert make_slug("修复技能冷却负值", "Battle.Skill.CoolDown", TASK_NO) == "skill-cooldown"


def test_build_branch_plan_is_valid() -> None:
    plan = build_branch_plan(
        task_type=CommitType.FIX,
        version="0.1.0",
        task_no=TASK_NO,
        title="修复技能冷却负值导致的空引用",
        symbol="Battle.Skill.CoolDown",
        trace_id=TRACE_ID,
        patch_hash="abc123",
        base_sha="a" * 40,
    )

    assert plan.branch == "fix/0.1.0/TASK-8C1D2A44-skill-cooldown"
    assert plan.valid is True
    assert plan.errors == []
    assert plan.slug == "skill-cooldown"


@pytest.mark.parametrize(
    "name",
    [
        "fix/0.1/TASK-8C1D2A44-skill",
        "Fix/0.1.0/TASK-8C1D2A44-skill",
        "fix/0.1.0/task-8c1d2a44-skill",
        "fix/0.1.0/TASK-8C1D2A44-Skill",
        "fix/0.1.0/TASK-8C1D2A44-skill_cooldown",
        "fix/0.1.0/TASK-8C1D2A44-",
        "feature/0.1.0/TASK-8C1D2A44-skill",
        "fix/0.1.0/TASK-8C1D2A44-skill\n",
    ],
)
def test_validate_branch_name_rejects_bad_shapes(name: str) -> None:
    assert validate_branch_name(name)


def test_build_branch_plan_reports_bad_version_and_task_no() -> None:
    plan = build_branch_plan(
        task_type=CommitType.FIX,
        version="1.0",
        task_no="task-1",
        title="修复问题",
        symbol=None,
        trace_id=TRACE_ID,
        patch_hash="abc123",
    )

    assert plan.valid is False
    assert any("version" in item for item in plan.errors)
    assert any("task_id" in item for item in plan.errors)


def test_slug_is_truncated_at_word_boundary() -> None:
    plan = build_branch_plan(
        task_type=CommitType.FEAT,
        version="0.1.0",
        task_no=TASK_NO,
        title="implement super long descriptive branch slug with many words here",
        symbol=None,
        trace_id=TRACE_ID,
        patch_hash="abc",
    )

    assert plan.valid is True
    assert len(plan.slug) <= 40
    assert not plan.slug.endswith("-")
