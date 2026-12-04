"""Golden Set 回归（第 11.9 章精简版，第 16.2 章第十步）。

Demo 的 Golden Set 是 5 个**确定性**评审用例：每个用例是一份静态 patch +
期望的 verdict / 问题数 / 门禁结论。回归只跑 R1/R2/R6/G2 的纯函数，不连库、
不调模型，因此可以在任何机器上复现。

放在 `examples/golden/` 而不是 `data/`：`data/` 是运行产物目录（gitignore），
Golden Set 必须进版本库，否则"防复现"无从谈起。
"""

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from chain.review import review_patch_offline
from core.errors import GoldenSetError
from shared.enums import GateVerdict, ReviewVerdict

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_GOLDEN_SET = REPO_ROOT / "examples" / "golden" / "golden_set.json"
MIN_CASES = 5


class GoldenExpectation(BaseModel):
    """一个用例的期望；`rule_ids` 用集合比较，顺序无关。"""

    model_config = ConfigDict(extra="forbid")

    verdict: ReviewVerdict
    severe: int = Field(default=0, ge=0)
    warning: int = Field(default=0, ge=0)
    gate: GateVerdict
    rule_ids: list[str] = Field(default_factory=list)


class GoldenCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    title: str
    patch: str
    note: str = ""
    expect: GoldenExpectation


class GoldenSet(BaseModel):
    """Golden Set 清单；`version` 形如 `gs_2026_12`（第 11.9 章）。"""

    model_config = ConfigDict(extra="forbid")

    version: str
    description: str = ""
    cases: list[GoldenCase]

    @property
    def case_count(self) -> int:
        return len(self.cases)


class GoldenActual(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: ReviewVerdict
    severe: int
    warning: int
    gate: GateVerdict
    rule_ids: list[str] = Field(default_factory=list)


class GoldenCaseResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    title: str
    passed: bool
    failures: list[str] = Field(default_factory=list)
    expected: GoldenExpectation
    actual: GoldenActual | None = None
    duration_ms: int = 0
    error: str | None = None


class GoldenRun(BaseModel):
    """一次回归的完整结果；`all_passed` 是发布放行的最小判据。"""

    model_config = ConfigDict(extra="forbid")

    version: str
    set_path: str
    started_at: datetime
    duration_ms: int
    total: int
    passed: int
    failed: int
    all_passed: bool
    results: list[GoldenCaseResult] = Field(default_factory=list)


def load_golden_set(path: Path | str | None = None) -> GoldenSet:
    target = Path(path) if path is not None else DEFAULT_GOLDEN_SET
    if not target.exists():
        raise GoldenSetError(f"Golden Set 不存在：{target}")
    try:
        document = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise GoldenSetError(f"Golden Set 不是合法 JSON：{target}（{exc}）") from exc
    try:
        golden_set = GoldenSet.model_validate(document)
    except ValidationError as exc:
        raise GoldenSetError(f"Golden Set 不符合契约：{target}（{exc}）") from exc
    if len(golden_set.cases) < MIN_CASES:
        raise GoldenSetError(
            f"Golden Set 至少 {MIN_CASES} 个用例，当前 {len(golden_set.cases)} 个"
        )
    ids = [case.case_id for case in golden_set.cases]
    if len(set(ids)) != len(ids):
        raise GoldenSetError("Golden Set 的 case_id 有重复")
    return golden_set


def _compare(expect: GoldenExpectation, actual: GoldenActual) -> list[str]:
    failures: list[str] = []
    if expect.verdict is not actual.verdict:
        failures.append(f"verdict 期望 {expect.verdict.value}，实际 {actual.verdict.value}")
    if expect.severe != actual.severe:
        failures.append(f"severe 期望 {expect.severe}，实际 {actual.severe}")
    if expect.warning != actual.warning:
        failures.append(f"warning 期望 {expect.warning}，实际 {actual.warning}")
    if expect.gate is not actual.gate:
        failures.append(f"门禁期望 {expect.gate.value}，实际 {actual.gate.value}")
    expected_rules = set(expect.rule_ids)
    actual_rules = set(actual.rule_ids)
    if expected_rules != actual_rules:
        failures.append(
            f"规则集合期望 {sorted(expected_rules)}，实际 {sorted(actual_rules)}"
        )
    return failures


def _run_case(case: GoldenCase, base_dir: Path) -> GoldenCaseResult:
    started = perf_counter()
    patch_path = (base_dir / case.patch).resolve()
    try:
        patch_text = patch_path.read_text(encoding="utf-8")
    except OSError as exc:
        return GoldenCaseResult(
            case_id=case.case_id,
            title=case.title,
            passed=False,
            failures=[f"读取 patch 失败：{patch_path}"],
            expected=case.expect,
            duration_ms=int((perf_counter() - started) * 1000),
            error=str(exc),
        )

    try:
        _, _, report, gate = review_patch_offline(
            patch_text,
            task_id=UUID(int=0),
            trace_id="GDC-GOLDEN",
        )
    except Exception as exc:  # noqa: BLE001 - 单个用例失败不能中断整轮回归
        return GoldenCaseResult(
            case_id=case.case_id,
            title=case.title,
            passed=False,
            failures=[f"运行用例失败：{exc}"],
            expected=case.expect,
            duration_ms=int((perf_counter() - started) * 1000),
            error=str(exc),
        )

    actual = GoldenActual(
        verdict=report.verdict,
        severe=report.stats.severe,
        warning=report.stats.warning,
        gate=gate.verdict,
        rule_ids=sorted({issue.rule_id for issue in report.issues}),
    )
    failures = _compare(case.expect, actual)
    return GoldenCaseResult(
        case_id=case.case_id,
        title=case.title,
        passed=not failures,
        failures=failures,
        expected=case.expect,
        actual=actual,
        duration_ms=int((perf_counter() - started) * 1000),
    )


def run_golden_set(
    golden_set: GoldenSet | None = None,
    *,
    set_path: Path | str | None = None,
) -> GoldenRun:
    """顺序跑全部用例；用例互相隔离，单个失败不影响其他用例。"""
    target = Path(set_path) if set_path is not None else DEFAULT_GOLDEN_SET
    resolved = golden_set or load_golden_set(target)
    started_at = datetime.now(UTC)
    started = perf_counter()
    results = [_run_case(case, target.parent) for case in resolved.cases]
    passed = sum(1 for result in results if result.passed)
    return GoldenRun(
        version=resolved.version,
        set_path=str(target),
        started_at=started_at,
        duration_ms=int((perf_counter() - started) * 1000),
        total=len(results),
        passed=passed,
        failed=len(results) - passed,
        all_passed=passed == len(results),
        results=results,
    )


def case_titles(golden_set: GoldenSet) -> Sequence[str]:
    return [f"{case.case_id} {case.title}" for case in golden_set.cases]


__all__ = [
    "DEFAULT_GOLDEN_SET",
    "MIN_CASES",
    "REPO_ROOT",
    "GoldenActual",
    "GoldenCase",
    "GoldenCaseResult",
    "GoldenExpectation",
    "GoldenRun",
    "GoldenSet",
    "GoldenSetError",
    "case_titles",
    "load_golden_set",
    "run_golden_set",
]
