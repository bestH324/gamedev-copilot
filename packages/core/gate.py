"""G2 增量质量门禁（第 9.2 章）。

Demo 的五项检查：
1. `incremental_static`：只对当前 patch 的新增行重跑 R2 三条规则；
2. `review_gate`：评审结论必须对应当前代码 hash，reject / severe 阻断；
3. `meta_check`：新增 Unity 资产必须有 `.meta`（M1）；
4. `asset_valid`：Demo 未接资源解析器，无资源变更时 pass，有则 warn；
5. `dependency`：检查改动是否完整（Demo 只做占位，不阻断）。

门禁是 G2 的输入，不是 R6 的替代：评审报告可以 approve，但代码改了没重评，
hash 不匹配同样阻断（第 9.2.3 章）。
"""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from core.patch import PatchError
from core.review import (
    ReviewError,
    ReviewReport,
    ReviewScope,
    RuleResult,
    build_scope,
    compute_review_hash,
)
from core.review_rules import run_rules
from shared.enums import GateVerdict, ReviewExecution, ReviewSeverity, ReviewVerdict

_ASSET_SUFFIXES = (
    ".cs",
    ".png",
    ".jpg",
    ".jpeg",
    ".tga",
    ".psd",
    ".prefab",
    ".unity",
    ".mat",
    ".asset",
    ".anim",
    ".controller",
    ".shader",
)
_RESOURCE_SUFFIXES = (".prefab", ".unity", ".mat", ".asset")
_MAX_BLOCKING = 3


class GateIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check: str
    message: str
    file: str | None = None
    line: int | None = None
    rule_id: str | None = None


class GateCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: GateVerdict
    details: dict[str, Any] = Field(default_factory=dict)
    issues: int = 0


class GateResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gate_id: str
    task_id: UUID
    report_id: str
    verdict: GateVerdict
    checks: dict[str, GateCheck]
    blocking_issues: list[GateIssue] = Field(default_factory=list)
    review_hash: str
    current_hash: str
    created_at: datetime


def _dedupe(issues: list[GateIssue]) -> list[GateIssue]:
    seen: set[tuple[str, str, int | None, str | None]] = set()
    unique: list[GateIssue] = []
    for issue in issues:
        key = (issue.check, issue.file or "", issue.line, issue.rule_id)
        if key in seen:
            continue
        seen.add(key)
        unique.append(issue)
    return unique


def _static_check(scope: ReviewScope, rules: RuleResult) -> tuple[GateCheck, list[GateIssue]]:
    severe = sum(1 for item in rules.violations if item.severity is ReviewSeverity.SEVERE)
    warning = sum(1 for item in rules.violations if item.severity is ReviewSeverity.WARNING)
    status = GateVerdict.BLOCK if severe else GateVerdict.WARN if warning else GateVerdict.PASS
    issues = [
        GateIssue(
            check="incremental_static",
            message=item.message,
            file=item.file,
            line=item.line,
            rule_id=item.rule_id,
        )
        for item in rules.violations
        if item.severity is ReviewSeverity.SEVERE
    ]
    return (
        GateCheck(
            status=status,
            details={
                "files": scope.reviewed,
                "added_lines": sum(len(item.added) for item in scope.files),
                "issues": len(rules.violations),
                "severe": severe,
                "warning": warning,
                "review_hash": scope.review_hash,
            },
            issues=len(rules.violations),
        ),
        issues,
    )


def _review_check(report: ReviewReport, current_hash: str) -> tuple[GateCheck, list[GateIssue]]:
    details: dict[str, Any] = {
        "review_hash": report.review_hash,
        "current_hash": current_hash,
        "verdict": report.verdict.value,
        "severe": report.stats.severe,
        "execution": report.execution.status.value,
    }
    issues: list[GateIssue] = []

    if report.execution.status is ReviewExecution.FAILED:
        return (
            GateCheck(status=GateVerdict.BLOCK, details=details, issues=1),
            [GateIssue(check="review_gate", message="评审流程失败，不能据此放行")],
        )

    if report.review_hash != current_hash:
        details["reason"] = "review_hash_mismatch"
        return (
            GateCheck(status=GateVerdict.BLOCK, details=details, issues=1),
            [
                GateIssue(
                    check="review_gate",
                    message="评审后代码已变化（hash 不匹配），必须重新评审",
                )
            ],
        )

    if report.verdict is ReviewVerdict.REJECT or report.stats.severe > 0:
        details["reason"] = "severe_issues"
        issues = [
            GateIssue(
                check="review_gate",
                message=item.message,
                file=item.file,
                line=item.line,
                rule_id=item.rule_id,
            )
            for item in report.issues
            if item.severity is ReviewSeverity.SEVERE
        ]
        return (
            GateCheck(status=GateVerdict.BLOCK, details=details, issues=len(issues)),
            issues,
        )

    if (
        report.verdict is ReviewVerdict.CONDITIONAL
        or report.execution.status is ReviewExecution.PARTIAL
    ):
        details["reason"] = "needs_human_confirmation"
        return (
            GateCheck(status=GateVerdict.WARN, details=details, issues=1),
            [GateIssue(check="review_gate", message="评审为 conditional，需要人工确认")],
        )

    return GateCheck(status=GateVerdict.PASS, details=details), []


