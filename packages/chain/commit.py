"""C-Commit 链路（第 9 章）：G1 分支 → G3 消息 → G4 提交 → G6 PR。

前置：N6 已交付 `patch.diff`，R6/G2 已给出与**当前补丁 hash 一致**的评审与门禁
（门禁 block 直接拒绝，不建分支、不写提交）。节点顺序严格按第 16.2 章第八步：

- G1：准备本地裸仓库、校验分支命名、锁定 base_sha；
- G3：type/scope/subject + Refs + Trace-ID footer，消息不合规不往下走；
- G4：H1–H9 钩子 + 临时索引提交，工作区不动；
- G6：九段式 `PR.md` + `pr.json`。

链路完成后追加 `ChainResultPromoted`（PR 已建）→ 任务状态 `DELIVERED`。
幂等：同一补丁 hash 已提交且 PR 在时直接返回，不重复写事件（第 9.6.4 章）。
"""

import json
import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ValidationError

from chain.executor import NodeExecutor, NodeRunRecord
from chain.patches import read_task_patch
from chain.review import load_review_result
from chain.state import ChainState, CodegenNode, NodeInputError, NodeOutputError
from core.artifacts import ArtifactStore
from core.branch import BranchPlan, build_branch_plan, infer_commit_type
from core.codegen import GenerationResult, NodeProduct
from core.commit import (
    CommitOptions,
    CommitResult,
    CommitWorkspace,
    commit_patch,
)
from core.commit_message import CommitDraft, build_commit_draft
from core.delivery import DeliveryReport, build_delivery_report
from core.errors import CommitBlockedError, CommitInputError, NodeActionError, ReviewInputError
from core.events import ChainResultPromotedPayload
from core.git_repo import (
    GitError,
    check_ref_format,
    ensure_bare_repo,
    ensure_branch,
)
from core.nodeview import skipped_nodes, summarize_efficiency
from core.patch import PatchError
from core.pr import PullRequest, build_pull_request
from core.review import ReviewError, build_scope, compute_review_hash
from core.statestore import StateStore
from shared.enums import EventType, GateVerdict, TaskState

logger = logging.getLogger(__name__)

COMMIT_CHAIN = "chain.commit"
NODE_IDS = ("G1", "G3", "G4", "G6", "G7")
BRANCH_ARTIFACT = "branch.json"
MESSAGE_ARTIFACT = "commit_message.json"
COMMIT_ARTIFACT = "commit.json"
PR_ARTIFACT = "pr.json"
PR_MARKDOWN = "PR.md"
DELIVERY_REPORT_ARTIFACT = "delivery_report.json"

__all__ = [
    "BRANCH_ARTIFACT",
    "COMMIT_ARTIFACT",
    "COMMIT_CHAIN",
    "CommitRun",
    "DELIVERY_REPORT_ARTIFACT",
    "MESSAGE_ARTIFACT",
    "PR_ARTIFACT",
    "PR_MARKDOWN",
    "load_branch_plan",
    "load_commit_result",
    "load_delivery_report",
    "load_pull_request",
    "run_commit_chain",
]


@dataclass(frozen=True)
class CommitRun:
    task_id: UUID
    trace_id: str
    rev: int
    state: TaskState
    branch: str | None = None
    commit: CommitResult | None = None
    pr: PullRequest | None = None
    delivery: DeliveryReport | None = None
    nodes: tuple[NodeRunRecord, ...] = ()
    skipped: bool = False


