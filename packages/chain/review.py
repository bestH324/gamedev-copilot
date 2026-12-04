"""C-Review 链路（第 7 章）+ G2 门禁（第 9.2 章）。

节点顺序：R1 预处理 → R2 规则 → R6 报告 → G2 门禁。
- 评审只读 N6 落下的 `patch.diff`，不改代码、不碰真实仓库；
- R6 的 verdict 由规则计算，报告落 `review.json`；
- G2 对当前 patch 重跑增量检查，并比对评审 hash，结论落 `gate.json`；
- 事件仍由 `NodeExecutor` 统一写：R1/R2/R6 属 `chain.review`，G2 属 `chain.commit`。
"""

import logging
from dataclasses import dataclass
from time import perf_counter
from typing import Any
from uuid import UUID

from chain.executor import NodeExecutor, NodeRunRecord
from chain.patches import read_task_patch
from chain.state import ChainState, CodegenNode, NodeInputError
from core.artifacts import ArtifactStore
from core.codegen import NodeProduct
from core.errors import NodeActionError, ReviewInputError
from core.gate import GateResult, evaluate_gate
from core.nodeview import skipped_nodes
from core.review import (
    ReviewError,
    ReviewReport,
    ReviewScope,
    build_report,
    build_scope,
)
from core.review_rules import RuleResult, run_rules
from core.statestore import StateStore
from shared.enums import EventType, GateVerdict, NodeStatus

logger = logging.getLogger(__name__)

REVIEW_CHAIN = "chain.review"
COMMIT_CHAIN = "chain.commit"
NODE_IDS = ("R1", "R2", "R6", "G2")
REPORT_ARTIFACT = "review.json"
GATE_ARTIFACT = "gate.json"
DEFAULT_WARNING_THRESHOLD = 5


@dataclass(frozen=True)
class ReviewRun:
    task_id: UUID
    trace_id: str
    rev: int
    report: ReviewReport | None = None
    gate: GateResult | None = None
    nodes: tuple[NodeRunRecord, ...] = ()
    skipped: bool = False


def _completed_nodes(events: list[Any]) -> set[str]:
    return {
        event.node_id
        for event in events
        if event.type == EventType.NODE_COMPLETED.value and event.node_id is not None
    }


def _attempt_offsets(events: list[Any], node_ids: list[str]) -> dict[str, int]:
    offsets: dict[str, int] = {}
    for event in events:
        if event.type != EventType.NODE_STARTED.value or event.node_id not in node_ids:
            continue
        offsets[event.node_id] = max(offsets.get(event.node_id, 0), event.attempt or 0)
    return offsets


def _latest_fact_hash(events: list[Any], node_id: str) -> str | None:
    for event in reversed(events):
        if event.type != EventType.NODE_COMPLETED.value or event.node_id != node_id:
            continue
        value = event.payload.get("facts", {}).get("review_hash")
        if isinstance(value, str):
            return value
    return None


def _has_review_plan(events: list[Any]) -> bool:
    return any(
        event.type == EventType.PLAN_GENERATED.value
        and event.payload.get("chain_id") == REVIEW_CHAIN
        for event in events
    )


class R1Preprocess:
    node_id = "R1"
    title = "评审预处理与技术栈识别"

    def __init__(self, artifacts: ArtifactStore) -> None:
        self._artifacts = artifacts

    async def run(self, state: ChainState) -> NodeProduct:
        if state.patch is None:
            raise NodeInputError("R1 缺少待评审补丁")
        started = perf_counter()
        scope = build_scope(state.patch)
        state.review_scope = scope
        reference = await self._artifacts.put_text(
            state.task_id,
            "review_scope.json",
            scope.model_dump_json(indent=2),
            kind="application/json",
            produced_by=self.node_id,
        )

        languages = ", ".join(f"{name}×{count}" for name, count in scope.languages.items())
        summary = (
            f"解析 {len(scope.files)} 个文件（{languages or '无'}），"
            f"可评审 {scope.reviewed} 个，排除 {scope.excluded} 个"
        )
        return NodeProduct(
            node=self.node_id,
            summary=summary,
            artifacts=[reference],
            evidence=[item.path for item in scope.files],
            facts={
                "files": [
                    {
                        "path": item.path,
                        "status": item.status,
                        "language": item.language,
                        "reviewable": item.reviewable,
                        "exclusion": item.exclusion,
                        "additions": item.additions,
                        "deletions": item.deletions,
                        "added_lines": len(item.added),
                    }
                    for item in scope.files
                ],
                "languages": scope.languages,
                "reviewed": scope.reviewed,
                "excluded": scope.excluded,
                "review_hash": scope.review_hash,
            },
            metrics={
                "files": len(scope.files),
                "reviewed_files": scope.reviewed,
                "parse_ms": int((perf_counter() - started) * 1000),
            },
            reuse_hint="同一 patch 的评审范围可复用 review_scope.json",
        )


