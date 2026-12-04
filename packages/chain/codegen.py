"""C-Code 链路（第 6 章）：N1 装配 → N2 生成 → N6 交付。

- N1 默认用检索装配（符号 + 关键词，P0–P3 预算），检索不可用时回退
  `build_demo_context`；产出 `context.json`，记录用了/裁了哪些片段；
- N2 调 `ModelClient`（Mock 或真实网关），校验 JSON 契约与补丁可应用，
  落 `generation.json`（含 token、耗时、重试次数与回退标记）；
- N6 落 `patch.diff` 与 `delivery.json`。
节点流程之外不写数据库；事件由执行器统一追加。
"""

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from chain.executor import NodeExecutor, NodeRunRecord
from chain.state import ChainState, CodegenNode, NodeInputError, NodeOutputError
from core.artifacts import ArtifactStore
from core.codegen import (
    CodeDeliveryPackage,
    ContextBundle,
    ContextFragment,
    DeliveryPatchInfo,
    GenerationResult,
    NodeProduct,
    StructuredInstruction,
)
from core.demo_project import DEMO_FILES, DEMO_SKILL_BUGGY, DEMO_SKILL_PATH
from core.errors import NodeActionError
from core.indexer import IndexUnavailable
from core.model_client import ModelClient, ModelRequest, ModelResponse, parse_json_object
from core.nodeview import skipped_nodes
from core.patch import PatchStats, check_patch_applies, normalize_diff, summarize_diff
from core.replay import EventView
from core.retrieval import Retriever
from core.statestore import StateStore
from shared.enums import EventType, TaskState

logger = logging.getLogger(__name__)

CODEGEN_CHAIN = "chain.codegen"
NODE_IDS = ("N1", "N2", "N6")
PATCH_ARTIFACT = "patch.diff"

CODEGEN_SYSTEM_PROMPT = (
    "你是游戏项目的代码生成 Agent。只输出符合给定 JSON Schema 的 JSON，"
    "不要 Markdown 围栏。patch 必须是 git 可应用的统一 diff；"
    "无法确认的假设必须写进 assumptions。"
)


@dataclass(frozen=True)
class ChainRun:
    task_id: UUID
    trace_id: str
    state: TaskState
    nodes: tuple[NodeRunRecord, ...]
    patch_ref: str | None
    skipped: bool = False
    # 链路因人工"跳过"停在哪个节点；没有跳过时为 None
    stopped_at: str | None = None


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 3)


def build_demo_context(state: ChainState) -> ContextBundle:
    """离线兜底上下文：检索不可用/未配置时保证 N2 仍有输入（Mock 常驻）。"""
    fragments = [
        ContextFragment(
            frag_id="C1",
            priority="P0",
            kind="requirement",
            source=f"task://{state.task_id}",
            content=f"{state.title}\n{state.requirement}",
        ),
        ContextFragment(
            frag_id="C2",
            priority="P0",
            kind="code_skeleton",
            source=f"repo://{DEMO_SKILL_PATH}",
            content=DEMO_SKILL_BUGGY,
        ),
        ContextFragment(
            frag_id="C3",
            priority="P0",
            kind="config_column",
            source="config://skill.xlsx#coolDown",
            content=(
                "SkillConfig.coolDown 为 int，默认 0，运行期允许为负值；"
                "修复必须在读取侧钳制，不得修改配置默认值。"
            ),
        ),
        ContextFragment(
            frag_id="C4",
            priority="P1",
            kind="dependency_api",
            source="api://UnityEngine.Mathf",
            content="UnityEngine.Mathf.Max(int a, int b) -> int，可用于把值钳制到下界 0。",
        ),
        ContextFragment(
            frag_id="C5",
            priority="P2",
            kind="project_spec",
            source="spec.csharp.v4#naming",
            content="public 成员使用 PascalCase；局部变量使用 camelCase；不引入弃用 API。",
        ),
        ContextFragment(
            frag_id="C6",
            priority="P2",
            kind="reference_impl",
            source="memory://project/patterns/clamp",
            content="项目内既有钳制写法：var next = current - delta; current = Mathf.Max(0, next);",
        ),
    ]
    for fragment in fragments:
        fragment.tokens_est = _estimate_tokens(fragment.content)

    instruction = StructuredInstruction(
        goal="修复 Skill.CoolDown 负值导致的空引用",
        target={
            "symbol": "Battle.Skill.CoolDown",
            "file": DEMO_SKILL_PATH,
            "language": "csharp",
        },
        constraints=[
            "冷却值必须 ≥ 0（来源：doc://design/combat_v3#cooldown）",
            "禁止修改配置表默认值，在运行时读取侧钳制（来源：config://skill.xlsx#coolDown）",
            "public 成员使用 PascalCase（来源：spec.csharp.v4#naming）",
        ],
        acceptance=[
            "编译通过",
            "冷却降到 0 后不再继续减小",
            "不引入弃用 API",
        ],
        refs=[fragment.frag_id for fragment in fragments],
    )
    return ContextBundle(
        task_id=state.task_id,
        goal=instruction.goal,
        instruction=instruction,
        fragments=fragments,
        used_tokens=sum(fragment.tokens_est for fragment in fragments),
    )


