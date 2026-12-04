"""四层归因（第 11.7 章简化版，第 16.2 章第十步）。

只做规则拼装，不做反事实验证（第 16.2 章"简化归因（规则拼装）"）：

1. **L1 业务指标层**：按任务级别切片，找偏离整体最大的切片 → `AnomalyScope`；
2. **L2 模块链路层**：看切片内任务的**首个失败节点**（不是失败次数最多的节点）；
3. **L3 节点执行层**：把错误类/门禁检查/评审规则映射到 A–H 错误族；
4. **L4 根因要素层**：给出 K1–K9 根因候选、置信度与优化动作（必须带 action）。

输入是 `core.metrics` 的窗口与指标，输出直接给归因工作台；本模块不查库、
不写事件、不调模型。
"""

from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from statistics import mean
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from core.metrics import (
    ANOMALY_THRESHOLD,
    MetricValue,
    TaskMetrics,
    WindowMetrics,
    anomaly_id,
)
from core.nodeview import NODES
from shared.enums import ErrorFamily, MetricId, MetricStatus, RootCauseCode

_NODE_TITLES = {spec.node_id: spec.title for spec in NODES}

FAMILY_TITLES: dict[ErrorFamily, str] = {
    ErrorFamily.A_RETRIEVAL: "检索类",
    ErrorFamily.B_CONTEXT: "上下文类",
    ErrorFamily.C_GENERATION: "生成类",
    ErrorFamily.D_REVIEW: "评审类",
    ErrorFamily.E_DEBUG: "调试类",
    ErrorFamily.F_COMMIT: "提交类",
    ErrorFamily.G_GAME: "游戏专属",
    ErrorFamily.H_ENGINEERING: "工程类",
}

ROOT_CAUSE_TITLES: dict[RootCauseCode, str] = {
    RootCauseCode.K1_CONTEXT_MISSING: "上下文缺失",
    RootCauseCode.K2_RETRIEVAL_MISSED: "检索失败",
    RootCauseCode.K3_PROMPT_DEFECT: "提示词缺陷",
    RootCauseCode.K4_RULE_MISSING: "规则缺失",
    RootCauseCode.K5_MODEL_LIMIT: "模型能力不足",
    RootCauseCode.K6_TOOL_DEFECT: "工具缺陷",
    RootCauseCode.K7_UNCLEAR_TASK: "任务定义不清",
    RootCauseCode.K8_ENGINEERING: "工程故障",
    RootCauseCode.K9_KNOWLEDGE_MISSING: "项目知识缺失",
}


class AttributionLayer(BaseModel):
    """四层中的一层；`data` 放机器可读事实，界面只渲染不改写。"""

    model_config = ConfigDict(extra="forbid")

    layer: str
    name: str
    question: str
    conclusion: str
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list)
    data: dict[str, Any] = Field(default_factory=dict)


class RootCauseAction(BaseModel):
    """根因对应的优化动作；没有 action 的归因等于没做（第 11.7.5 章）。"""

    model_config = ConfigDict(extra="forbid")

    type: str
    target: str
    description: str
    verify: str


class RootCauseCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: RootCauseCode
    title: str
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str
    action: RootCauseAction


class AttributionReport(BaseModel):
    """`GET /v1/metrics/attribution` 的响应：四层结论 + 根因候选。"""

    model_config = ConfigDict(extra="forbid")

    anomaly_id: str
    metric_id: MetricId
    metric_label: str
    project_id: UUID | None = None
    window_start: datetime
    window_end: datetime
    baseline: float | None = None
    observed: float | None = None
    delta: float | None = None
    change: float | None = None
    status: MetricStatus
    conclusion: str
    layers: list[AttributionLayer] = Field(default_factory=list)
    root_causes: list[RootCauseCandidate] = Field(default_factory=list)
    created_at: datetime


def _fmt(metric: MetricValue, value: float | None) -> str:
    if value is None:
        return "—"
    if metric.unit == "ratio":
        return f"{value * 100:.1f}%"
    if metric.unit == "ms":
        return f"{value / 1000:.1f}s" if value >= 1000 else f"{int(value)}ms"
    return f"{value:.2f}"


