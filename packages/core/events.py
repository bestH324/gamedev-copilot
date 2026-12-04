"""事件 payload 模型：写入前校验，保证事件是结构化事实而非自由文本。"""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from shared.enums import EventType, TaskLevel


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


_PAYLOAD_MODELS: dict[EventType, type[BaseModel]] = {
    EventType.TASK_CREATED: TaskCreatedPayload,
    EventType.TASK_CONTEXT_UPDATED: TaskContextUpdatedPayload,
}


def validate_event_payload(event_type: EventType, payload: dict[str, Any]) -> dict[str, Any]:
    """有 schema 的事件先校验；没有的（Demo 阶段）原样落库。"""
    model = _PAYLOAD_MODELS.get(event_type)
    if model is None:
        return payload
    return model.model_validate(payload).model_dump(mode="json")