class G1Branch:
    node_id = "G1"
    title = "分支创建与命名校验"

    def __init__(
        self,
        artifacts: ArtifactStore,
        workspace: CommitWorkspace,
        options: CommitOptions,
    ) -> None:
        self._artifacts = artifacts
        self._workspace = workspace
        self._options = options

    async def run(self, state: ChainState) -> NodeProduct:
        if state.patch is None:
            raise NodeInputError("G1 缺少待提交补丁")
        try:
            base_sha = ensure_bare_repo(
                self._workspace.source_repo,
                self._workspace.bare_repo,
                self._workspace.base_branch,
            )
        except GitError as exc:
            raise CommitInputError(str(exc)) from exc

        version = self._options.version or self._workspace.default_version
        task_type = self._options.commit_type or infer_commit_type(
            state.title, state.requirement
        )
        symbol = (
            state.generation.symbol_contract.symbol if state.generation is not None else None
        )
        plan = build_branch_plan(
            task_type=task_type,
            version=version,
            task_no=state.task_no,
            title=state.title,
            symbol=symbol,
            trace_id=state.trace_id,
            patch_hash=compute_review_hash(state.patch),
            base_branch=self._workspace.base_branch,
            base_sha=base_sha,
        )
        if not plan.valid:
            raise CommitInputError("分支命名不合规：" + "；".join(plan.errors))
        if not check_ref_format(self._workspace.bare_repo, plan.branch):
            raise CommitInputError(f"git 不接受的引用名：{plan.branch}")

        try:
            created = ensure_branch(self._workspace.bare_repo, plan.branch, base_sha)
        except GitError as exc:
            raise CommitInputError(str(exc)) from exc
        plan = plan.model_copy(update={"created": created})
        state.branch_plan = plan

        reference = await self._artifacts.put_text(
            state.task_id,
            BRANCH_ARTIFACT,
            plan.model_dump_json(indent=2),
            kind="application/json",
            produced_by=self.node_id,
        )
        summary = (
            f"分支 {plan.branch}（基线 {base_sha[:7]}，"
            f"{'新建' if created else '已存在'}）"
        )
        return NodeProduct(
            node=self.node_id,
            summary=summary,
            artifacts=[reference],
            evidence=[f"branch://{plan.branch}", f"base://{base_sha}"],
            facts={
                "branch": plan.branch,
                "base_branch": plan.base_branch,
                "base_sha": base_sha,
                "task_type": plan.task_type.value,
                "version": plan.version,
                "slug": plan.slug,
                "valid": plan.valid,
                "errors": plan.errors,
                "created": created,
            },
            metrics={"branch_created": int(created)},
            reuse_hint="同一分支名复用；基线与补丁 hash 变了必须重跑",
        )


class G3Message:
    node_id = "G3"
    title = "规范化提交内容"

    def __init__(self, artifacts: ArtifactStore) -> None:
        self._artifacts = artifacts

    async def run(self, state: ChainState) -> NodeProduct:
        if state.branch_plan is None or state.review is None or state.gate is None:
            raise NodeInputError("G3 缺少 G1 分支、R6 报告或 G2 门禁")
        if state.patch is None:
            raise NodeInputError("G3 缺少待提交补丁")
        try:
            scope = build_scope(state.patch)
        except ReviewError as exc:
            raise NodeOutputError(f"补丁无法解析：{exc}") from exc

        external_ref = state.extras.get("external_ref")
        draft = build_commit_draft(
            task_id=state.task_id,
            task_no=state.task_no,
            trace_id=state.trace_id,
            title=state.title,
            requirement=state.requirement,
            commit_type=state.branch_plan.task_type,
            scope=scope,
            review=state.review,
            gate=state.gate,
            patch_hash=state.branch_plan.patch_hash,
            generation=state.generation,
            external_ref=external_ref if isinstance(external_ref, str) else None,
        )
        if not draft.valid:
            raise CommitInputError("提交消息不合规：" + "；".join(draft.errors))
        state.commit_draft = draft

        reference = await self._artifacts.put_text(
            state.task_id,
            MESSAGE_ARTIFACT,
            draft.model_dump_json(indent=2),
            kind="application/json",
            produced_by=self.node_id,
        )
        return NodeProduct(
            node=self.node_id,
            summary=(
                f"{draft.type.value}({draft.scope}): {draft.subject}"
                f"（{len(draft.subject)} 字符，scope 候选 {len(draft.scope_candidates)} 路）"
            ),
            artifacts=[reference],
            evidence=[f"trace-id://{draft.trace_id}"]
            + [item.evidence for item in draft.scope_candidates[:2]],
            facts={
                "type": draft.type.value,
                "scope": draft.scope,
                "subject": draft.subject,
                "message": draft.message,
                "message_valid": draft.valid,
                "errors": draft.errors,
                "breaking": draft.breaking,
                "scope_candidates": [
                    item.model_dump(mode="json") for item in draft.scope_candidates
                ],
                "trace_id": draft.trace_id,
            },
            metrics={"subject_len": len(draft.subject)},
            reuse_hint="同一补丁与评审结论下消息稳定；编辑 subject/body 后仍需保留 Trace-ID",
        )