class R2Rules:
    node_id = "R2"
    title = "规则校验"

    def __init__(self, artifacts: ArtifactStore) -> None:
        self._artifacts = artifacts

    async def run(self, state: ChainState) -> NodeProduct:
        if state.review_scope is None:
            raise NodeInputError("R2 缺少 R1 的评审范围")
        result = run_rules(state.review_scope)
        state.rule_result = result
        reference = await self._artifacts.put_text(
            state.task_id,
            "rule_result.json",
            result.model_dump_json(indent=2),
            kind="application/json",
            produced_by=self.node_id,
        )

        by_severity: dict[str, int] = {}
        for issue in result.violations:
            by_severity[issue.severity.value] = by_severity.get(issue.severity.value, 0) + 1
        summary = (
            f"{len(result.rules_run)} 条规则命中 {len(result.violations)} 个问题"
            f"（severe {by_severity.get('severe', 0)} / warning {by_severity.get('warning', 0)}）"
        )
        return NodeProduct(
            node=self.node_id,
            summary=summary,
            artifacts=[reference],
            evidence=[
                f"{issue.rule_id}:{issue.file}:{issue.line}" for issue in result.violations
            ],
            facts={
                "rules_run": result.rules_run,
                "violations": len(result.violations),
                "by_severity": by_severity,
                "zero_tolerance_hits": result.zero_tolerance_hits,
                "issues": [issue.model_dump(mode="json") for issue in result.violations],
            },
            metrics={
                "violations": len(result.violations),
                "severe": by_severity.get("severe", 0),
                "warning": by_severity.get("warning", 0),
            },
            reuse_hint="规则结果确定，可重复复现",
        )


class R6Report:
    node_id = "R6"
    title = "评审报告"

    def __init__(
        self,
        artifacts: ArtifactStore,
        *,
        warning_threshold: int = DEFAULT_WARNING_THRESHOLD,
    ) -> None:
        self._artifacts = artifacts
        self._warning_threshold = warning_threshold

    async def run(self, state: ChainState) -> NodeProduct:
        if state.review_scope is None or state.rule_result is None:
            raise NodeInputError("R6 缺少 R1/R2 的评审中间产物")
        started = perf_counter()
        patch_ref = state.extras.get("patch_ref")
        report = build_report(
            state.review_scope,
            state.rule_result,
            task_id=state.task_id,
            trace_id=state.trace_id,
            patch_ref=str(patch_ref) if patch_ref else None,
            warning_threshold=self._warning_threshold,
            duration_ms=int((perf_counter() - started) * 1000),
        )
        state.review = report
        reference = await self._artifacts.put_text(
            state.task_id,
            REPORT_ARTIFACT,
            report.model_dump_json(indent=2),
            kind="application/json",
            produced_by=self.node_id,
        )

        summary = (
            f"评审结论 {report.verdict.value}："
            f"severe {report.stats.severe} / warning {report.stats.warning}"
            f" / suggestion {report.stats.suggestion}"
        )
        return NodeProduct(
            node=self.node_id,
            summary=summary,
            artifacts=[reference],
            evidence=[issue.id for issue in report.issues],
            facts={
                "report_id": report.report_id,
                "verdict": report.verdict.value,
                "stats": report.stats.model_dump(mode="json"),
                "zero_tolerance_hits": report.zero_tolerance_hits,
                "coverage": report.coverage.model_dump(mode="json"),
                "review_hash": report.review_hash,
                "issues": [issue.model_dump(mode="json") for issue in report.issues],
            },
            metrics={
                "severe": report.stats.severe,
                "warning": report.stats.warning,
                "suggestion": report.stats.suggestion,
            },
            reuse_hint="verdict 是规则函数；同 patch 同阈值结果稳定",
        )


