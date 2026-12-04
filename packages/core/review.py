"""评审领域模型与 diff 预处理（第 7 章）。

R1 只做"评审什么"：把 patch 拆成逐文件、逐新增行，识别语言与可判定性；
R2 的规则在 `core.review_rules`，R6 的 verdict 由本模块的纯函数计算。
节点编排在 `packages/chain/review.py`，本模块不写事件、不碰数据库。
"""

import hashlib
import re
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from core.patch import PatchError, PatchStatus, normalize_diff, parse_patch_path
from shared.enums import (
    FixKind,
    ReviewExecution,
    ReviewSeverity,
    ReviewVerdict,
)

# 四键排序的严重度顺序：severe → warning → suggestion（第 7.4.3 章）
_SEVERITY_ORDER = {
    ReviewSeverity.SEVERE: 0,
    ReviewSeverity.WARNING: 1,
    ReviewSeverity.SUGGESTION: 2,
}

_GENERATED_MARKERS = (
    "/generated/",
    "/gen/",
    ".g.cs",
    ".generated.cs",
    ".designer.cs",
)
_THIRD_PARTY_MARKERS = ("/thirdparty/", "/third_party/", "/plugins/")
_LANGUAGES = {
    ".cs": "csharp",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".h": "cpp",
    ".hpp": "cpp",
    ".shader": "shader",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".md": "markdown",
}
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


class ReviewError(Exception):
    """diff 无法解析或没有可评审内容。"""


class DiffLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line_no: int = Field(ge=1)
    text: str


class ChangedFile(BaseModel):
    """R1 的逐文件结论：改了什么、什么语言、评不评。"""

    model_config = ConfigDict(extra="forbid")

    path: str
    status: PatchStatus
    language: str
    additions: int = 0
    deletions: int = 0
    added: list[DiffLine] = Field(default_factory=list)
    reviewable: bool = True
    exclusion: str | None = None


class ReviewScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: list[ChangedFile] = Field(default_factory=list)
    languages: dict[str, int] = Field(default_factory=dict)
    reviewed: int = 0
    excluded: int = 0
    review_hash: str


class ReviewIssue(BaseModel):
    """统一三级问题（第 7.4.2 章）；R2/R3 都产出这个形态。"""

    model_config = ConfigDict(extra="forbid")

    id: str = ""
    severity: ReviewSeverity
    file: str
    line: int = Field(ge=1)
    rule_id: str
    message: str
    fix_kind: FixKind = FixKind.MANUAL
    evidence: str | None = None


class RuleResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    violations: list[ReviewIssue] = Field(default_factory=list)
    zero_tolerance_hits: int = 0
    rules_run: list[str] = Field(default_factory=list)


class ReviewStats(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severe: int = 0
    warning: int = 0
    suggestion: int = 0
    unverifiable: int = 0


class ReviewCoverage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: int = 0
    reviewed: int = 0
    excluded: int = 0


class ReviewExecutionInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ReviewExecution = ReviewExecution.COMPLETED
    duration_ms: int = 0
    tokens: int = 0


class ReviewReport(BaseModel):
    """R6 报告（第 7.6.3 章）：verdict 是规则函数，附 issue 全文。"""

    model_config = ConfigDict(extra="forbid")

    report_id: str
    task_id: UUID
    trace_id: str
    execution: ReviewExecutionInfo = Field(default_factory=ReviewExecutionInfo)
    verdict: ReviewVerdict
    stats: ReviewStats
    issues: list[ReviewIssue] = Field(default_factory=list)
    zero_tolerance_hits: int = 0
    coverage: ReviewCoverage
    review_hash: str
    patch_ref: str | None = None
    mode: str = "standard"
    created_at: datetime


def detect_language(path: str) -> str:
    """按扩展名识别语言；未知扩展名返回 `unknown`，交给 R1 标 excluded。"""
    lowered = path.lower()
    for suffix, language in _LANGUAGES.items():
        if lowered.endswith(suffix):
            return language
    return "unknown"


def compute_review_hash(patch_text: str) -> str:
    """评审 hash：覆盖整个变更集，代码一变 hash 就变（G2 用它防"改后未重评"）。"""
    normalized = normalize_diff(patch_text)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]


def _exclusion(path: str, language: str) -> str | None:
    lowered = "/" + path.replace("\\", "/").lower()
    if any(marker in lowered for marker in _GENERATED_MARKERS):
        return "generated_code"
    if any(marker in lowered for marker in _THIRD_PARTY_MARKERS):
        return "third_party"
    # Demo 的规则集只覆盖 C#；资源/配置走 G2 的资产校验，不做代码评审
    if language != "csharp":
        return "unsupported_language"
    return None


