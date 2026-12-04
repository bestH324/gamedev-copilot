"""代码链路领域模型（第 6 章）：上下文包、生成结果、交付包。

只放数据结构与纯函数，不放节点流程；节点在 `packages/chain`。
字段口径对齐第 6.1.3 / 6.2.3 / 6.6.1 章，Demo 先落其中必需的部分。
"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from core.artifacts import ArtifactRef
from shared.enums import NodeStatus

Priority = Literal["P0", "P1", "P2", "P3"]


class ContextFragment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frag_id: str
    priority: Priority
    kind: str
    source: str
    content: str
    tokens_est: int = 0
    # 第六步：检索来源与分数，节点详情据此回答"为什么用这段"
    score: float = 0.0
    sources: list[str] = Field(default_factory=list)
    symbol: str | None = None
    path: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    # P1 预算不足时只保留引用，不硬删（第 10.3.4 章）
    trimmed: bool = False


class StructuredInstruction(BaseModel):
    """需求不能直接当指令：目标/约束/验收/引用编号分开写（第 6.1.3 章）。"""

    model_config = ConfigDict(extra="forbid")

    goal: str
    target: dict[str, Any]
    constraints: list[str] = Field(default_factory=list)
    acceptance: list[str] = Field(default_factory=list)
    refs: list[str] = Field(default_factory=list)


class ContextBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: UUID
    goal: str
    instruction: StructuredInstruction
    fragments: list[ContextFragment] = Field(default_factory=list)
    budget_tokens: int = 8000
    used_tokens: int = 0
    dropped: list[dict[str, Any]] = Field(default_factory=list)
    # 引用化 / P0 溢出等"没有硬删但已降级"的记录
    degraded: list[dict[str, Any]] = Field(default_factory=list)
    truncated: bool = False
    index_ver: str | None = None
    retrieval: dict[str, Any] = Field(default_factory=dict)

    def prompt(self) -> str:
        """把结构化指令与片段拼成模型输入；预算裁剪在 N1 装配时已完成。"""
        parts = [
            f"## 目标\n{self.instruction.goal}",
            "## 约束\n" + "\n".join(f"- {item}" for item in self.instruction.constraints),
            "## 验收\n" + "\n".join(f"- {item}" for item in self.instruction.acceptance),
            "## 上下文",
        ]
        for fragment in self.fragments:
            parts.append(
                f"[{fragment.frag_id}] ({fragment.priority} {fragment.kind}) "
                f"来源: {fragment.source}\n{fragment.content}"
            )
        return "\n\n".join(parts)


class SymbolContract(BaseModel):
    """符号契约（第 6.2.2 章）：N3/N4/N5 都以它为基准。"""

    model_config = ConfigDict(extra="forbid")

    symbol: str
    kind: str
    signature: str
    visibility: str = "public"
    depends_on: list[str] = Field(default_factory=list)
    invariants: list[str] = Field(default_factory=list)
    callers: list[str] = Field(default_factory=list)
    changed: bool = True


class GenerationResult(BaseModel):
    """N2 的固定输出形态；`assumptions` 必填（第 6.2.3 章）。"""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1, max_length=2000)
    patch: str = Field(min_length=1)
    symbol_contract: SymbolContract
    refs_used: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class DeliveryPatchInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: str
    files: int
    additions: int
    deletions: int


class CodeDeliveryPackage(BaseModel):
    """N6 交付包（第 6.6.1 章精简版）：只带引用与摘要。"""

    model_config = ConfigDict(extra="forbid")

    package_id: str
    task_id: UUID
    trace_id: str
    patch: DeliveryPatchInfo
    files: list[str] = Field(default_factory=list)
    symbol_contract: SymbolContract
    assumptions: list[str] = Field(default_factory=list)
    reuse_hint: str
    created_at: datetime


class NodeProduct(BaseModel):
    """节点产出摘要；执行器把它写进 NodeCompleted 事件。

    `status` 默认 succeeded；G2 门禁阻断时用 blocked，告警时用 warning，
    这样节点时间线不必读 facts 就能看出"这一步拦住了"。
    """

    model_config = ConfigDict(extra="forbid")

    node: str
    summary: str = Field(max_length=2000)
    status: NodeStatus = NodeStatus.SUCCEEDED
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    facts: dict[str, Any] = Field(default_factory=dict)
    metrics: dict[str, Any] = Field(default_factory=dict)
    reuse_hint: str | None = None