class G2Gate:
    node_id = "G2"
    title = "增量质量门禁"

    def __init__(self, artifacts: ArtifactStore) -> None:
        self._artifacts = artifacts

    async def run(self, state: ChainState) -> NodeProduct:
        if state.review is None or state.patch is None:
            raise NodeInputError("G2 缺少 R6 报告或当前补丁")
        gate = evaluate_gate(state.review, state.patch)
        state.gate = gate
        reference = await self._artifacts.put_text(
            state.task_id,
            GATE_ARTIFACT,
            gate.model_dump_json(indent=2),
            kind="application/json",
            produced_by=self.node_id,
        )

        counts = {verdict.value: 0 for verdict in GateVerdict}
        for check in gate.checks.values():
            counts[check.status.value] += 1
        status = (
            NodeStatus.BLOCKED
            if gate.verdict is GateVerdict.BLOCK
            else NodeStatus.WARNING
            if gate.verdict is GateVerdict.WARN
            else NodeStatus.SUCCEEDED
        )
        summary = (
            f"门禁 {gate.verdict.value}：五项检查"
            f"（pass {counts['pass']} / warn {counts['warn']} / block {counts['block']}），"
            f"阻断项 {len(gate.blocking_issues)}"
        )
        return NodeProduct(
            node=self.node_id,
            summary=summary,
            status=status,
            artifacts=[reference],
            evidence=[issue.message for issue in gate.blocking_issues],
            facts={
                "gate_id": gate.gate_id,
                "verdict": gate.verdict.value,
                "checks": {
                    name: check.model_dump(mode="json")
                    for name, check in gate.checks.items()
                },
                "blocking_issues": [
                    issue.model_dump(mode="json") for issue in gate.blocking_issues
                ],
                "review_hash": gate.review_hash,
                "current_hash": gate.current_hash,
            },
            metrics={
                "blocking": len(gate.blocking_issues),
                "warn_checks": counts["warn"],
                "block_checks": counts["block"],
            },
            reuse_hint="G2 结果对应 review_hash；代码变了必须重跑评审与门禁",
        )


async def _load_report(
    task_id: UUID,
    artifacts: ArtifactStore,
) -> ReviewReport | None:
    try:
        text = await artifacts.read_text(task_id, REPORT_ARTIFACT)
    except FileNotFoundError:
        return None
    return ReviewReport.model_validate_json(text)


async def _load_gate(
    task_id: UUID,
    artifacts: ArtifactStore,
) -> GateResult | None:
    try:
        text = await artifacts.read_text(task_id, GATE_ARTIFACT)
    except FileNotFoundError:
        return None
    return GateResult.model_validate_json(text)


async def load_review_result(
    task_id: UUID,
    artifacts: ArtifactStore,
) -> tuple[ReviewReport | None, GateResult | None]:
    """读最近一次评审/门禁产物；GET 接口与测试共用。"""
    return await _load_report(task_id, artifacts), await _load_gate(task_id, artifacts)


def _has_gate(events: list[Any], review_hash: str) -> bool:
    return "G2" in _completed_nodes(events) and _latest_fact_hash(events, "G2") == review_hash


def _has_review(events: list[Any], review_hash: str) -> bool:
    return (
        {"R1", "R2", "R6"} <= _completed_nodes(events)
        and _latest_fact_hash(events, "R6") == review_hash
    )


