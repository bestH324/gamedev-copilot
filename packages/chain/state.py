"""链路层公共类型：节点输入状态与节点协议。

`packages/core` 不依赖链路；链路只把结果写回 StateStore（第 15.1 章依赖规则）。
"""

from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from core.codegen import (
    CodeDeliveryPackage,
    ContextBundle,
    GenerationResult,
    NodeProduct,
)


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
    extras: dict[str, object] = field(default_factory=dict)


class CodegenNode(Protocol):
    node_id: str
    title: str

    async def run(self, state: ChainState) -> NodeProduct: ...