class G4Commit:
    node_id = "G4"
    title = "本地提交与前置钩子"

    def __init__(self, artifacts: ArtifactStore, workspace: CommitWorkspace) -> None:
        self._artifacts = artifacts
        self._workspace = workspace

    async def run(self, state: ChainState) -> NodeProduct:
        if state.branch_plan is None or state.commit_draft is None:
            raise NodeInputError("G4 缺少 G1 分支或 G3 提交消息")
        if state.patch is None or state.gate is None:
            raise NodeInputError("G4 缺少补丁或门禁结论")
        if state.gate.verdict is GateVerdict.BLOCK:
            raise CommitInputError("门禁结论为 block，禁止创建提交")

        try:
            scope = build_scope(state.patch)
        except ReviewError as exc:
            raise NodeOutputError(f"补丁无法解析：{exc}") from exc
        if scope.review_hash != state.branch_plan.patch_hash:
            raise CommitInputError("补丁与分支记录不一致，请重新执行 gdc review run")

        try:
            result = commit_patch(
                workspace=self._workspace,
                plan=state.branch_plan,
                draft=state.commit_draft,
                patch_text=state.patch,
                scope=scope,
            )
        except GitError as exc:
            raise CommitInputError(str(exc)) from exc
        state.commit = result

        reference = await self._artifacts.put_text(
            state.task_id,
            COMMIT_ARTIFACT,
            result.model_dump_json(indent=2),
            kind="application/json",
            produced_by=self.node_id,
        )
        passed = sum(1 for item in result.hooks if item.status.value == "pass")
        skipped = sum(1 for item in result.hooks if item.status.value == "skipped")
        summary = (
            f"提交 {result.commit_sha[:7]} 到 {result.branch}，"
            f"{len(result.files)} 个文件（+{result.additions}/-{result.deletions}），"
            f"钩子 pass {passed} / skipped {skipped}"
        )
        return NodeProduct(
            node=self.node_id,
            summary=summary,
            artifacts=[reference],
            evidence=[
                f"commit://{result.commit_sha}",
                f"tree://{result.tree_sha}",
                f"trace-id://{result.trace_id}",
            ],
            facts={
                "commit_sha": result.commit_sha,
                "tree_sha": result.tree_sha,
                "branch": result.branch,
                "base_sha": result.base_sha,
                "trace_id": result.trace_id,
                "patch_hash": result.patch_hash,
                "files": [item.model_dump(mode="json") for item in result.files],
                "additions": result.additions,
                "deletions": result.deletions,
                "hooks": [item.model_dump(mode="json") for item in result.hooks],
            },
            metrics={
                "commit_files": len(result.files),
                "hooks_passed": passed,
                "hooks_skipped": skipped,
            },
            reuse_hint="同一分支重复提交会前进 update-ref；旧提交仍可按 sha 回滚",
        )


