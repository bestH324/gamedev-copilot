"""工作台读模型（第九步）：节点目录、状态推导、节点卡、节点详情与效能数。

事件是唯一事实源；本模块只读事件与产物，不写库、不跑节点、不碰 Git。

口径（第 12.10 / 12.15 章）：

- 节点状态取该节点最后一次生命周期事件（`NodeStarted` / `NodeCompleted` /
  `NodeFailed`）；之后若有一条 `DecisionRecorded(decision=skip_node)`，状态是
  `skipped`；没有生命周期事件则是 `pending`。
- 节点卡只放"时间线上要看见"的字段：状态、耗时、token、证据数。
- 节点详情按四块组织：概览 / 输入 / 输出 / 日志，额外带后端算好的操作可用性
  （`actions[].enabled` 由后端算，前端不重复实现状态机）。
- 效能数从事件派生：耗时、token、完成节点数、重试节点数、评审问题数与门禁结论。
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from core.artifacts import ArtifactRef, ArtifactStore
from core.codegen import ContextBundle, ContextFragment
from core.errors import NodeNotFound
from core.replay import EventView
from shared.enums import EventType, NodeStatus

# 节点完成事件里的 status 取值；payload 由 NodeProduct 写入
_LIFECYCLE = {
    EventType.NODE_STARTED.value,
    EventType.NODE_COMPLETED.value,
    EventType.NODE_FAILED.value,
}
# 单份产物进详情页的最大字符数；超出只给摘要，完整内容走文件
MAX_ARTIFACT_CHARS = 200_000


@dataclass(frozen=True)
class NodeSpec:
    """一个节点的静态信息：属于哪条链路、消费什么、产出什么。"""

    node_id: str
    title: str
    phase: str
    chain: str
    order: int
    inputs: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()


# Demo 的 12 个核心节点（第 16.2 章）；顺序即时间线与执行顺序
NODES: tuple[NodeSpec, ...] = (
    NodeSpec(
        "N1", "上下文装配与指令化", "代码生成", "codegen", 0,
        outputs=("context.json",),
    ),
    NodeSpec(
        "N2", "定向生成", "代码生成", "codegen", 1,
        inputs=("context.json",), outputs=("generation.json",),
    ),
    NodeSpec(
        "N6", "交付封装", "代码生成", "codegen", 2,
        inputs=("generation.json",), outputs=("patch.diff", "delivery.json"),
    ),
    NodeSpec(
        "R1", "评审预处理与技术栈识别", "评审与门禁", "review", 3,
        inputs=("patch.diff",), outputs=("review_scope.json",),
    ),
    NodeSpec(
        "R2", "规则校验", "评审与门禁", "review", 4,
        inputs=("review_scope.json",), outputs=("rule_result.json",),
    ),
    NodeSpec(
        "R6", "评审报告", "评审与门禁", "review", 5,
        inputs=("review_scope.json", "rule_result.json"), outputs=("review.json",),
    ),
    # G2 在事件里属于 chain.commit（门禁只拦提交），时间线上和评审放在一起
    NodeSpec(
        "G2", "增量质量门禁", "评审与门禁", "review", 6,
        inputs=("review.json", "patch.diff"), outputs=("gate.json",),
    ),
    NodeSpec(
        "G1", "分支创建与命名校验", "提交与 PR", "commit", 7,
        inputs=("patch.diff",), outputs=("branch.json",),
    ),
    NodeSpec(
        "G3", "规范化提交内容", "提交与 PR", "commit", 8,
        inputs=("branch.json", "review.json", "gate.json", "patch.diff"),
        outputs=("commit_message.json",),
    ),
    NodeSpec(
        "G4", "本地提交与前置钩子", "提交与 PR", "commit", 9,
        inputs=("commit_message.json", "patch.diff"), outputs=("commit.json",),
    ),
    NodeSpec(
        "G6", "PR 描述生成", "提交与 PR", "commit", 10,
        inputs=("commit.json", "review.json", "gate.json"),
        outputs=("pr.json", "PR.md"),
    ),
    NodeSpec(
        "G7", "结果交付与效能沉淀", "提交与 PR", "commit", 11,
        inputs=("commit.json", "pr.json", "review.json", "gate.json"),
        outputs=("delivery_report.json",),
    ),
)

PHASES: tuple[str, ...] = ("代码生成", "评审与门禁", "提交与 PR")
_NODE_BY_ID = {spec.node_id: spec for spec in NODES}


class NodeAction(BaseModel):
    """节点操作；不可用时必须带原因，按钮只禁用不移除（第 12.15.6 章）。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    label: str
    enabled: bool
    reason: str | None = None