def _slice_value(
    metric_id: MetricId,
    items: Sequence[TaskMetrics],
) -> tuple[float | None, int]:
    """按指标口径算一个切片的值与样本量；口径必须与窗口聚合一致。"""
    if metric_id is MetricId.TASK_SUCCESS_RATE:
        evaluated = [item for item in items if item.evaluated]
        if not evaluated:
            return None, 0
        return sum(1 for item in evaluated if item.success) / len(evaluated), len(
            evaluated
        )
    if metric_id is MetricId.FIRST_PASS_RATE:
        reviewed = [item for item in items if item.first_pass is not None]
        if not reviewed:
            return None, 0
        return sum(1 for item in reviewed if item.first_pass) / len(reviewed), len(
            reviewed
        )
    if metric_id is MetricId.AVG_DURATION_MS:
        values = [
            float(item.duration_ms)
            for item in items
            if item.finished and item.duration_ms is not None
        ]
        return (mean(values), len(values)) if values else (None, 0)
    values = [float(item.rounds) for item in items if item.rounds is not None]
    return (mean(values), len(values)) if values else (None, 0)


def _slice_lift(metric: MetricValue, value: float | None, overall: float | None) -> float | None:
    if value is None or overall is None or overall == 0:
        return None
    return (value - overall) / abs(overall)


def _is_failing(metric_id: MetricId, item: TaskMetrics, overall: float | None) -> bool:
    """归因关注的对象：明确的失败任务；质量/耗时类异常退化为"偏差任务"。"""
    if metric_id is MetricId.TASK_SUCCESS_RATE:
        # 只归因"已评估且失败"的任务：还在跑的任务不是失败，别把它们算进错误分布
        return item.evaluated and not item.success
    if metric_id is MetricId.FIRST_PASS_RATE:
        return item.first_pass is False
    if metric_id is MetricId.AVG_DURATION_MS:
        return (
            overall is not None
            and item.duration_ms is not None
            and item.duration_ms >= overall
        )
    return overall is not None and item.rounds is not None and item.rounds >= overall


def _first_failed_node(item: TaskMetrics) -> str | None:
    return item.first_failed_node


def _failure_signals(item: TaskMetrics) -> list[str]:
    """一个任务在 L3 的证据标签；只取第一条，避免同一任务被重复计数。"""
    if item.failure_kind in {"Incomplete", "NotExecuted"}:
        return []
    if item.failure_kind:
        if item.failure_kind == "GateBlocked" and item.gate_blocking_checks:
            return [f"gate:{item.gate_blocking_checks[0]}"]
        if item.failure_kind == "ReviewRejected" and item.review_rule_ids:
            return [f"rule:{item.review_rule_ids[0]}"]
        return [item.failure_kind]
    if item.first_pass is False and item.review_rule_ids:
        return [f"rule:{item.review_rule_ids[0]}"]
    if item.first_pass is False:
        return ["ReviewRejected"]
    return []


def _family_for(signal: str) -> ErrorFamily:
    """错误分类树（第 11.7.4 章）：只做规则可判定的一段。"""
    if signal.startswith("gate:"):
        check = signal.split(":", 1)[1]
        if check in {"meta_check", "asset_valid"}:
            return ErrorFamily.G_GAME
        if check == "review_gate":
            return ErrorFamily.D_REVIEW
        if check == "incremental_static":
            return ErrorFamily.C_GENERATION
        if check == "dependency":
            return ErrorFamily.F_COMMIT
        return ErrorFamily.D_REVIEW
    if signal.startswith("rule:"):
        # Demo 的三条规则都是生成质量问题（命名/魔数/空实现）
        return ErrorFamily.C_GENERATION
    if signal in {"ReviewRejected", "ReviewError", "PatchError"}:
        return ErrorFamily.D_REVIEW
    if signal in {"IndexUnavailable", "RetrievalError"}:
        return ErrorFamily.A_RETRIEVAL
    if signal in {"NodeInputError", "ContextBudgetError"}:
        return ErrorFamily.B_CONTEXT
    if signal in {
        "CommitInputError",
        "CommitHookError",
        "CommitBlockedError",
        "GitError",
    }:
        return ErrorFamily.F_COMMIT
    if signal in {
        "ModelSchemaError",
        "SchemaValidationError",
        "GenerationError",
        "NodeOutputError",
    }:
        return ErrorFamily.C_GENERATION
    if signal in {"ModelNotConfigured", "ModelHTTPError", "ModelTimeout"}:
        return ErrorFamily.H_ENGINEERING
    if signal in {"SlowTask", "RetryHeavy", "Incomplete", "NodeFailed"}:
        return ErrorFamily.H_ENGINEERING
    return ErrorFamily.H_ENGINEERING