class G6PullRequest:
    node_id = "G6"
    title = "PR 描述生成"

    def __init__(self, artifacts: ArtifactStore) -> None:
        self._artifacts = artifacts

    async def run(self, state: ChainState) -> NodeProduct:
        if (
            state.commit is None
            or state.branch_plan is None
            or state.commit_draft is None
            or state.review is None
            or state.gate is None
        ):
            raise NodeInputError("G6 缺少 G4 提交、G3 消息或评审/门禁结论")

        pr = build_pull_request(
            task_id=state.task_id,
            task_no=state.task_no,
            trace_id=state.trace_id,
            title=state.title,
            requirement=state.requirement,
            plan=state.branch_plan,
            commit=state.commit,
            draft=state.commit_draft,
            review=state.review,
            gate=state.gate,
            generation=state.generation,
        )
        state.pr = pr

        markdown_ref = await self._artifacts.put_text(
            state.task_id,
            PR_MARKDOWN,
            pr.markdown,
            kind="text/markdown",
            produced_by=self.node_id,
        )
        reference = await self._artifacts.put_text(
            state.task_id,
            PR_ARTIFACT,
            pr.model_dump_json(indent=2),
            kind="application/json",
            produced_by=self.node_id,
        )
        return NodeProduct(
            node=self.node_id,
            summary=(
                f"PR {pr.pr_id}：九段描述，head {pr.head_sha[:7]}，"
                f"回滚 {pr.rollback_command}"
            ),
            artifacts=[markdown_ref, reference],
            evidence=[f"pr://{pr.pr_id}", f"trace-id://{pr.trace_id}"],
            facts={
                "pr_id": pr.pr_id,
                "title": pr.title,
                "branch": pr.branch,
                "base_branch": pr.base_branch,
                "head_sha": pr.head_sha,
                "base_sha": pr.base_sha,
                "trace_id": pr.trace_id,
                "sections": [section.title for section in pr.sections],
                "rollback_command": pr.rollback_command,
                "idempotency_key": pr.idempotency_key,
                "pr_ref": markdown_ref.ref,
            },
            metrics={"sections": len(pr.sections)},
            reuse_hint="PR 幂等键 task_id + head_sha；同一提交重复生成会覆盖同一份 PR.md",
        )


class G7Delivery:
    node_id = "G7"
    title = "结果交付与效能沉淀"

    def __init__(self, artifacts: ArtifactStore) -> None:
        self._artifacts = artifacts

    async def run(self, state: ChainState) -> NodeProduct:
        if (
            state.branch_plan is None
            or state.commit_draft is None
            or state.commit is None
            or state.pr is None
            or state.review is None
            or state.gate is None
        ):
            raise NodeInputError("G7 缺少分支/消息/提交/PR/评审/门禁结论")
        efficiency = state.extras.get("efficiency")
        if not isinstance(efficiency, dict):
            raise NodeInputError("G7 缺少效能快照")
        # 快照在 G7 执行前从事件算，节点数补上 G7 自己（其余口径不变）
        efficiency = dict(efficiency)
        efficiency["nodes_completed"] = int(efficiency.get("nodes_completed", 0) or 0) + 1

        report = build_delivery_report(
            task_id=state.task_id,
            title=state.title,
            requirement=state.requirement,
            plan=state.branch_plan,
            draft=state.commit_draft,
            commit=state.commit,
            pr=state.pr,
            review=state.review,
            gate=state.gate,
            efficiency=efficiency,
        )
        state.delivery_report = report
        reference = await self._artifacts.put_text(
            state.task_id,
            DELIVERY_REPORT_ARTIFACT,
            report.model_dump_json(indent=2),
            kind="application/json",
            produced_by=self.node_id,
        )
        gate_verdict = str((report.quality.get("gate") or {}).get("verdict", "—"))
        summary = (
            f"交付报告 {report.report_id}：{report.changes.get('count', 0)} 个文件"
            f"（+{report.changes.get('additions', 0)}/-{report.changes.get('deletions', 0)}），"
            f"门禁 {gate_verdict}"
        )
        return NodeProduct(
            node=self.node_id,
            summary=summary,
            artifacts=[reference],
            evidence=[f"pr://{report.pr_id}", f"trace-id://{report.trace_id}"],
            facts={
                "report_id": report.report_id,
                "pr_id": report.pr_id,
                "branch": report.branch,
                "commit_sha": report.commit_sha,
                "trace_id": report.trace_id,
                "efficiency": report.efficiency,
            },
            metrics={
                "efficiency_tokens": int(report.efficiency.get("tokens_total", 0) or 0),
                "delivery_files": int(report.changes.get("count", 0) or 0),
            },
            reuse_hint="同一提交的交付报告幂等；补丁或提交变化后重跑 G7",
        )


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