class N1Assemble:
    node_id = "N1"
    title = "上下文装配与指令化"

    def __init__(
        self,
        artifacts: ArtifactStore,
        retriever: Retriever | None = None,
    ) -> None:
        self._artifacts = artifacts
        self._retriever = retriever

    async def run(self, state: ChainState) -> NodeProduct:
        retrieval: dict[str, Any] = {"enabled": self._retriever is not None}
        fallback_reason: str | None = None

        if state.context is None:
            if self._retriever is not None and state.project_id is not None:
                try:
                    bundle = await self._retriever.build_context(
                        task_id=state.task_id,
                        project_id=state.project_id,
                        title=state.title,
                        requirement=state.requirement,
                        node=self.node_id,
                    )
                except IndexUnavailable as exc:
                    fallback_reason = f"index_unavailable: {exc}"
                else:
                    if bundle.instruction.target.get("symbol"):
                        state.context = bundle
                        retrieval.update(bundle.retrieval)
                    else:
                        fallback_reason = "no_symbol"

            if state.context is None:
                # 检索不可用不阻断链路：回退写死上下文并明确记录原因（Mock 常驻）
                state.context = build_demo_context(state)
                retrieval.update(
                    {
                        "enabled": self._retriever is not None,
                        "fallback": True,
                        "fallback_reason": fallback_reason or "disabled",
                        "routes": {},
                        "index_ver": None,
                        "elapsed_ms": 0,
                    }
                )
                logger.warning("N1 retrieval fallback: %s", retrieval["fallback_reason"])

        bundle = state.context
        reference = await self._artifacts.put_text(
            state.task_id,
            "context.json",
            bundle.model_dump_json(indent=2),
            kind="application/json",
            produced_by=self.node_id,
        )

        by_priority: dict[str, int] = {}
        for fragment in bundle.fragments:
            by_priority[fragment.priority] = by_priority.get(fragment.priority, 0) + 1

        summary = (
            f"装配 {len(bundle.fragments)} 段上下文"
            f"（P0 {by_priority.get('P0', 0)} / P1 {by_priority.get('P1', 0)}"
            f" / P2 {by_priority.get('P2', 0)} / P3 {by_priority.get('P3', 0)}）"
            f"，裁剪 {len(bundle.dropped)} 段"
        )
        if bundle.degraded:
            summary += f"，降级 {len(bundle.degraded)} 段"
        if retrieval.get("fallback"):
            summary += f"；检索回退（{retrieval.get('fallback_reason')}）"

        return NodeProduct(
            node=self.node_id,
            summary=summary,
            artifacts=[reference],
            evidence=[fragment.frag_id for fragment in bundle.fragments],
            facts={
                "fragments": len(bundle.fragments),
                "by_priority": by_priority,
                "used_tokens": bundle.used_tokens,
                "budget_tokens": bundle.budget_tokens,
                "truncated": bundle.truncated,
                "index_ver": bundle.index_ver,
                "retrieval": retrieval,
                "target": bundle.instruction.target,
                # 节点详情要回答"用了哪几段、裁了哪几段、为什么"
                "used": [
                    {
                        "frag_id": fragment.frag_id,
                        "priority": fragment.priority,
                        "kind": fragment.kind,
                        "source": fragment.source,
                        "symbol": fragment.symbol,
                        "tokens_est": fragment.tokens_est,
                        "score": fragment.score,
                        "sources": list(fragment.sources),
                        "trimmed": fragment.trimmed,
                    }
                    for fragment in bundle.fragments
                ],
                "dropped": list(bundle.dropped),
                "degraded": list(bundle.degraded),
            },
            metrics={
                "tokens_est": bundle.used_tokens,
                "context_dropped": len(bundle.dropped),
                "retrieval_elapsed_ms": retrieval.get("elapsed_ms", 0),
            },
            reuse_hint="同一需求可直接复用 context.json 重跑 N2",
        )