def _error_description(signal: str) -> str:
    if signal.startswith("gate:"):
        return f"门禁检查 {signal.split(':', 1)[1]} 阻断"
    if signal.startswith("rule:"):
        return f"评审规则 {signal.split(':', 1)[1]} 命中"
    mapping = {
        "ModelSchemaError": "模型输出不符合 JSON Schema",
        "SchemaValidationError": "结构化输出校验失败",
        "ModelHTTPError": "模型网关 HTTP 失败",
        "ModelNotConfigured": "模型未配置或不可用",
        "ModelTimeout": "模型调用超时",
        "NodeInputError": "上游产物缺失，节点缺输入",
        "NodeOutputError": "节点输出不满足契约",
        "IndexUnavailable": "代码索引不可用",
        "RetrievalError": "检索失败",
        "CommitInputError": "提交前置条件不满足",
        "CommitHookError": "提交前钩子失败",
        "GitError": "Git 操作失败",
        "ReviewError": "补丁无法评审",
        "PatchError": "补丁无法解析",
        "GateBlocked": "门禁结论为 block",
        "ReviewRejected": "评审结论为 reject",
        "SlowTask": "任务耗时高于窗口均值",
        "RetryHeavy": "任务轮次高于窗口均值",
        "Incomplete": "任务未走到交付，且没有失败事件",
        "NotExecuted": "任务未执行",
    }
    return mapping.get(signal, signal)


def _action(
    action_type: str,
    target: str,
    description: str,
    verify: str,
) -> RootCauseAction:
    return RootCauseAction(
        type=action_type,
        target=target,
        description=description,
        verify=verify,
    )