def _has_commit_plan(events: list[Any]) -> bool:
    return any(
        event.type == EventType.PLAN_GENERATED.value
        and event.payload.get("chain_id") == COMMIT_CHAIN
        for event in events
    )


def _fresh(
    value: BranchPlan | CommitDraft | CommitResult | None,
    patch_hash: str,
) -> bool:
    return value is not None and value.patch_hash == patch_hash


async def _load_json[ModelT: BaseModel](
    task_id: UUID,
    artifacts: ArtifactStore,
    name: str,
    model: type[ModelT],
) -> ModelT | None:
    try:
        text = await artifacts.read_text(task_id, name)
    except FileNotFoundError:
        return None
    try:
        return model.model_validate_json(text)
    except ValidationError:
        logger.warning("产物 %s 不符合契约，按缺失处理", name)
        return None


async def load_branch_plan(task_id: UUID, artifacts: ArtifactStore) -> BranchPlan | None:
    return await _load_json(task_id, artifacts, BRANCH_ARTIFACT, BranchPlan)


async def load_commit_result(task_id: UUID, artifacts: ArtifactStore) -> CommitResult | None:
    return await _load_json(task_id, artifacts, COMMIT_ARTIFACT, CommitResult)


async def load_pull_request(task_id: UUID, artifacts: ArtifactStore) -> PullRequest | None:
    return await _load_json(task_id, artifacts, PR_ARTIFACT, PullRequest)


async def load_delivery_report(
    task_id: UUID, artifacts: ArtifactStore
) -> DeliveryReport | None:
    return await _load_json(
        task_id, artifacts, DELIVERY_REPORT_ARTIFACT, DeliveryReport
    )


async def load_generation(
    task_id: UUID, artifacts: ArtifactStore
) -> GenerationResult | None:
    """读 N2 的 generation.json；缺产物时降级为 None（PR 里如实写"未保留"）。"""
    try:
        text = await artifacts.read_text(task_id, "generation.json")
    except FileNotFoundError:
        return None
    try:
        document = json.loads(text)
    except json.JSONDecodeError:
        return None
    payload = document.get("result") if isinstance(document, dict) else None
    if not isinstance(payload, dict):
        return None
    try:
        return GenerationResult.model_validate(payload)
    except ValidationError:
        return None


async def _promote_chain_result(
    task_id: UUID,
    store: StateStore,
    commit: CommitResult,
    pr: PullRequest,
) -> None:
    """PR 已建 → 链路上浮事件；任务状态由回放规则转 DELIVERED（第 9.7.6 章）。

    同一提交的首次上浮用固定幂等键；若之后又重跑了 G4/G6/G7（新事件把状态
    推回 RUNNING），需要补一条带 rev 的上浮事件，任务才会回到 DELIVERED。
    """
    payload = ChainResultPromotedPayload(
        chain_id=COMMIT_CHAIN,
        stage="delivered",
        branch=commit.branch,
        commit_sha=commit.commit_sha,
        trace_id=commit.trace_id,
        pr_id=pr.pr_id,
        pr_ref=f"art://pkg/{task_id}/{PR_MARKDOWN}",
    ).model_dump(mode="json")
    base_key = (
        f"{commit.trace_id}:{EventType.CHAIN_RESULT_PROMOTED.value}:{commit.commit_sha}"
    )
    result = await store.append(
        task_id,
        EventType.CHAIN_RESULT_PROMOTED,
        payload,
        actor="manager",
        chain_id=COMMIT_CHAIN,
        idempotency_key=base_key,
    )
    if result.created:
        return
    view = await store.replay(task_id)
    if view.state is TaskState.DELIVERED:
        return
    await store.append(
        task_id,
        EventType.CHAIN_RESULT_PROMOTED,
        payload,
        actor="manager",
        chain_id=COMMIT_CHAIN,
        idempotency_key=f"{base_key}:r{view.rev}",
    )