class N2Generate:
    node_id = "N2"
    title = "定向生成"

    def __init__(self, model: ModelClient, artifacts: ArtifactStore) -> None:
        self._model = model
        self._artifacts = artifacts

    async def run(self, state: ChainState) -> NodeProduct:
        if state.context is None:
            raise NodeInputError("N2 缺少 N1 的上下文包")

        request = ModelRequest(
            node=self.node_id,
            system=CODEGEN_SYSTEM_PROMPT,
            prompt=state.context.prompt(),
            response_schema=GenerationResult.model_json_schema(),
        )
        response = await self._model.complete(request)
        result = self._parse_result(response)
        patch = normalize_diff(result.patch)
        stats = check_patch_applies(patch, DEMO_FILES)

        state.generation = result.model_copy(update={"patch": patch})
        state.patch = patch

        document = {
            "task_id": str(state.task_id),
            "node": self.node_id,
            "model": response.model_name,
            "tokens_in": response.tokens_in,
            "tokens_out": response.tokens_out,
            "model_latency_ms": response.latency_ms,
            "model_attempts": response.attempts,
            "validation_errors": list(response.validation_errors),
            "fallback": response.fallback,
            "fallback_reason": response.fallback_reason,
            "request": {
                "system": request.system,
                "prompt": request.prompt,
            },
            "result": result.model_dump(mode="json"),
            "patch_stats": {
                "files": [
                    {
                        "path": item.path,
                        "status": item.status,
                        "additions": item.additions,
                        "deletions": item.deletions,
                    }
                    for item in stats.files
                ],
                "additions": stats.additions,
                "deletions": stats.deletions,
            },
        }
        reference = await self._artifacts.put_text(
            state.task_id,
            "generation.json",
            json.dumps(document, ensure_ascii=False, indent=2),
            kind="application/json",
            produced_by=self.node_id,
        )

        fallback_note = "，网关不可用已回退 Mock" if response.fallback else ""
        return NodeProduct(
            node=self.node_id,
            summary=(
                f"生成 {len(stats.files)} 个文件（+{stats.additions}/-{stats.deletions}），"
                f"模型 {response.model_name}{fallback_note}"
                f"（{response.attempts} 次尝试，{response.latency_ms}ms）"
            ),
            artifacts=[reference],
            evidence=list(result.refs_used),
            facts={
                "model": response.model_name,
                "model_attempts": response.attempts,
                "model_latency_ms": response.latency_ms,
                "model_fallback": response.fallback,
                "model_fallback_reason": response.fallback_reason,
                "validation_errors": list(response.validation_errors),
                "files": [item.path for item in stats.files],
                "additions": stats.additions,
                "deletions": stats.deletions,
                "assumptions": list(result.assumptions),
                "symbol": result.symbol_contract.symbol,
            },
            metrics={
                "tokens_in": response.tokens_in,
                "tokens_out": response.tokens_out,
                "tokens_total": response.tokens_in + response.tokens_out,
                "model_latency_ms": response.latency_ms,
                "model_attempts": response.attempts,
                "model_fallback": response.fallback,
            },
            reuse_hint="补丁已通过 git apply --check；同模型同输入可复现",
        )

    @staticmethod
    def _parse_result(response: ModelResponse) -> GenerationResult:
        try:
            data = (
                response.structured
                if response.structured is not None
                else parse_json_object(response.text)
            )
            return GenerationResult.model_validate(data)
        except Exception as exc:  # noqa: BLE001 - 统一转成节点输出错误再重试
            raise NodeOutputError(f"模型输出不符合契约：{exc}") from exc


