"""接口契约：入参 *Request、出参 *Response（第 15.4 章：extra=forbid）。"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from core.commit import CommitResult
from core.gate import GateResult
from core.pr import PullRequest
from core.replay import TaskView
from core.review import ReviewReport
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


class RetrievalOverrides(BaseModel):
    """第 10.5.3 章 QueryBundle 的入口覆盖项；Demo 只开 query / top_k。"""

    model_config = ConfigDict(extra="allow")

    query: str | None = Field(default=None, max_length=8000)
    top_k: int | None = Field(default=None, ge=1, le=50)


class RetrievalBudget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tokens: int | None = Field(default=None, ge=32, le=100_000)
    deadline_ms: int | None = Field(default=None, ge=1, le=60_000)


class RetrieveRequest(BaseModel):
    """`POST /v1/retrieve` 入参（第 15.5.3 章）；除 task_id 外都可省略。"""

    model_config = ConfigDict(extra="forbid")

    req_id: str | None = Field(default=None, max_length=100)
    task_id: UUID
    node: str = Field(default="N1", min_length=1, max_length=20)
    preset_id: str | None = Field(default="retrieval.codegen.n1", max_length=100)
    preset_version: str | None = Field(default="v1", max_length=20)
    consume_kind: str = Field(default="code_snippet", max_length=50)
    overrides: RetrievalOverrides = Field(default_factory=RetrievalOverrides)
    version_context: dict[str, Any] = Field(default_factory=dict)
    budget: RetrievalBudget = Field(default_factory=RetrievalBudget)
    policy: dict[str, Any] = Field(default_factory=dict)
    auth: dict[str, Any] = Field(default_factory=dict)


class RetrievalFragmentPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str
    path: str | None = None
    symbol: str | None = None
    start_line: int | None = None
    end_line: int | None = None
    priority: Literal["P0", "P1", "P2", "P3"]
    tokens_est: int
    trimmed: bool = False


class RetrievalFragment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frag_id: str
    consume_kind: str
    payload: RetrievalFragmentPayload
    sources: list[str] = Field(default_factory=list)
    score: float
    scope: str = "project"
    trust: str = "code"


class DroppedFragment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frag_id: str
    reason: str
    priority: str | None = None
    symbol: str | None = None
    score: float | None = None
    tokens_est: int | None = None


class RetrieveResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    req_id: str
    frag_set_id: str
    index_ver: str | None = None
    fragments: list[RetrievalFragment] = Field(default_factory=list)
    dropped: list[DroppedFragment] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)
    degraded: bool = False
    degraded_reason: str | None = None
    elapsed_ms: int = 0


class ReviewRunResponse(BaseModel):
    """`POST/GET /v1/tasks/{id}/review`：报告 + 门禁结论（第 7.6 / 9.2 章）。"""

    model_config = ConfigDict(extra="forbid")

    task_id: UUID
    trace_id: str
    rev: int
    report: ReviewReport | None = None
    gate: GateResult | None = None
    skipped: bool = False


class CommitRunResponse(BaseModel):
    """`POST/GET /v1/tasks/{id}/commit`：分支、提交、PR 与任务状态。"""

    model_config = ConfigDict(extra="forbid")

    task_id: UUID
    trace_id: str
    rev: int
    state: TaskState
    branch: str | None = None
    commit: CommitResult | None = None
    pr: PullRequest | None = None
    skipped: bool = False
