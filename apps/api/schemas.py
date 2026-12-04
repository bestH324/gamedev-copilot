"""接口契约：入参 *Request、出参 *Response（第 15.4 章：extra=forbid）。"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from core.replay import TaskView
from shared.enums import TaskLevel, TaskState


class HealthChecks(BaseModel):
    model_config = ConfigDict(extra="forbid")

    database: Literal["ok", "down"]


class HealthResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "degraded"]
    service: str
    version: str
    env: str
    checks: HealthChecks | None = None
    time: datetime


class VersionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api: str
    app_version: str
    schema_version: str | None = None


class CreateTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    title: str = Field(min_length=1, max_length=200)
    requirement: str = Field(min_length=1, max_length=8000)
    external_ref: str | None = Field(default=None, max_length=200)
    level_hint: TaskLevel | None = None


class TaskResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    project_id: UUID
    title: str
    requirement: str
    level: TaskLevel
    level_source: str
    state: TaskState
    rev: int
    trace_id: str
    external_ref: str | None = None
    context: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    event_count: int

    @classmethod
    def from_view(cls, view: TaskView) -> "TaskResponse":
        return cls(
            id=view.task_id,
            project_id=view.project_id,
            title=view.title,
            requirement=view.requirement,
            level=view.level,
            level_source=view.level_source,
            state=view.state,
            rev=view.rev,
            trace_id=view.trace_id,
            external_ref=view.external_ref,
            context=dict(view.context),
            created_at=view.created_at,
            event_count=view.event_count,
        )


class CommandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Demo 先只开一个命令；第 4 步起扩展 RetryNode / SkipNode / SealTask
    command: Literal["UpdateTaskContext"]
    base_rev: int | None = Field(default=None, ge=0)
    idempotency_key: str | None = Field(default=None, max_length=200)
    payload: dict[str, Any] = Field(default_factory=dict)


class CommandResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accepted: bool
    rev: int
    event_id: UUID