def _candidates(family: ErrorFamily, signal: str) -> list[RootCauseCandidate]:
    """按错误族给根因候选；置信度是规则常量，Demo 不假装是统计值。"""
    if family is ErrorFamily.C_GENERATION:
        if signal == "ModelSchemaError":
            return [
                RootCauseCandidate(
                    code=RootCauseCode.K3_PROMPT_DEFECT,
                    title=ROOT_CAUSE_TITLES[RootCauseCode.K3_PROMPT_DEFECT],
                    confidence=0.72,
                    rationale="N2 输出未命中 Schema，优先怀疑指令里缺少输出契约/边界约束",
                    action=_action(
                        "prompt_patch",
                        "prompt.codegen.n2",
                        "在 N2 指令中补齐 JSON Schema、必填字段与失败时的自检步骤",
                        "补约束后重跑同一需求 3 例，首轮通过率回到基线则确认 K3",
                    ),
                ),
                RootCauseCandidate(
                    code=RootCauseCode.K5_MODEL_LIMIT,
                    title=ROOT_CAUSE_TITLES[RootCauseCode.K5_MODEL_LIMIT],
                    confidence=0.55,
                    rationale="若补约束仍失败，再怀疑模型能力不足",
                    action=_action(
                        "model_switch",
                        "model.route.default",
                        "换更强模型或拆小生成任务，保持 Schema 校验不变",
                        "同一批用例换模型重跑，通过率提升则确认 K5",
                    ),
                ),
            ]
        return [
            RootCauseCandidate(
                code=RootCauseCode.K3_PROMPT_DEFECT,
                title=ROOT_CAUSE_TITLES[RootCauseCode.K3_PROMPT_DEFECT],
                confidence=0.65,
                rationale="规则命中的是生成质量（命名/魔数/空实现），优先检查生成约束",
                action=_action(
                    "prompt_patch",
                    "prompt.codegen.n2",
                    "把命名规范、禁止魔数、禁止空实现写进生成指令与自检",
                    "补约束后重跑 Golden Set 与同批需求，warning 数下降则确认 K3",
                ),
            ),
            RootCauseCandidate(
                code=RootCauseCode.K5_MODEL_LIMIT,
                title=ROOT_CAUSE_TITLES[RootCauseCode.K5_MODEL_LIMIT],
                confidence=0.5,
                rationale="模型对约束的遵循度不足时，补提示词也不会收敛",
                action=_action(
                    "model_switch",
                    "model.route.default",
                    "换更强模型重跑同一批任务，观察规则命中率",
                    "换模型后规则命中率显著下降则确认 K5",
                ),
            ),
        ]
    if family is ErrorFamily.D_REVIEW:
        return [
            RootCauseCandidate(
                code=RootCauseCode.K4_RULE_MISSING,
                title=ROOT_CAUSE_TITLES[RootCauseCode.K4_RULE_MISSING],
                confidence=0.6,
                rationale="首轮未通过来自评审结论，检查规则是否覆盖该类问题或分级是否过严",
                action=_action(
                    "rule_add",
                    "rule.review",
                    "补规则/FixCatalog，或校准严重度阈值，避免误报与漏报同时存在",
                    "人工复核本批问题后重跑评审，verdict 与人工判断一致则确认 K4",
                ),
            )
        ]
    if family is ErrorFamily.B_CONTEXT:
        return [
            RootCauseCandidate(
                code=RootCauseCode.K1_CONTEXT_MISSING,
                title=ROOT_CAUSE_TITLES[RootCauseCode.K1_CONTEXT_MISSING],
                confidence=0.7,
                rationale="节点因上游产物/上下文缺失失败，先看 ContextTrace 里缺了什么",
                action=_action(
                    "context_spec",
                    "context.spec.n1",
                    "补 ContextSpec 或提高该优先级的配额，必要时记录裁剪原因",
                    "补齐缺失片段重跑该节点，通过则确认 K1",
                ),
            )
        ]
    if family is ErrorFamily.A_RETRIEVAL:
        return [
            RootCauseCandidate(
                code=RootCauseCode.K2_RETRIEVAL_MISSED,
                title=ROOT_CAUSE_TITLES[RootCauseCode.K2_RETRIEVAL_MISSED],
                confidence=0.7,
                rationale="索引/召回失败：先确认目标符号是否在库里，再调查询改写与权重",
                action=_action(
                    "retrieval_tune",
                    "retrieval.config",
                    "补术语表、调 RRF 权重或修索引新鲜度",
                    "用正确 query 重跑检索能命中则确认 K2",
                ),
            )
        ]
    if family is ErrorFamily.F_COMMIT:
        return [
            RootCauseCandidate(
                code=RootCauseCode.K6_TOOL_DEFECT,
                title=ROOT_CAUSE_TITLES[RootCauseCode.K6_TOOL_DEFECT],
                confidence=0.6,
                rationale="提交/钩子/Git 工具失败，先看工具输出与前置条件",
                action=_action(
                    "tool_fix",
                    "tool.commit",
                    "修工具校验或补前置条件检查，保留失败原因到事件",
                    "修工具后重跑同一补丁，提交成功且钩子全绿则确认 K6",
                ),
            )
        ]
    if family is ErrorFamily.G_GAME:
        return [
            RootCauseCandidate(
                code=RootCauseCode.K9_KNOWLEDGE_MISSING,
                title=ROOT_CAUSE_TITLES[RootCauseCode.K9_KNOWLEDGE_MISSING],
                confidence=0.55,
                rationale="资源/`.meta` 类问题通常来自项目知识未沉淀到规则与记忆",
                action=_action(
                    "knowledge_entry",
                    "memory.project.assets",
                    "把资源命名/`.meta`/GUID 约定沉淀到项目记忆与门禁规则",
                    "补记忆与规则后重跑同一类补丁，meta_check 通过则确认 K9",
                ),
            ),
            RootCauseCandidate(
                code=RootCauseCode.K4_RULE_MISSING,
                title=ROOT_CAUSE_TITLES[RootCauseCode.K4_RULE_MISSING],
                confidence=0.5,
                rationale="门禁已经能拦，但规则没有在生成前给出约束",
                action=_action(
                    "rule_add",
                    "rule.gate.meta_check",
                    "在生成阶段就校验新增资产的 `.meta` 是否成对出现",
                    "新增资产不再缺 `.meta` 则确认 K4",
                ),
            ),
        ]
    return [
        RootCauseCandidate(
            code=RootCauseCode.K8_ENGINEERING,
            title=ROOT_CAUSE_TITLES[RootCauseCode.K8_ENGINEERING],
            confidence=0.65,
            rationale="错误更像超时/限流/环境问题，先查服务日志与容量",
            action=_action(
                "capacity",
                "infra.model_gateway",
                "查同时间窗日志，必要时扩容/加限流退避与告警",
                "服务日志吻合且重跑通过则确认 K8",
            ),
        ),
        RootCauseCandidate(
            code=RootCauseCode.K6_TOOL_DEFECT,
            title=ROOT_CAUSE_TITLES[RootCauseCode.K6_TOOL_DEFECT],
            confidence=0.45,
            rationale="工具输出或校验缺陷也会表现为通用失败",
            action=_action(
                "tool_fix",
                "tool.chain.node",
                "给工具加输入校验与可读错误，保留原始异常",
                "工具修复后同类失败消失则确认 K6",
            ),
        ),
    ]