class N6Deliver:
    node_id = "N6"
    title = "交付封装"

    def __init__(self, artifacts: ArtifactStore) -> None:
        self._artifacts = artifacts

    async def run(self, state: ChainState) -> NodeProduct:
        if state.patch is None or state.generation is None:
            raise NodeInputError("N6 缺少 N2 的补丁或生成结果")

        stats: PatchStats = summarize_diff(state.patch)
        patch_ref = await self._artifacts.put_text(
            state.task_id,
            PATCH_ARTIFACT,
            state.patch,
            kind="text/x-diff",
            produced_by=self.node_id,
        )
        package = CodeDeliveryPackage(
            package_id=f"cdp_{uuid4().hex[:12]}",
            task_id=state.task_id,
            trace_id=state.trace_id,
            patch=DeliveryPatchInfo(
                ref=patch_ref.ref,
                files=len(stats.files),
                additions=stats.additions,
                deletions=stats.deletions,
            ),
            files=list(stats.paths),
            symbol_contract=state.generation.symbol_contract,
            assumptions=list(state.generation.assumptions),
            reuse_hint="先在 data/demo-repo 执行 git apply --check，再决定是否应用",
            created_at=datetime.now(UTC),
        )
        delivery_ref = await self._artifacts.put_text(
            state.task_id,
            "delivery.json",
            package.model_dump_json(indent=2),
            kind="application/json",
            produced_by=self.node_id,
        )
        state.delivery = package

        return NodeProduct(
            node=self.node_id,
            summary=(
                f"交付 {len(stats.files)} 个文件（+{stats.additions}/-{stats.deletions}），"
                f"patch.diff 已落盘"
            ),
            artifacts=[patch_ref, delivery_ref],
            evidence=[patch_ref.ref, delivery_ref.ref],
            facts={
                "package_id": package.package_id,
                "files": list(stats.paths),
                "patch_ref": patch_ref.ref,
            },
            reuse_hint=package.reuse_hint,
        )


def _completed_nodes(events: list[EventView]) -> set[str]:
    return {
        event.node_id
        for event in events
        if event.type == EventType.NODE_COMPLETED.value and event.node_id is not None
    }


def _has_codegen_plan(events: list[EventView]) -> bool:
    return any(
        event.type == EventType.PLAN_GENERATED.value
        and event.payload.get("chain_id", CODEGEN_CHAIN) == CODEGEN_CHAIN
        for event in events
    )


def _find_patch_ref(events: list[EventView]) -> str | None:
    for event in reversed(events):
        if event.type != EventType.NODE_COMPLETED.value or event.node_id != "N6":
            continue
        for artifact in event.payload.get("artifacts", []):
            ref = str(artifact.get("ref", ""))
            if ref.endswith(f"/{PATCH_ARTIFACT}"):
                return ref
    return None


def _skipped_nodes(events: list[EventView], node_ids: list[str]) -> set[str]:
    return skipped_nodes(events, node_ids)


def _attempt_offsets(events: list[EventView], node_ids: list[str]) -> dict[str, int]:
    """重试编号从历史最大 attempt 继续，时间线上能看到 `×2`。"""
    offsets: dict[str, int] = {}
    for event in events:
        if event.type != EventType.NODE_STARTED.value or event.node_id not in node_ids:
            continue
        offsets[event.node_id] = max(offsets.get(event.node_id, 0), event.attempt or 0)
    return offsets


async def _load_context(
    task_id: UUID,
    artifacts: ArtifactStore,
) -> ContextBundle | None:
    try:
        text = await artifacts.read_text(task_id, "context.json")
    except FileNotFoundError:
        return None
    try:
        return ContextBundle.model_validate_json(text)
    except ValueError:
        return None


async def _load_generation(
    task_id: UUID,
    artifacts: ArtifactStore,
) -> GenerationResult | None:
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
    except ValueError:
        return None


async def _load_patch(task_id: UUID, artifacts: ArtifactStore) -> str | None:
    try:
        return await artifacts.read_text(task_id, PATCH_ARTIFACT)
    except FileNotFoundError:
        return None


