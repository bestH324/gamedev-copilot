"""G2 门禁测试：五项检查、severe 阻断、hash 不匹配、.meta 缺失。"""

from uuid import UUID

from review_fixtures import EMPTY_PATCH, FIXED_PATCH, MAGIC_PATCH, added_asset_patch

from core.gate import evaluate_gate
from core.review import build_report, build_scope
from core.review_rules import run_rules
from shared.enums import GateVerdict, ReviewVerdict

TASK_ID = UUID("8c1d2a44-5e6f-4a0b-9d21-c3b7e8f0a412")


def _report_and_gate(patch: str):
    scope = build_scope(patch)
    rules = run_rules(scope)
    report = build_report(scope, rules, task_id=TASK_ID, trace_id="GDC-TEST")
    gate = evaluate_gate(report, patch, scope=scope, rules=rules)
    return report, gate


def test_gate_has_five_checks_and_passes_clean_patch() -> None:
    report, gate = _report_and_gate(FIXED_PATCH)

    assert report.verdict is ReviewVerdict.APPROVE
    assert set(gate.checks) == {
        "incremental_static",
        "review_gate",
        "meta_check",
        "asset_valid",
        "dependency",
    }
    assert gate.verdict is GateVerdict.PASS
    assert all(check.status is GateVerdict.PASS for check in gate.checks.values())
    assert gate.blocking_issues == []
    assert gate.review_hash == report.review_hash
    assert gate.current_hash == report.review_hash


def test_magic_number_warns_but_does_not_block() -> None:
    report, gate = _report_and_gate(MAGIC_PATCH)

    assert report.verdict is ReviewVerdict.APPROVE
    assert report.stats.warning == 1
    assert gate.verdict is GateVerdict.WARN
    assert gate.checks["incremental_static"].status is GateVerdict.WARN
    assert gate.checks["review_gate"].status is GateVerdict.PASS
    assert gate.blocking_issues == []


def test_empty_implementation_blocks_gate() -> None:
    report, gate = _report_and_gate(EMPTY_PATCH)

    assert report.verdict is ReviewVerdict.REJECT
    assert report.stats.severe == 1
    assert gate.verdict is GateVerdict.BLOCK
    assert gate.checks["incremental_static"].status is GateVerdict.BLOCK
    assert gate.checks["review_gate"].status is GateVerdict.BLOCK
    assert gate.blocking_issues
    assert gate.blocking_issues[0].rule_id == "rule.review.empty-impl-01"


def test_gate_blocks_when_review_hash_is_stale() -> None:
    scope = build_scope(FIXED_PATCH)
    rules = run_rules(scope)
    report = build_report(scope, rules, task_id=TASK_ID, trace_id="GDC-TEST")

    # 评审后代码又改了：门禁自己重算当前 patch，不沿用评审时的 scope
    gate = evaluate_gate(report, MAGIC_PATCH)

    assert gate.review_hash != gate.current_hash
    assert gate.verdict is GateVerdict.BLOCK
    assert gate.checks["review_gate"].details["reason"] == "review_hash_mismatch"
    assert gate.checks["incremental_static"].status is GateVerdict.WARN
    assert any("hash 不匹配" in issue.message for issue in gate.blocking_issues)


def test_added_asset_without_meta_blocks_gate() -> None:
    scope = build_scope(added_asset_patch())
    rules = run_rules(scope)
    report = build_report(scope, rules, task_id=TASK_ID, trace_id="GDC-TEST")
    gate = evaluate_gate(report, added_asset_patch(), scope=scope, rules=rules)

    assert report.stats.severe == 0
    assert gate.verdict is GateVerdict.BLOCK
    assert gate.checks["meta_check"].status is GateVerdict.BLOCK
    assert gate.checks["meta_check"].details["missing"] == 1