class NodeArtifactText(BaseModel):
    """产物文本；大文件只回摘要，`truncated` 明确标注。"""

    model_config = ConfigDict(extra="forbid")

    name: str
    ref: str | None = None
    kind: str = "text/plain"
    content: str | None = None
    truncated: bool = False


class NodeCard(BaseModel):
    """时间线上的节点卡：状态、耗时、token、证据数（第 16.2 章第九步）。"""

    model_config = ConfigDict(extra="forbid")

    node: str
    title: str
    phase: str
    chain: str
    status: str
    attempts: int
    duration_ms: int | None = None
    tokens: dict[str, int] = Field(default_factory=dict)
    evidence_count: int = 0
    summary: str = ""
    started_at: datetime | None = None
    completed_at: datetime | None = None


class NodeOverview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    facts: dict[str, Any] = Field(default_factory=dict)
    metrics: dict[str, Any] = Field(default_factory=dict)
    evidence: list[str] = Field(default_factory=list)
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    started_at: datetime | None = None
    completed_at: datetime | None = None
    error: dict[str, Any] | None = None


class NodeInputView(BaseModel):
    """输入 Tab：N1 是上下文清单 + 裁剪记录，其余节点是上游产物。"""

    model_config = ConfigDict(extra="forbid")

    fragments: list[ContextFragment] = Field(default_factory=list)
    dropped: list[dict[str, Any]] = Field(default_factory=list)
    degraded: list[dict[str, Any]] = Field(default_factory=list)
    budget_tokens: int | None = None
    used_tokens: int | None = None
    artifacts: list[NodeArtifactText] = Field(default_factory=list)


class NodeOutputView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifacts: list[NodeArtifactText] = Field(default_factory=list)
    diff: str | None = None


class NodeLogItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rev: int
    type: str
    attempt: int | None = None
    actor: str
    created_at: datetime
    payload: dict[str, Any] = Field(default_factory=dict)


class NodeDetail(BaseModel):
    """节点详情四 Tab + 底部操作的数据契约（第 12.15.7 章）。"""

    model_config = ConfigDict(extra="forbid")

    task_id: UUID
    trace_id: str
    node: str
    title: str
    phase: str
    chain: str
    status: str
    attempts: int
    duration_ms: int | None = None
    tokens: dict[str, int] = Field(default_factory=dict)
    evidence_count: int = 0
    summary: str = ""
    overview: NodeOverview
    input: NodeInputView
    output: NodeOutputView
    logs: list[NodeLogItem] = Field(default_factory=list)
    actions: list[NodeAction] = Field(default_factory=list)


class EfficiencySummary(BaseModel):
    """交付页的两三个效能数（第九步先给最小集，第十步换成指标记录）。"""

    model_config = ConfigDict(extra="forbid")

    wall_ms: int = 0
    node_ms: int = 0
    tokens_total: int = 0
    context_tokens: int = 0
    nodes_completed: int = 0
    retried_nodes: int = 0
    review_issues: int = 0
    gate_verdict: str | None = None


def get_node(node: str) -> NodeSpec:
    spec = _NODE_BY_ID.get(node)
    if spec is None:
        raise NodeNotFound(node)
    return spec


def node_catalog() -> tuple[NodeSpec, ...]:
    return NODES


def lifecycle_events(events: Sequence[EventView], node: str) -> list[EventView]:
    return [
        event
        for event in events
        if event.node_id == node and event.type in _LIFECYCLE
    ]


def skip_decision(events: Sequence[EventView], node: str) -> EventView | None:
    """该节点最后一次"跳过"决策；之后的执行会让它失效。"""
    found: EventView | None = None
    for event in events:
        if event.type != EventType.DECISION_RECORDED.value:
            continue
        if event.payload.get("decision") != "skip_node":
            continue
        if (event.payload.get("node") or event.node_id) != node:
            continue
        found = event
    return found