async def run_review_chain(
    task_id: UUID,
    *,
    store: StateStore,
    artifacts: ArtifactStore,
    patch_text: str | None = None,
    warning_threshold: int = DEFAULT_WARNING_THRESHOLD,
    run_gate: bool = True,
    force_from: str | None = None,
) -> ReviewRun:
    """顺序执行 R1/R2/R6（+ G2）。

    `patch_text` 用于重新评审/测试注入；不传时读 N6 的 `patch.diff`。
    幂等：同一 `review_hash` 已经评审且门禁也在时直接返回，不重复写事件；
    补丁变化后 hash 不同，会重新评审（这是门禁 hash 匹配的前提）。
    `force_from` 用于界面重试：从该节点起重跑，R2/R6 的输入由补丁确定性重算。
    """
    if force_from is not None and force_from not in NODE_IDS:
        raise NodeActionError(f"节点 {force_from} 不在 C-Review 链路（R1/R2/R6/G2）里")
    view = await store.replay(task_id)
    events = await store.events(task_id)

    blocked_by_skip = skipped_nodes(events, list(NODE_IDS))
    if force_from is not None:
        blocked_by_skip.discard(force_from)
    if blocked_by_skip:
        raise NodeActionError(
            f"节点 {'、'.join(sorted(blocked_by_skip))} 已被跳过；"
            "先重试该节点再继续评审"
        )

    if patch_text is None:
        patch, patch_ref = await read_task_patch(task_id, events, artifacts)
    else:
        patch, patch_ref = patch_text, None
    try:
        review_hash = build_scope(patch).review_hash
    except ReviewError as exc:
        raise ReviewInputError(f"待评审补丁无法解析：{exc}") from exc

    force_review = force_from in {"R1", "R2", "R6"}
    force_gate = force_from is not None
    review_done = _has_review(events, review_hash) and not force_review
    gate_done = (_has_gate(events, review_hash) if run_gate else True) and not force_gate

    if review_done and gate_done:
        report = await _load_report(task_id, artifacts)
        gate = await _load_gate(task_id, artifacts) if run_gate else None
        if report is not None and (not run_gate or gate is not None):
            return ReviewRun(
                task_id=task_id,
                trace_id=view.trace_id,
                rev=view.rev,
                report=report,
                gate=gate,
                skipped=True,
            )
        # 事件说已完成但产物丢了：不能假装跳过，退回重跑
        review_done = False
        gate_done = False

    state = ChainState(
        task_id=view.task_id,
        task_no=view.task_no,
        trace_id=view.trace_id,
        title=view.title,
        requirement=view.requirement,
        project_id=view.project_id,
        patch=patch,
    )
    state.extras["patch_ref"] = patch_ref

    records: list[NodeRunRecord] = []
    if not review_done:
        if not _has_review_plan(events):
            await store.append(
                task_id,
                EventType.PLAN_GENERATED,
                {"chain_id": REVIEW_CHAIN, "nodes": list(NODE_IDS[:3])},
                actor="manager",
                chain_id=REVIEW_CHAIN,
            )
        all_nodes: dict[str, CodegenNode] = {
            "R1": R1Preprocess(artifacts),
            "R2": R2Rules(artifacts),
            "R6": R6Report(artifacts, warning_threshold=warning_threshold),
        }
        if force_from == "R2":
            state.review_scope = build_scope(patch)
            planned = ["R2", "R6"]
        elif force_from == "R6":
            state.review_scope = build_scope(patch)
            state.rule_result = run_rules(state.review_scope)
            planned = ["R6"]
        else:
            planned = ["R1", "R2", "R6"]
        nodes = [all_nodes[node_id] for node_id in planned]
        records.extend(
            await NodeExecutor(
                store,
                chain_id=REVIEW_CHAIN,
                attempt_offsets=_attempt_offsets(events, planned),
            ).run(task_id, nodes, state)
        )
    else:
        # R1/R2/R6 已完成，只需重新读报告跑门禁
        report = await _load_report(task_id, artifacts)
        if report is None:
            raise ReviewInputError("评审事件存在但 review.json 缺失，请重新运行评审")
        state.review = report
        state.review_scope = build_scope(patch)
        state.rule_result = run_rules(state.review_scope)

    if run_gate and not gate_done:
        records.extend(
            await NodeExecutor(
                store,
                chain_id=COMMIT_CHAIN,
                attempt_offsets=_attempt_offsets(events, ["G2"]),
            ).run(task_id, [G2Gate(artifacts)], state)
        )

    final_view = await store.replay(task_id)
    return ReviewRun(
        task_id=task_id,
        trace_id=view.trace_id,
        rev=final_view.rev,
        report=state.review,
        gate=state.gate,
        nodes=tuple(records),
        skipped=False,
    )


def review_patch_offline(
    patch_text: str,
    *,
    task_id: UUID,
    trace_id: str,
    warning_threshold: int = DEFAULT_WARNING_THRESHOLD,
) -> tuple[ReviewScope, RuleResult, ReviewReport, GateResult]:
    """不写事件/产物的一次性评审，供 `gdc review check --patch` 使用。"""
    scope = build_scope(patch_text)
    rules = run_rules(scope)
    report = build_report(
        scope,
        rules,
        task_id=task_id,
        trace_id=trace_id,
        warning_threshold=warning_threshold,
    )
    gate = evaluate_gate(report, patch_text, scope=scope, rules=rules)
    logger.debug(
        "offline review verdict=%s gate=%s",
        report.verdict,
        gate.verdict,
    )
    return scope, rules, report, gate