def _layer(
    layer: str,
    name: str,
    question: str,
    conclusion: str,
    confidence: float,
    evidence: Sequence[str] | None = None,
    data: dict[str, Any] | None = None,
) -> AttributionLayer:
    return AttributionLayer(
        layer=layer,
        name=name,
        question=question,
        conclusion=conclusion,
        confidence=round(confidence, 2),
        evidence=list(evidence or []),
        data=data or {},
    )


def _no_anomaly_layers(metric: MetricValue) -> list[AttributionLayer]:
    reason = {
        MetricStatus.OK: "未触发异常阈值，不需要归因",
        MetricStatus.NO_BASELINE: "没有上一窗口基线，无法判断异常",
        MetricStatus.NO_SAMPLE: "窗口内没有足够样本",
        MetricStatus.ANOMALY: "异常已确认，继续下钻",
    }[metric.status]
    data = {"status": metric.status.value}
    return [
        _layer("L1", "业务指标层", "哪里异常、多大范围", reason, 0.0, data=dict(data)),
        _layer("L2", "模块链路层", "哪条链路/模块", reason, 0.0, data=dict(data)),
        _layer("L3", "节点执行层", "什么错误类型", reason, 0.0, data=dict(data)),
        _layer("L4", "根因要素层", "底层诱因", reason, 0.0, data=dict(data)),
    ]