def node_status(events: Sequence[EventView], node: str) -> str:
    lifecycle = lifecycle_events(events, node)
    decision = skip_decision(events, node)
    if decision is not None and (not lifecycle or decision.rev > lifecycle[-1].rev):
        return NodeStatus.SKIPPED.value
    if not lifecycle:
        return NodeStatus.PENDING.value
    last = lifecycle[-1]
    if last.type == EventType.NODE_FAILED.value:
        return NodeStatus.FAILED.value
    if last.type == EventType.NODE_STARTED.value:
        return NodeStatus.RUNNING.value
    status = str(last.payload.get("status", NodeStatus.SUCCEEDED.value))
    try:
        return NodeStatus(status).value
    except ValueError:
        return NodeStatus.SUCCEEDED.value


def latest_completed(events: Sequence[EventView], node: str) -> EventView | None:
    for event in reversed(list(events)):
        if event.node_id == node and event.type == EventType.NODE_COMPLETED.value:
            return event
    return None


def latest_started(events: Sequence[EventView], node: str) -> EventView | None:
    for event in reversed(list(events)):
        if event.node_id == node and event.type == EventType.NODE_STARTED.value:
            return event
    return None


def latest_failed(events: Sequence[EventView], node: str) -> EventView | None:
    for event in reversed(list(events)):
        if event.node_id == node and event.type == EventType.NODE_FAILED.value:
            return event
    return None


def attempt_count(events: Sequence[EventView], node: str) -> int:
    return sum(
        1
        for event in events
        if event.node_id == node and event.type == EventType.NODE_STARTED.value
    )


def skipped_nodes(
    events: Sequence[EventView],
    node_ids: Sequence[str] | None = None,
) -> set[str]:
    """当前处于"已跳过"的节点集合；链路据此判断是否停在上游。"""
    candidates = node_ids or [spec.node_id for spec in NODES]
    return {
        node_id
        for node_id in candidates
        if node_status(events, node_id) == NodeStatus.SKIPPED.value
    }


def _tokens(completed: EventView | None) -> dict[str, int]:
    if completed is None:
        return {}
    metrics = completed.payload.get("metrics") or {}
    tokens: dict[str, int] = {}
    for key, name in (
        ("tokens_in", "in"),
        ("tokens_out", "out"),
        ("tokens_total", "total"),
        ("tokens_est", "context"),
    ):
        value = metrics.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            tokens[name] = value
    if "total" not in tokens and {"in", "out"} <= tokens.keys():
        tokens["total"] = tokens["in"] + tokens["out"]
    return tokens


def _duration(completed: EventView | None) -> int | None:
    if completed is None:
        return None
    value = (completed.payload.get("metrics") or {}).get("duration_ms")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def build_node_cards(events: Sequence[EventView]) -> list[NodeCard]:
    cards: list[NodeCard] = []
    for spec in NODES:
        completed = latest_completed(events, spec.node_id)
        failed = latest_failed(events, spec.node_id)
        status = node_status(events, spec.node_id)
        summary = ""
        if completed is not None and status != NodeStatus.SKIPPED.value:
            summary = str(completed.payload.get("summary", ""))
        elif failed is not None:
            summary = str(failed.payload.get("message", ""))
        elif status == NodeStatus.SKIPPED.value:
            decision = skip_decision(events, spec.node_id)
            reason = (decision.payload.get("reason") if decision else "") or "未填理由"
            summary = f"已跳过：{reason}"
        started = latest_started(events, spec.node_id)
        cards.append(
            NodeCard(
                node=spec.node_id,
                title=spec.title,
                phase=spec.phase,
                chain=spec.chain,
                status=status,
                attempts=attempt_count(events, spec.node_id),
                duration_ms=_duration(completed),
                tokens=_tokens(completed),
                evidence_count=len(completed.payload.get("evidence") or []) if completed else 0,
                summary=summary,
                started_at=started.created_at if started else None,
                completed_at=completed.created_at if completed else None,
            )
        )
    return cards