def _meta_check(scope: ReviewScope) -> tuple[GateCheck, list[GateIssue]]:
    changed = {item.path for item in scope.files}
    added_assets = [
        item
        for item in scope.files
        if item.status == "added" and item.path.lower().endswith(_ASSET_SUFFIXES)
    ]
    missing = [item.path for item in added_assets if f"{item.path}.meta" not in changed]
    orphan = [
        item.path
        for item in scope.files
        if item.status == "added"
        and item.path.endswith(".meta")
        and item.path[: -len(".meta")] not in changed
    ]
    status = (
        GateVerdict.BLOCK
        if missing
        else GateVerdict.WARN
        if orphan
        else GateVerdict.PASS
    )
    blocking = [
        GateIssue(
            check="meta_check",
            message="新增资产缺少 .meta（M1），会丢资源引用",
            file=path,
        )
        for path in missing
    ]
    return (
        GateCheck(
            status=status,
            details={
                "missing": len(missing),
                "orphan": len(orphan),
                "duplicate_guid": 0,
                "files": len(added_assets),
            },
            issues=len(missing) + len(orphan),
        ),
        blocking,
    )


def _asset_check(scope: ReviewScope) -> GateCheck:
    resources = [
        item.path
        for item in scope.files
        if item.path.lower().endswith(_RESOURCE_SUFFIXES)
    ]
    if not resources:
        return GateCheck(
            status=GateVerdict.PASS,
            details={"files": 0, "invalid": 0, "note": "patch 内无资源文件"},
        )
    # Demo 没有接 YAML/GUID 解析器：不谎报通过，降级为 warn 让人工看一眼
    return GateCheck(
        status=GateVerdict.WARN,
        details={"files": len(resources), "invalid": 0, "note": "Demo 未接资源解析器"},
        issues=1,
    )


def _dependency_check(scope: ReviewScope) -> GateCheck:
    return GateCheck(
        status=GateVerdict.PASS,
        details={"incomplete": [], "files": len(scope.files)},
    )


def evaluate_gate(
    report: ReviewReport,
    patch_text: str,
    *,
    scope: ReviewScope | None = None,
    rules: RuleResult | None = None,
) -> GateResult:
    """对当前 patch 重算增量检查，再与评审报告做 hash / verdict 匹配。"""
    if scope is not None and rules is not None:
        current_scope = scope
        static, static_issues = _static_check(current_scope, rules)
    else:
        # 调用方只给报告时，增量检查必须以"当前 patch"为准，不能沿用评审时的 scope
        try:
            current_scope = build_scope(patch_text)
        except ReviewError as exc:
            current_scope = ReviewScope(files=[], review_hash="")
            static = GateCheck(
                status=GateVerdict.BLOCK,
                details={"error": str(exc)},
                issues=1,
            )
            static_issues = [
                GateIssue(check="incremental_static", message=f"补丁无法解析：{exc}")
            ]
        else:
            rules = run_rules(current_scope)
            static, static_issues = _static_check(current_scope, rules)

    try:
        current_hash = compute_review_hash(patch_text)
    except PatchError:
        current_hash = ""
    review, review_issues = _review_check(report, current_hash)
    meta, meta_issues = _meta_check(current_scope)
    asset = _asset_check(current_scope)
    dependency = _dependency_check(current_scope)

    checks = {
        "incremental_static": static,
        "review_gate": review,
        "meta_check": meta,
        "asset_valid": asset,
        "dependency": dependency,
    }
    if any(check.status is GateVerdict.BLOCK for check in checks.values()):
        verdict = GateVerdict.BLOCK
    elif any(check.status is GateVerdict.WARN for check in checks.values()):
        verdict = GateVerdict.WARN
    else:
        verdict = GateVerdict.PASS

    blocking = _dedupe([*static_issues, *review_issues, *meta_issues])[:_MAX_BLOCKING]
    return GateResult(
        gate_id=f"gate_{uuid4().hex[:12]}",
        task_id=report.task_id,
        report_id=report.report_id,
        verdict=verdict,
        checks=checks,
        blocking_issues=blocking,
        review_hash=report.review_hash,
        current_hash=current_hash,
        created_at=datetime.now(UTC),
    )