def attribute(metric: MetricValue, window: WindowMetrics) -> AttributionReport:
    """把异常指标拆成四层结论；非异常指标也返回四层（明确写"不需要归因"）。"""
    base = AttributionReport(
        anomaly_id=anomaly_id(metric.metric_id, window.window_start, window.window_end),
        metric_id=metric.metric_id,
        metric_label=metric.label,
        project_id=window.project_id,
        window_start=window.window_start,
        window_end=window.window_end,
        baseline=metric.baseline,
        observed=metric.value,
        delta=metric.delta,
        change=metric.change,
        status=metric.status,
        conclusion="",
        layers=_no_anomaly_layers(metric),
        root_causes=[],
        created_at=datetime.now(UTC),
    )
    if metric.status is not MetricStatus.ANOMALY:
        base.conclusion = f"{metric.label}未触发异常：{base.layers[0].conclusion}"
        return base

    overall = metric.value
    traces = list(window.traces)

    # ---- L1：按任务级别切片，找偏离最大的切片 ----
    levels = sorted({item.level.value for item in traces})
    slices: list[dict[str, Any]] = []
    for level in levels:
        value, sample = _slice_value(
            metric.metric_id, [item for item in traces if item.level.value == level]
        )
        slices.append(
            {
                "slice": level,
                "observed": value,
                "sample_size": sample,
                "lift": _slice_lift(metric, value, overall),
            }
        )
    worst: dict[str, Any] | None = None
    for slice_item in slices:
        if slice_item["observed"] is None or slice_item["lift"] is None:
            continue
        if worst is None:
            worst = slice_item
            continue
        if metric.direction == "higher_better":
            if slice_item["observed"] < worst["observed"]:
                worst = slice_item
        elif slice_item["observed"] > worst["observed"]:
            worst = slice_item
    # 切片与整体差距太小就认为"没有集中切片"，不硬编一个结论
    if worst is not None and (
        worst["lift"] is None or abs(worst["lift"]) < ANOMALY_THRESHOLD
    ):
        worst = None

    if worst is None:
        slice_conclusion = (
            f"{metric.label} {_fmt(metric, overall)}，各任务级别差异不显著，"
            "按整个窗口归因"
        )
        scope_label = "全窗口"
        scoped = traces
    else:
        lift_text = (
            f"{worst['lift'] * 100:+.1f}%" if worst["lift"] is not None else "—"
        )
        slice_conclusion = (
            f"{worst['slice']} 切片 {_fmt(metric, worst['observed'])}，"
            f"相对整体 {lift_text}（样本 {worst['sample_size']}），异常集中在这里"
        )
        scope_label = str(worst["slice"])
        scoped = [item for item in traces if item.level.value == worst["slice"]]

    l1 = _layer(
        "L1",
        "业务指标层",
        "哪里异常、多大范围",
        slice_conclusion,
        0.9 if worst is not None and worst["sample_size"] >= 2 else 0.65,
        evidence=[
            f"{metric.metric_id.value}: {_fmt(metric, overall)}",
            f"baseline: {_fmt(metric, metric.baseline)}",
            *[
                f"{item['slice']}: {_fmt(metric, item['observed'])}"
                f"（样本 {item['sample_size']}）"
                for item in slices
            ],
        ],
        data={
            "dimension": "task_level",
            "slice": worst["slice"] if worst is not None else None,
            "scope": scope_label,
            "observed": overall,
            "lifts": [item["lift"] for item in slices],
            "slices": slices,
        },
    )

    # ---- L2：首个失败节点（不是失败次数） ----
    failing = [
        item
        for item in scoped
        if _is_failing(metric.metric_id, item, overall)
    ]
    node_counter: Counter[str] = Counter(
        node for item in failing if (node := _first_failed_node(item))
    )
    top_node = node_counter.most_common(1)[0][0] if node_counter else None
    if top_node is not None:
        count = node_counter[top_node]
        share = count / len(failing) if failing else 0.0
        failed_traces = [
            item.trace_id
            for item in failing
            if item.first_failed_node == top_node
        ][:5]
        l2 = _layer(
            "L2",
            "模块链路层",
            "哪条链路/模块",
            f"首个失败节点 {top_node} {_NODE_TITLES.get(top_node, '')}："
            f"{count}/{len(failing)} 个失败任务（{share * 100:.0f}%）",
            0.85 if len(failing) >= 2 else 0.65,
            evidence=[
                f"node:{top_node} × {count}",
                *(f"task:{trace_id}" for trace_id in failed_traces),
            ],
            data={
                "node": top_node,
                "node_title": _NODE_TITLES.get(top_node),
                "count": count,
                "failed_tasks": len(failing),
                "share": share,
                "nodes": dict(node_counter),
                "scope": scope_label,
            },
        )
    else:
        retried = Counter(
            node
            for item in scoped
            for node, attempts in _retried_nodes(item).items()
            for _ in range(attempts)
        )
        if retried:
            node, count = retried.most_common(1)[0]
            conclusion = (
                f"没有节点失败事件；重试最多的是 {node}（{count} 次），"
                "按重试热点归因"
            )
        else:
            node, count = None, 0
            conclusion = "没有节点失败或重试事件，问题在链路之外（输入/需求/评审结论）"
        l2 = _layer(
            "L2",
            "模块链路层",
            "哪条链路/模块",
            conclusion,
            0.5,
            evidence=[f"retried:{node} × {count}"] if node else [],
            data={
                "node": node,
                "node_title": _NODE_TITLES.get(node) if node else None,
                "count": count,
                "failed_tasks": len(failing),
                "retried_nodes": dict(retried),
                "scope": scope_label,
            },
        )

    # ---- L3：错误类型 ----
    error_scope = failing
    if top_node is not None:
        error_scope = [
            item for item in failing if item.first_failed_node == top_node
        ] or failing
    signals: list[str] = []
    for trace in error_scope or scoped:
        signals.extend(_failure_signals(trace))
    if not signals and metric.metric_id is MetricId.AVG_DURATION_MS:
        signals = ["SlowTask"] * max(1, len(failing or scoped))
    if not signals and metric.metric_id is MetricId.AVG_ROUNDS:
        signals = ["RetryHeavy"] * max(1, len(failing or scoped))
    signal_counter = Counter(signals)
    if signal_counter:
        top_signal, top_count = signal_counter.most_common(1)[0]
        family = _family_for(top_signal)
        distribution = [
            {
                "error": signal,
                "count": count,
                "family": _family_for(signal).value,
            }
            for signal, count in signal_counter.most_common()
        ]
        rule_ids = sorted(
            {
                signal.split(":", 1)[1]
                for signal in signal_counter
                if signal.startswith("rule:")
            }
        )
        checks = sorted(
            {
                signal.split(":", 1)[1]
                for signal in signal_counter
                if signal.startswith("gate:")
            }
        )
        l3 = _layer(
            "L3",
            "节点执行层",
            "什么错误类型",
            f"{_error_description(top_signal)}（{top_count}/{sum(signal_counter.values())}），"
            f"归入 {family.value} {FAMILY_TITLES[family]}",
            0.8 if top_count >= 2 else 0.6,
            evidence=[
                f"error:{signal} × {count}" for signal, count in signal_counter.most_common()
            ],
            data={
                "error_type": top_signal,
                "error_label": _error_description(top_signal),
                "family": family.value,
                "family_title": FAMILY_TITLES[family],
                "count": top_count,
                "distribution": distribution,
                "rule_ids": rule_ids,
                "checks": checks,
            },
        )
    else:
        family = ErrorFamily.H_ENGINEERING
        top_signal = "Incomplete"
        l3 = _layer(
            "L3",
            "节点执行层",
            "什么错误类型",
            "没有可判定的错误类型；按要求人工复核该任务",
            0.35,
            data={
                "error_type": None,
                "error_label": None,
                "family": family.value,
                "family_title": FAMILY_TITLES[family],
                "count": 0,
                "distribution": [],
                "rule_ids": [],
                "checks": [],
            },
        )

    # ---- L4：根因候选 + 动作 ----
    candidates = _candidates(family, top_signal)
    selected = candidates[0]
    l4 = _layer(
        "L4",
        "根因要素层",
        "底层诱因",
        f"根因候选 {selected.code.value} {selected.title}（置信度 {selected.confidence:.2f}）："
        f"{selected.rationale}；动作 {selected.action.type} → {selected.action.target}",
        selected.confidence,
        evidence=[
            f"root_cause:{candidate.code.value} {candidate.confidence:.2f}"
            for candidate in candidates
        ],
        data={
            "selected": selected.code.value,
            "candidates": [candidate.model_dump(mode="json") for candidate in candidates],
            "counterfactual": selected.action.verify,
        },
    )

    base.layers = [l1, l2, l3, l4]
    base.root_causes = candidates
    base.conclusion = (
        f"{metric.label} {_fmt(metric, overall)}，基线 {_fmt(metric, metric.baseline)}"
        f"（{_change_text(metric)}）；{l1.conclusion}；{l2.conclusion}；{l3.conclusion}；"
        f"建议动作（{selected.code.value} {selected.title}）：{selected.action.description}"
    )
    return base


def _change_text(metric: MetricValue) -> str:
    if metric.change is None:
        return "无基线"
    return f"{metric.change * 100:+.1f}%"


def _retried_nodes(item: TaskMetrics) -> dict[str, int]:
    """单任务的节点重试次数：attempt=2 记 1 次，attempt=3 记 2 次。"""
    return {
        node: attempts - 1
        for node, attempts in item.node_attempts.items()
        if attempts > 1
    }


__all__ = [
    "AttributionLayer",
    "AttributionReport",
    "FAMILY_TITLES",
    "ROOT_CAUSE_TITLES",
    "RootCauseAction",
    "RootCauseCandidate",
    "attribute",
]