async def _hydrate_state(
    state: ChainState,
    *,
    completed: set[str],
    pending: list[str],
    artifacts: ArtifactStore,
) -> None:
    """重跑中间节点时，把上游已完成节点的产物读回内存态。"""
    if "N2" in pending and "N1" in completed and state.context is None:
        context = await _load_context(state.task_id, artifacts)
        if context is None:
            raise NodeActionError(
                "N1 已完成但 context.json 缺失，请先重试 N1 重建上下文"
            )
        state.context = context

    if "N6" in pending and "N2" in completed:
        if state.generation is None:
            generation = await _load_generation(state.task_id, artifacts)
            if generation is None:
                raise NodeActionError(
                    "N2 已完成但 generation.json 缺失，请先重试 N2 重新生成"
                )
            state.generation = generation
        if state.patch is None:
            patch = await _load_patch(state.task_id, artifacts)
            if patch is None:
                raise NodeActionError(
                    "N2 已完成但 patch.diff 缺失，请先重试 N2 重新生成"
                )
            state.patch = patch


async def run_codegen_chain(
    task_id: UUID,
    *,
    store: StateStore,
    model: ModelClient,
    artifacts: ArtifactStore,
    retriever: Retriever | None = None,
    force_from: str | None = None,
) -> ChainRun:
    """顺序执行 N1/N2/N6。

    第六步起 N1 可注入真实检索；`retriever=None` 时回退第四步的写死上下文，
    单元测试与离线兜底都走这条路径。

    - 幂等：三个节点都已完成时直接返回，不重复写事件；
    - `force_from`：从该节点起重跑（重试节点），上游必须已完成，产物从磁盘读回；
    - 人工跳过：链路停在第一个被跳过的节点，下游不执行（降级），返回 `stopped_at`。
    失败重试由 NodeExecutor 负责；这里只负责规划事件与最终视图。
    """
    nodes: list[CodegenNode] = [
        N1Assemble(artifacts, retriever),
        N2Generate(model, artifacts),
        N6Deliver(artifacts),
    ]
    node_ids = [node.node_id for node in nodes]
    if force_from is not None and force_from not in node_ids:
        raise NodeActionError(f"节点 {force_from} 不在 C-Code 链路（N1/N2/N6）里")

    view = await store.replay(task_id)
    events = await store.events(task_id)
    completed = _completed_nodes(events)
    skipped = _skipped_nodes(events, node_ids)
    order = {node_id: index for index, node_id in enumerate(node_ids)}

    stopped_at: str | None = None
    if force_from is None:
        pending: list[str] = []
        for node_id in node_ids:
            if node_id in skipped:
                stopped_at = node_id
                break
            if node_id not in completed:
                pending.append(node_id)
        start = order[pending[0]] if pending else len(node_ids)
    else:
        start = order[force_from]
        missing = [node_id for node_id in node_ids[:start] if node_id not in completed]
        if missing:
            raise NodeActionError(
                f"上游节点 {'、'.join(missing)} 尚未完成，请先重试上游节点"
            )
        pending = node_ids[start:]

    if not pending:
        return ChainRun(
            task_id=task_id,
            trace_id=view.trace_id,
            state=view.state,
            nodes=(),
            patch_ref=_find_patch_ref(events),
            skipped=True,
            stopped_at=stopped_at,
        )

    if not _has_codegen_plan(events):
        await store.append(
            task_id,
            EventType.PLAN_GENERATED,
            {"chain_id": CODEGEN_CHAIN, "nodes": node_ids},
            actor="manager",
            chain_id=CODEGEN_CHAIN,
        )

    state = ChainState(
        task_id=view.task_id,
        task_no=view.task_no,
        trace_id=view.trace_id,
        title=view.title,
        requirement=view.requirement,
        project_id=view.project_id,
    )
    await _hydrate_state(
        state, completed=completed, pending=pending, artifacts=artifacts
    )

    pending_set = set(pending)
    run_nodes = [node for node in nodes if node.node_id in pending_set]
    offsets = _attempt_offsets(events, pending)
    records = await NodeExecutor(
        store, chain_id=CODEGEN_CHAIN, attempt_offsets=offsets
    ).run(task_id, run_nodes, state)
    final_view = await store.replay(task_id)
    return ChainRun(
        task_id=task_id,
        trace_id=view.trace_id,
        state=final_view.state,
        nodes=tuple(records),
        patch_ref=state.delivery.patch.ref if state.delivery else _find_patch_ref(events),
        stopped_at=stopped_at,
    )
