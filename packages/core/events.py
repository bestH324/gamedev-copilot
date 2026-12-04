"""事件 payload 模型：写入前校验，保证事件是结构化事实而非自由文本。

第四步新增节点生命周期与规划事件；字段按第 5.4 章与第 6 章节点产物口径，
`chain_id` / `node_id` / `attempt` 仍在事件列上，payload 里保留可读副本。
"""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from core.artifacts import ArtifactRef
from shared.enums import EventType, NodeStatus, TaskLevel


class TaskCreatedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    task_no: str
    title: str
    requirement: str
    level: TaskLevel
    level_source: str
    external_ref: str | None = None


class TaskContextUpdatedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patch: dict[str, Any]


class PlanGeneratedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nodes: list[str] = Field(min_length=1)
    chain_id: str | None = None


class NodeStartedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node: str = Field(min_length=1)
    title: str = ""


class NodeCompletedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node: str = Field(min_length=1)
    status: NodeStatus = NodeStatus.SUCCEEDED
    summary: str = Field(max_length=2000)
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    facts: dict[str, Any] = Field(default_factory=dict)
    metrics: dict[str, Any] = Field(default_factory=dict)
    reuse_hint: str | None = None


class NodeFailedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node: str = Field(min_length=1)
    error_class: str
    message: str = Field(max_length=2000)
    retryable: bool = True


class ChainResultPromotedPayload(BaseModel):
    """提交链路上浮（第 5.4 章 / 9.7.5 章）：PR 已建，任务转 DELIVERED。"""

    model_config = ConfigDict(extra="forbid")

    chain_id: str
    stage: str
    branch: str
    commit_sha: str
    trace_id: str
    pr_id: str
    pr_ref: str | None = None


_PAYLOAD_MODELS: dict[EventType, type[BaseModel]] = {
    EventType.TASK_CREATED: TaskCreatedPayload,
    EventType.TASK_CONTEXT_UPDATED: TaskContextUpdatedPayload,
    EventType.PLAN_GENERATED: PlanGeneratedPayload,
    EventType.NODE_STARTED: NodeStartedPayload,
    EventType.NODE_COMPLETED: NodeCompletedPayload,
    EventType.NODE_FAILED: NodeFailedPayload,
    EventType.CHAIN_RESULT_PROMOTED: ChainResultPromotedPayload,
}


def validate_event_payload(event_type: EventType, payload: dict[str, Any]) -> dict[str, Any]:
    """有 schema 的事件先校验；没有的（Demo 阶段）原样落库。"""
    model = _PAYLOAD_MODELS.get(event_type)
    if model is None:
        return payload
    return model.model_validate(payload).model_dump(mode="json")