def parse_patch(patch_text: str) -> list[ChangedFile]:
    """解析统一 diff，保留新增行的新文件行号（删除行不参与增量检查）。"""
    normalized = normalize_diff(patch_text)
    lines = normalized.splitlines()
    files: list[ChangedFile] = []
    index = 0

    while index < len(lines):
        line = lines[index]
        if not line.startswith("--- "):
            index += 1
            continue
        if index + 1 >= len(lines) or not lines[index + 1].startswith("+++ "):
            raise ReviewError("--- 文件头后缺少 +++ 文件头")

        old_path = parse_patch_path(line[4:])
        new_path = parse_patch_path(lines[index + 1][4:])
        if old_path is None and new_path is None:
            raise ReviewError("补丁不能同时把文件标记为 /dev/null")
        path = new_path or old_path
        assert path is not None
        status: PatchStatus = (
            "added" if old_path is None else "deleted" if new_path is None else "modified"
        )

        index += 2
        additions = 0
        deletions = 0
        hunks = 0
        new_line: int | None = None
        added: list[DiffLine] = []

        while index < len(lines):
            body = lines[index]
            if body.startswith("--- ") or body.startswith("diff --git "):
                break
            if body.startswith("@@"):
                match = _HUNK_RE.match(body)
                if match is None:
                    raise ReviewError(f"{path} 的 hunk 头不合法：{body}")
                hunks += 1
                new_line = int(match.group(1))
            elif body.startswith("+"):
                # 这里已经跳过了 `+++` 文件头；hunk 内以 `+` 开头的一律是新增行
                additions += 1
                if new_line is None:
                    raise ReviewError(f"{path} 的新增行不在任何 hunk 里")
                added.append(DiffLine(line_no=new_line, text=body[1:]))
                new_line += 1
            elif body.startswith("-"):
                deletions += 1
            elif body.startswith("\\"):
                # "\ No newline at end of file"：不占新文件行号
                pass
            elif new_line is not None:
                # 上下文行（含空行）在新文件里占一行
                new_line += 1
            index += 1

        if hunks == 0:
            raise ReviewError(f"{path} 没有任何 hunk")

        language = detect_language(path)
        exclusion = _exclusion(path, language)
        files.append(
            ChangedFile(
                path=path,
                status=status,
                language=language,
                additions=additions,
                deletions=deletions,
                added=added,
                reviewable=exclusion is None,
                exclusion=exclusion,
            )
        )

    if not files:
        raise ReviewError("补丁里没有文件变更")
    return files


def build_scope(patch_text: str) -> ReviewScope:
    """R1 输出：逐文件范围 + 语言分布 + 可判定性 + 评审 hash。"""
    try:
        files = parse_patch(patch_text)
    except PatchError as exc:
        raise ReviewError(str(exc)) from exc
    languages: dict[str, int] = {}
    for item in files:
        languages[item.language] = languages.get(item.language, 0) + 1
    reviewed = sum(1 for item in files if item.reviewable)
    return ReviewScope(
        files=files,
        languages=languages,
        reviewed=reviewed,
        excluded=len(files) - reviewed,
        review_hash=compute_review_hash(patch_text),
    )


def severity_rank(severity: ReviewSeverity) -> int:
    return _SEVERITY_ORDER[severity]


def sort_issues(issues: list[ReviewIssue]) -> list[ReviewIssue]:
    """四键排序：severity ↓ → 文件路径 → 行号 ↑ → rule_id（第 7.4.3 章）。"""
    return sorted(
        issues,
        key=lambda item: (
            severity_rank(item.severity),
            item.file,
            item.line,
            item.rule_id,
        ),
    )


def in_scope(scope: ReviewScope) -> list[ChangedFile]:
    return [item for item in scope.files if item.reviewable]


def determine_verdict(stats: ReviewStats, *, warning_threshold: int = 5) -> ReviewVerdict:
    """verdict 是规则的函数（第 7.6.2 章），不由模型或调用方决定。"""
    if stats.severe > 0:
        return ReviewVerdict.REJECT
    if stats.warning > warning_threshold:
        return ReviewVerdict.CONDITIONAL
    return ReviewVerdict.APPROVE


def make_stats(issues: list[ReviewIssue]) -> ReviewStats:
    stats = ReviewStats()
    for issue in issues:
        if issue.severity is ReviewSeverity.SEVERE:
            stats.severe += 1
        elif issue.severity is ReviewSeverity.WARNING:
            stats.warning += 1
        else:
            stats.suggestion += 1
    return stats


def build_report(
    scope: ReviewScope,
    rules: RuleResult,
    *,
    task_id: UUID,
    trace_id: str,
    review_hash: str | None = None,
    patch_ref: str | None = None,
    warning_threshold: int = 5,
    duration_ms: int = 0,
    mode: str = "standard",
) -> ReviewReport:
    """R6：排序、编号、统计、算 verdict，产出确定性报告。"""
    ordered = sort_issues(rules.violations)
    issues = [
        issue.model_copy(update={"id": f"i_{position:02d}"})
        for position, issue in enumerate(ordered, start=1)
    ]
    stats = make_stats(issues)
    return ReviewReport(
        report_id=f"rv_{uuid4().hex[:12]}",
        task_id=task_id,
        trace_id=trace_id,
        execution=ReviewExecutionInfo(
            status=ReviewExecution.COMPLETED,
            duration_ms=duration_ms,
        ),
        verdict=determine_verdict(stats, warning_threshold=warning_threshold),
        stats=stats,
        issues=issues,
        zero_tolerance_hits=rules.zero_tolerance_hits,
        coverage=ReviewCoverage(
            files=len(scope.files),
            reviewed=scope.reviewed,
            excluded=scope.excluded,
        ),
        review_hash=review_hash or scope.review_hash,
        patch_ref=patch_ref,
        mode=mode,
        created_at=datetime.now(UTC),
    )