async def run_commit_chain(
    task_id: UUID,
    *,
    store: StateStore,
    artifacts: ArtifactStore,
    workspace: CommitWorkspace,
    options: CommitOptions | None = None,
    patch_text: str | None = None,
    force_from: str | None = None,
) -> CommitRun:
    """顺序执行 G1 → G3 → G4 → G6；返回提交、PR 与最终任务状态。

    `force_from` 用于界面重试：从该节点起重跑，上游产物复用已落盘的分支/消息/提交。
    """
    options = options or CommitOptions()
    if force_from is not None and force_from not in NODE_IDS:
        raise NodeActionError(f"节点 {force_from} 不在 C-Commit 链路（G1/G3/G4/G6）里")
    view = await store.replay(task_id)
    events = await store.events(task_id)

    blocked_by_skip = skipped_nodes(events, list(NODE_IDS))
    if force_from is not None:
        blocked_by_skip.discard(force_from)
    if blocked_by_skip:
        raise NodeActionError(
            f"节点 {'、'.join(sorted(blocked_by_skip))} 已被跳过；"
            "提交链路需要它，先重试该节点"
        )

    report, gate = await load_review_result(task_id, artifacts)
    if report is None or gate is None:
        raise CommitInputError("任务还没有评审与门禁结论，请先执行 gdc review run")

    if patch_text is None:
        try:
            patch, _ = await read_task_patch(task_id, events, artifacts)
        except ReviewInputError as exc:
            raise CommitInputError(str(exc)) from exc
    else:
        patch = patch_text
    try:
        patch_hash = compute_review_hash(patch)
    except PatchError as exc:
        raise CommitInputError(f"待提交补丁无法解析：{exc}") from exc

    if (
        report.review_hash != patch_hash
        or gate.review_hash != patch_hash
        or gate.current_hash != patch_hash
    ):
        raise CommitInputError(
            "补丁已变化，评审/门禁结论与当前补丁不匹配，请重新执行 gdc review run"
        )
    if gate.verdict is GateVerdict.BLOCK:
        issues = "；".join(
            f"[{item.check}] {item.message}" for item in gate.blocking_issues
        )
        raise CommitBlockedError(
            f"门禁 {gate.verdict.value} 阻断提交：{issues or '见 gate.json'}",
            blocking=[item.message for item in gate.blocking_issues],
        )

    saved_plan = await load_branch_plan(task_id, artifacts)
    saved_draft = await _load_json(task_id, artifacts, MESSAGE_ARTIFACT, CommitDraft)
    saved_commit = await load_commit_result(task_id, artifacts)
    saved_pr = await load_pull_request(task_id, artifacts)
    saved_report = await load_delivery_report(task_id, artifacts)
    completed = _completed_nodes(events)

    plan_ok = "G1" in completed and _fresh(saved_plan, patch_hash)
    draft_ok = "G3" in completed and _fresh(saved_draft, patch_hash)
    commit_ok = "G4" in completed and _fresh(saved_commit, patch_hash)
    force_index = NODE_IDS.index(force_from) if force_from is not None else None
    if force_index is not None:
        # 重试点及下游全部失效，上游复用
        if force_index <= 0:
            plan_ok = False
        if force_index <= 1:
            draft_ok = False
        if force_index <= 2:
            commit_ok = False
    # 上游失效就把下游一起判为失效：分支/消息/提交是严格串行的，不能拿旧基线
    # 的提交去配新分支，也不能只重画 PR 却换掉 base_sha。
    if not plan_ok:
        draft_ok = commit_ok = False
    if not draft_ok:
        commit_ok = False
    pr_ok = (
        "G6" in completed
        and commit_ok
        and saved_commit is not None
        and saved_pr is not None
        and saved_pr.head_sha == saved_commit.commit_sha
        and (force_index is None or force_index <= 2)
    )
    report_ok = (
        "G7" in completed
        and pr_ok
        and saved_report is not None
        and saved_commit is not None
        and saved_report.commit_sha == saved_commit.commit_sha
        and saved_report.patch_hash == patch_hash
        and (force_index is None or force_index <= 4)
    )

    if plan_ok and draft_ok and commit_ok and pr_ok and report_ok:
        assert saved_plan is not None and saved_commit is not None and saved_pr is not None
        await _promote_chain_result(task_id, store, saved_commit, saved_pr)
        final_view = await store.replay(task_id)
        return CommitRun(
            task_id=task_id,
            trace_id=final_view.trace_id,
            rev=final_view.rev,
            state=final_view.state,
            branch=saved_plan.branch,
            commit=saved_commit,
            pr=saved_pr,
            delivery=saved_report,
            skipped=True,
        )

    state = ChainState(
        task_id=view.task_id,
        task_no=view.task_no,
        trace_id=view.trace_id,
        title=view.title,
        requirement=view.requirement,
        project_id=view.project_id,
        patch=patch,
    )
    state.review = report
    state.gate = gate
    state.generation = await load_generation(task_id, artifacts)
    state.extras["external_ref"] = view.external_ref
    if plan_ok:
        state.branch_plan = saved_plan
    if draft_ok:
        state.commit_draft = saved_draft
    if commit_ok:
        state.commit = saved_commit
    if pr_ok:
        state.pr = saved_pr

    pending: list[CodegenNode] = []
    if not plan_ok:
        pending.append(G1Branch(artifacts, workspace, options))
    if not draft_ok:
        pending.append(G3Message(artifacts))
    if not commit_ok:
        pending.append(G4Commit(artifacts, workspace))
    if not pr_ok:
        pending.append(G6PullRequest(artifacts))

    if not _has_commit_plan(events):
        await store.append(
            task_id,
            EventType.PLAN_GENERATED,
            {"chain_id": COMMIT_CHAIN, "nodes": list(NODE_IDS)},
            actor="manager",
            chain_id=COMMIT_CHAIN,
        )

    records = await NodeExecutor(
        store,
        chain_id=COMMIT_CHAIN,
        attempt_offsets=_attempt_offsets(events, [node.node_id for node in pending]),
    ).run(task_id, pending, state)
    if state.commit is None or state.pr is None:
        raise CommitInputError("提交链路未产出提交或 PR，请检查节点事件")

    # G7 的效能快照需要包含 G4/G6 的耗时，所以单独一轮执行：
    # 先读最新事件算快照，再让 G7 落 delivery_report.json。
    if not report_ok:
        current_events = await store.events(task_id)
        state.extras["efficiency"] = summarize_efficiency(current_events).model_dump()
        records.extend(
            await NodeExecutor(
                store,
                chain_id=COMMIT_CHAIN,
                attempt_offsets=_attempt_offsets(current_events, ["G7"]),
            ).run(task_id, [G7Delivery(artifacts)], state)
        )
    if state.delivery_report is None:
        raise CommitInputError("提交链路未产出交付报告，请检查 G7 事件")
    await _promote_chain_result(task_id, store, state.commit, state.pr)

    final_view = await store.replay(task_id)
    return CommitRun(
        task_id=task_id,
        trace_id=final_view.trace_id,
        rev=final_view.rev,
        state=final_view.state,
        branch=state.branch_plan.branch if state.branch_plan else None,
        commit=state.commit,
        pr=state.pr,
        delivery=state.delivery_report,
        nodes=tuple(records),
        skipped=False,
    )
