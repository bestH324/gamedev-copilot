"""G3 提交消息测试：首行结构、scope 三路信号、Trace-ID footer 与校验。"""

from commit_fixtures import TASK_NO, demo_generation, review_inputs
from review_fixtures import FIXED_PATCH
from support import TASK_ID, TRACE_ID

from core.commit_message import (
    CommitDraft,
    build_commit_draft,
    detect_breaking,
    make_subject,
    module_from_path,
    validate_message,
)
from core.patch import make_unified_diff
from shared.enums import CommitType


def _draft(patch: str = FIXED_PATCH, *, title: str = "修复技能冷却负值导致的空引用") -> CommitDraft:
    scope, _, report, gate = review_inputs(patch)
    return build_commit_draft(
        task_id=TASK_ID,
        task_no=TASK_NO,
        trace_id=TRACE_ID,
        title=title,
        requirement="技能冷却为负时读取剩余时间会空引用",
        commit_type=CommitType.FIX,
        scope=scope,
        review=report,
        gate=gate,
        patch_hash=scope.review_hash,
        generation=demo_generation(),
    )


def test_draft_has_conventional_header_and_trace_footer() -> None:
    draft = _draft()

    assert draft.valid is True
    assert draft.errors == []
    assert draft.message.splitlines()[0] == "fix(battle): 修复技能冷却负值导致的空引用"
    assert f"Trace-ID: {TRACE_ID}" in draft.message
    assert f"Refs: task://{TASK_ID}" in draft.message
    assert "门禁 pass" in draft.message


def test_scope_candidates_cover_three_signals_and_path_wins() -> None:
    draft = _draft()

    assert draft.scope == "battle"
    signals = {item.signal for item in draft.scope_candidates}
    assert signals == {"path", "dependency", "content"}
    assert draft.scope_candidates[0].signal == "path"
    assert draft.scope_candidates[0].weight == 3


def test_module_from_path_prefers_scripts_segment() -> None:
    assert module_from_path("Assets/Scripts/Battle/Skill.cs") == "battle"
    assert module_from_path("src/core/review.py") == "core"
    assert module_from_path("README.md") == "readme"


def test_subject_is_capped_at_50_characters() -> None:
    long_title = "修复" * 40
    draft = _draft(title=long_title)

    assert draft.valid is True
    assert len(draft.subject) == 50
    assert draft.message.splitlines()[0].startswith("fix(battle): 修复")


def test_make_subject_strips_trailing_punctuation() -> None:
    assert make_subject("修复冷却问题。", fallback="TASK-1") == "修复冷却问题"
    assert make_subject("   ", fallback="TASK-1") == "TASK-1"


def test_validate_message_rejects_contract_breaks() -> None:
    good = _draft().message

    assert validate_message(good, trace_id=TRACE_ID) == []
    assert validate_message("fix: 没有 scope", trace_id=TRACE_ID)
    assert validate_message("wip(battle): 类型不在枚举", trace_id=TRACE_ID)
    assert validate_message("fix(battle): " + "长" * 51, trace_id=TRACE_ID)
    assert validate_message(
        "fix(battle): 标题\n正文没有空行", trace_id=TRACE_ID
    )
    assert validate_message("fix(battle): 标题\n\nbody", trace_id=TRACE_ID)
    assert not validate_message(
        f"fix(battle): 标题\n\nbody\n\nRefs: x\nTrace-ID: {TRACE_ID}",
        trace_id=TRACE_ID,
    )
    # footer 前没有空行
    assert validate_message(
        f"fix(battle): 标题\n\nbody\nRefs: x\nTrace-ID: {TRACE_ID}",
        trace_id=TRACE_ID,
    )
    assert validate_message(
        f"fix(battle): 标题\n\nbody\n\nRefs: x\nTrace-ID: {TRACE_ID}",
        trace_id="GDC-TASK-OTHER",
    )


def test_breaking_change_is_detected_for_save_files() -> None:
    patch = make_unified_diff("Assets/saves/slot.sav", "v3", "v4")
    scope, _, report, gate = review_inputs(patch)
    draft = build_commit_draft(
        task_id=TASK_ID,
        task_no=TASK_NO,
        trace_id=TRACE_ID,
        title="调整存档格式",
        requirement="存档从 v3 升到 v4",
        commit_type=CommitType.FIX,
        scope=scope,
        review=report,
        gate=gate,
        patch_hash=scope.review_hash,
    )

    assert detect_breaking(scope) is not None
    assert draft.breaking is not None
    assert "BREAKING CHANGE:" in draft.message
