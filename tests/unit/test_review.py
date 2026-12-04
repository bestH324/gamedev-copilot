"""评审领域测试：R1 解析、R2 三条规则、R6 verdict 与 hash。"""

from uuid import UUID

import pytest
from review_fixtures import (
    EMPTY_PATCH,
    FIXED_PATCH,
    MAGIC_PATCH,
    NAMING_PATCH,
    added_asset_patch,
)

from core.demo_project import DEMO_SKILL_BUGGY, DEMO_SKILL_FIXED
from core.patch import make_unified_diff
from core.review import (
    ReviewError,
    build_report,
    build_scope,
    compute_review_hash,
    determine_verdict,
    make_stats,
)
from core.review_rules import RULES, run_rules
from shared.enums import ReviewSeverity, ReviewVerdict

TASK_ID = UUID("8c1d2a44-5e6f-4a0b-9d21-c3b7e8f0a412")


def test_parse_patch_keeps_added_line_numbers_and_language() -> None:
    scope = build_scope(FIXED_PATCH)

    assert len(scope.files) == 1
    changed = scope.files[0]
    assert changed.path == "Assets/Scripts/Battle/Skill.cs"
    assert changed.language == "csharp"
    assert changed.status == "modified"
    assert changed.reviewable is True
    assert changed.additions == 2
    assert changed.added[0].line_no >= 1
    assert "var next" in changed.added[0].text
    assert scope.reviewed == 1
    assert scope.excluded == 0
    assert scope.languages == {"csharp": 1}


def test_fixed_patch_has_no_rule_violation() -> None:
    scope = build_scope(FIXED_PATCH)
    rules = run_rules(scope)
    report = build_report(scope, rules, task_id=TASK_ID, trace_id="GDC-TEST")

    assert rules.violations == []
    assert rules.rules_run == list(RULES)
    assert report.verdict is ReviewVerdict.APPROVE
    assert report.stats.severe == 0
    assert report.stats.warning == 0
    assert report.zero_tolerance_hits == 0


def test_naming_rule_warns_on_lowercase_public_member() -> None:
    scope = build_scope(NAMING_PATCH)
    rules = run_rules(scope)

    naming = [issue for issue in rules.violations if issue.rule_id == RULES[0]]
    assert len(naming) == 1
    assert naming[0].severity is ReviewSeverity.WARNING
    assert "bonus" in naming[0].message
    assert naming[0].file == "Assets/Scripts/Battle/Skill.cs"


def test_magic_number_warning_but_zero_and_one_are_allowed() -> None:
    scope = build_scope(MAGIC_PATCH)
    rules = run_rules(scope)

    magic = [issue for issue in rules.violations if issue.rule_id == RULES[1]]
    assert len(magic) == 1
    assert magic[0].severity is ReviewSeverity.WARNING
    assert "3" in magic[0].message
    # 0 是允许值，不应再产生第二条
    assert len(rules.violations) == 1


def test_empty_implementation_is_severe_and_reject() -> None:
    scope = build_scope(EMPTY_PATCH)
    rules = run_rules(scope)
    report = build_report(scope, rules, task_id=TASK_ID, trace_id="GDC-TEST")

    empty = [issue for issue in rules.violations if issue.rule_id == RULES[2]]
    assert len(empty) == 1
    assert empty[0].severity is ReviewSeverity.SEVERE
    assert rules.zero_tolerance_hits == 1
    assert report.verdict is ReviewVerdict.REJECT
    assert report.stats.severe == 1
    assert report.issues[0].id == "i_01"


def test_warning_threshold_controls_conditional_verdict() -> None:
    stats = make_stats(
        [
            make_issue(ReviewSeverity.WARNING)
            for _ in range(6)
        ]
    )
    assert determine_verdict(stats, warning_threshold=5) is ReviewVerdict.CONDITIONAL
    assert determine_verdict(stats, warning_threshold=6) is ReviewVerdict.APPROVE


def make_issue(severity: ReviewSeverity):
    from core.review import ReviewIssue

    return ReviewIssue(
        severity=severity,
        file="Assets/Scripts/Battle/Skill.cs",
        line=10,
        rule_id="rule.test",
        message="test",
    )


def test_review_hash_is_stable_and_changes_with_patch() -> None:
    assert compute_review_hash(FIXED_PATCH) == compute_review_hash(FIXED_PATCH)
    assert compute_review_hash(FIXED_PATCH) != compute_review_hash(MAGIC_PATCH)


def test_generated_code_is_excluded_from_review() -> None:
    patch = make_unified_diff(
        "Assets/Scripts/Generated/Skill.g.cs",
        DEMO_SKILL_BUGGY,
        DEMO_SKILL_FIXED,
    )
    scope = build_scope(patch)

    assert scope.reviewed == 0
    assert scope.excluded == 1
    assert scope.files[0].exclusion == "generated_code"
    assert run_rules(scope).violations == []


def test_added_asset_without_meta_is_parsed() -> None:
    scope = build_scope(added_asset_patch())

    assert len(scope.files) == 1
    assert scope.files[0].status == "added"
    assert scope.files[0].reviewable is False
    assert scope.files[0].exclusion == "unsupported_language"


def test_bad_patch_raises_review_error() -> None:
    with pytest.raises(ReviewError):
        build_scope("not a diff")
