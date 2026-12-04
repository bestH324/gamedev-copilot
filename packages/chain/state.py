"""链路层公共类型：节点输入状态与节点协议。

`packages/core` 不依赖链路；链路只把结果写回 StateStore（第 15.1 章依赖规则）。
"""

from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from core.branch import BranchPlan
from core.codegen import (
    CodeDeliveryPackage,
    ContextBundle,
    GenerationResult,
    NodeProduct,
)
from core.commit import CommitResult
from core.commit_message import CommitDraft
from core.delivery import DeliveryReport
from core.gate import GateResult
from core.pr import PullRequest
from core.review import ReviewReport, ReviewScope
from core.review_rules import RuleResult


class NodeInputError(Exception):
    """上游节点产物缺失：属于实现/编排错误，不是模型错误。"""


class NodeOutputError(Exception):
    """模型或工具输出不符合契约。"""


@dataclass
class ChainState:
    """一次代码链路执行的内存态；跨节点只靠它传递产物。"""

    task_id: UUID
    task_no: str
    trace_id: str
    title: str
    requirement: str
    project_id: UUID | None = None
    context: ContextBundle | None = None
    generation: GenerationResult | None = None
    patch: str | None = None
    delivery: CodeDeliveryPackage | None = None
    # 第七步：评审链路在同一个任务态上传递中间产物
    review_scope: ReviewScope | None = None
    rule_result: RuleResult | None = None
    review: ReviewReport | None = None
    gate: GateResult | None = None
    # 第八步：提交链路在同一个任务态上传递分支、消息、提交与 PR
    branch_plan: BranchPlan | None = None
    commit_draft: CommitDraft | None = None
    commit: CommitResult | None = None
    pr: PullRequest | None = None
    delivery_report: DeliveryReport | None = None
    extras: dict[str, object] = field(default_factory=dict)


class CodegenNode(Protocol):
    node_id: str
    title: str

    async def run(self, state: ChainState) -> NodeProduct: ...