def actions_for(
    spec: NodeSpec,
    status: str,
    *,
    patch_available: bool,
) -> list[NodeAction]:
    """可用性矩阵（第 12.15.6 章）：按钮永远列出，禁用时说明原因。"""
    succeeded = {
        NodeStatus.SUCCEEDED.value,
        NodeStatus.WARNING.value,
        NodeStatus.BLOCKED.value,
    }
    retry_enabled = status in succeeded | {NodeStatus.FAILED.value, NodeStatus.SKIPPED.value}
    retry_reason = None
    if not retry_enabled:
        retry_reason = (
            "节点尚未执行，先运行所在链路"
            if status == NodeStatus.PENDING.value
            else "节点执行中，结束后才能重试"
        )

    skip_enabled = status in {
        NodeStatus.PENDING.value,
        NodeStatus.FAILED.value,
        NodeStatus.BLOCKED.value,
    }
    skip_reason = None
    if not skip_enabled:
        skip_reason = (
            "该节点已跳过"
            if status == NodeStatus.SKIPPED.value
            else "已完成的节点不能跳过（可直接重试）"
            if status in succeeded
            else "节点执行中不能跳过"
        )

    actions = [
        NodeAction(id="retry", label="重试", enabled=retry_enabled, reason=retry_reason),
        NodeAction(id="skip", label="跳过", enabled=skip_enabled, reason=skip_reason),
    ]
    if spec.node_id == "N6":
        actions.append(
            NodeAction(
                id="apply_patch",
                label="应用补丁",
                enabled=patch_available,
                reason=None if patch_available else "还没有 patch.diff",
            )
        )
    actions.append(NodeAction(id="copy_trace_id", label="复制 TraceID", enabled=True))
    return actions


async def _read_artifact(
    artifacts: ArtifactStore,
    task_id: UUID,
    name: str,
) -> NodeArtifactText | None:
    try:
        text = await artifacts.read_text(task_id, name)
    except FileNotFoundError:
        return None
    truncated = len(text) > MAX_ARTIFACT_CHARS
    return NodeArtifactText(
        name=name,
        ref=f"art://pkg/{task_id}/{name}",
        content=text[:MAX_ARTIFACT_CHARS] if truncated else text,
        truncated=truncated,
    )


def _artifact_kind(name: str) -> str:
    lowered = name.lower()
    if lowered.endswith(".json"):
        return "application/json"
    if lowered.endswith(".md"):
        return "text/markdown"
    if lowered.endswith(".diff"):
        return "text/x-diff"
    return "text/plain"


async def _read_named_artifacts(
    artifacts: ArtifactStore,
    task_id: UUID,
    names: Sequence[str],
) -> list[NodeArtifactText]:
    found: list[NodeArtifactText] = []
    for name in names:
        item = await _read_artifact(artifacts, task_id, name)
        if item is not None:
            item.kind = _artifact_kind(name)
            found.append(item)
    return found


async def _load_context(
    artifacts: ArtifactStore,
    task_id: UUID,
) -> ContextBundle | None:
    item = await _read_artifact(artifacts, task_id, "context.json")
    if item is None or item.content is None:
        return None
    try:
        return ContextBundle.model_validate_json(item.content)
    except ValueError:
        return None


def _overview(
    spec: NodeSpec,
    events: Sequence[EventView],
    status: str,
) -> NodeOverview:
    completed = latest_completed(events, spec.node_id)
    failed = latest_failed(events, spec.node_id)
    started = latest_started(events, spec.node_id)
    error = None
    if failed is not None and (completed is None or failed.rev > completed.rev):
        error = {
            "error_class": failed.payload.get("error_class"),
            "message": failed.payload.get("message"),
            "retryable": failed.payload.get("retryable"),
        }
    if completed is not None and status != NodeStatus.SKIPPED.value:
        return NodeOverview(
            summary=str(completed.payload.get("summary", "")),
            facts=dict(completed.payload.get("facts") or {}),
            metrics=dict(completed.payload.get("metrics") or {}),
            evidence=[str(item) for item in completed.payload.get("evidence") or []],
            artifacts=[
                ArtifactRef.model_validate(item)
                for item in completed.payload.get("artifacts") or []
            ],
            started_at=started.created_at if started else None,
            completed_at=completed.created_at,
            error=error,
        )
    summary = ""
    if status == NodeStatus.SKIPPED.value:
        decision = skip_decision(events, spec.node_id)
        summary = f"已跳过：{(decision.payload.get('reason') if decision else '') or '未填理由'}"
    return NodeOverview(
        summary=summary,
        started_at=started.created_at if started else None,
        error=error,
    )


async def build_node_detail(
    task_id: UUID,
    node: str,
    *,
    events: Sequence[EventView],
    artifacts: ArtifactStore,
    trace_id: str,
) -> NodeDetail:
    spec = get_node(node)
    status = node_status(events, node)
    completed = latest_completed(events, node)

    context = await _load_context(artifacts, task_id) if node == "N1" else None
    input_artifacts: list[NodeArtifactText] = []
    if context is None:
        input_artifacts = await _read_named_artifacts(artifacts, task_id, spec.inputs)

    output_artifacts = await _read_named_artifacts(artifacts, task_id, spec.outputs)
    # N2 生成补丁、N6 落盘补丁：两者的输出 Tab 都直接看 diff
    diff = None
    if node in {"N2", "N6"}:
        patch_item = await _read_artifact(artifacts, task_id, "patch.diff")
        diff = patch_item.content if patch_item is not None else None

    patch_available = await _read_artifact(artifacts, task_id, "patch.diff") is not None
    overview = _overview(spec, events, status)

    return NodeDetail(
        task_id=task_id,
        trace_id=trace_id,
        node=spec.node_id,
        title=spec.title,
        phase=spec.phase,
        chain=spec.chain,
        status=status,
        attempts=attempt_count(events, node),
        duration_ms=_duration(completed),
        tokens=_tokens(completed),
        evidence_count=len(completed.payload.get("evidence") or []) if completed else 0,
        summary=overview.summary,
        overview=overview,
        input=NodeInputView(
            fragments=list(context.fragments) if context else [],
            dropped=list(context.dropped) if context else [],
            degraded=list(context.degraded) if context else [],
            budget_tokens=context.budget_tokens if context else None,
            used_tokens=context.used_tokens if context else None,
            artifacts=input_artifacts,
        ),
        output=NodeOutputView(artifacts=output_artifacts, diff=diff),
        logs=[
            NodeLogItem(
                rev=event.rev,
                type=event.type,
                attempt=event.attempt,
                actor=event.actor,
                created_at=event.created_at,
                payload=dict(event.payload),
            )
            for event in events
            if event.node_id == node
        ],
        actions=actions_for(spec, status, patch_available=patch_available),
    )


def summarize_efficiency(events: Sequence[EventView]) -> EfficiencySummary:
    """从事件算交付页的三个数（耗时 / token / 评审问题），不写指标表。"""
    if not events:
        return EfficiencySummary()
    started = min(event.created_at for event in events)
    finished = max(event.created_at for event in events)
    wall_ms = max(0, int((finished - started).total_seconds() * 1000))

    node_ms = 0
    tokens_total = 0
    context_tokens = 0
    completed_count = 0
    retried = 0
    review_issues = 0
    gate_verdict: str | None = None

    for spec in NODES:
        completed = latest_completed(events, spec.node_id)
        attempts = attempt_count(events, spec.node_id)
        if attempts > 1:
            retried += 1
        if completed is None:
            continue
        completed_count += 1
        metrics = completed.payload.get("metrics") or {}
        duration = metrics.get("duration_ms")
        if isinstance(duration, int) and not isinstance(duration, bool):
            node_ms += duration
        tokens = _tokens(completed)
        tokens_total += tokens.get("total", 0)
        context_tokens += tokens.get("context", 0)
        if spec.node_id == "R6":
            stats = completed.payload.get("facts", {}).get("stats") or {}
            review_issues = sum(
                int(stats.get(key, 0) or 0)
                for key in ("severe", "warning", "suggestion")
            )
        if spec.node_id == "G2":
            verdict = completed.payload.get("facts", {}).get("verdict")
            if isinstance(verdict, str):
                gate_verdict = verdict

    return EfficiencySummary(
        wall_ms=wall_ms,
        node_ms=node_ms,
        tokens_total=tokens_total,
        context_tokens=context_tokens,
        nodes_completed=completed_count,
        retried_nodes=retried,
        review_issues=review_issues,
        gate_verdict=gate_verdict,
    )


__all__ = [
    "EfficiencySummary",
    "MAX_ARTIFACT_CHARS",
    "NODES",
    "PHASES",
    "NodeAction",
    "NodeArtifactText",
    "NodeCard",
    "NodeDetail",
    "NodeInputView",
    "NodeLogItem",
    "NodeOutputView",
    "NodeOverview",
    "NodeSpec",
    "actions_for",
    "attempt_count",
    "build_node_cards",
    "build_node_detail",
    "get_node",
    "latest_completed",
    "node_catalog",
    "node_status",
    "skip_decision",
    "skipped_nodes",
    "summarize_efficiency",
]
