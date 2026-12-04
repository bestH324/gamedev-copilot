"""接口契约：入参 *Request、出参 *Response（第 15.4 章：extra=forbid）。"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from core.commit import CommitResult
from core.delivery import DeliveryReport
from core.gate import GateResult
from core.metrics import MetricRecordView
from core.nodeview import EfficiencySummary, NodeCard
from core.pr import PullRequest
from core.replay import EventView, TaskView
from core.review import ReviewReport
from core.statestore import ProjectView, TaskSummaryView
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

    # 第九步起界面用 RetryNode / SkipNode；UpdateTaskContext 保留原有语义
    command: Literal["UpdateTaskContext", "RetryNode", "SkipNode"]
    base_rev: int | None = Field(default=None, ge=0)
    idempotency_key: str | None = Field(default=None, max_length=200)
    payload: dict[str, Any] = Field(default_factory=dict)


class RetryNodePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node: str = Field(min_length=1, max_length=10)


class SkipNodePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # 跳过必须有理由（第 12.15.6 章）
    node: str = Field(min_length=1, max_length=10)
    reason: str = Field(min_length=1, max_length=500)


class CommandResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accepted: bool
    rev: int
    # 单事件命令返回该事件；重试会写多条事件，此时为 None
    event_id: UUID | None = None
    summary: str | None = None
    state: TaskState | None = None


class ProjectItem(BaseModel):
    """项目（工作空间）：Demo 只有 `key=demo` 一个。"""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    key: str
    name: str
    engine: str
    engine_version: str | None = None
    current_version: str | None = None

    @classmethod
    def from_view(cls, view: ProjectView) -> "ProjectItem":
        return cls(
            id=view.project_id,
            key=view.key,
            name=view.name,
            engine=view.engine,
            engine_version=view.engine_version,
            current_version=view.current_version,
        )


class ProjectListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ProjectItem] = Field(default_factory=list)


class TaskSummary(BaseModel):
    """左栏任务列表项（第 12.4 章）：标题 / TraceID / 状态 / 级别。"""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    project_id: UUID
    task_no: str
    title: str
    level: TaskLevel
    state: TaskState
    rev: int
    trace_id: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_view(cls, view: TaskSummaryView) -> "TaskSummary":
        return cls(
            id=view.task_id,
            project_id=view.project_id,
            task_no=view.task_no,
            title=view.title,
            level=view.level,
            state=view.state,
            rev=view.rev,
            trace_id=view.trace_id,
            created_at=view.created_at,
            updated_at=view.updated_at,
        )


class TaskListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[TaskSummary] = Field(default_factory=list)
    total: int = 0
    limit: int = 20
    offset: int = 0


class TaskEventItem(BaseModel):
    """事件流一项：时间线与日志 Tab 共用（第 12.15.5 章）。"""

    model_config = ConfigDict(extra="forbid")

    event_id: UUID
    rev: int
    type: str
    chain_id: str | None = None
    node_id: str | None = None
    attempt: int | None = None
    actor: str
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime

    @classmethod
    def from_event(cls, event: EventView) -> "TaskEventItem":
        return cls(
            event_id=event.event_id,
            rev=event.rev,
            type=event.type,
            chain_id=event.chain_id,
            node_id=event.node_id,
            attempt=event.attempt,
            actor=event.actor,
            payload=dict(event.payload),
            created_at=event.created_at,
        )


class TaskEventsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: UUID
    rev: int
    items: list[TaskEventItem] = Field(default_factory=list)


class NodeListResponse(BaseModel):
    """中栏节点时间线：12 个节点卡，含状态/耗时/token/证据数。"""

    model_config = ConfigDict(extra="forbid")

    task_id: UUID
    rev: int
    items: list[NodeCard] = Field(default_factory=list)


class ChainNodeRun(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node: str
    title: str
    status: str
    attempts: int
    duration_ms: int
    summary: str


class RunResponse(BaseModel):
    """`POST /v1/tasks/{id}/run`：跑 N1/N2/N6 的结果。"""

    model_config = ConfigDict(extra="forbid")

    task_id: UUID
    trace_id: str
    state: TaskState
    rev: int
    nodes: list[ChainNodeRun] = Field(default_factory=list)
    skipped: bool = False
    stopped_at: str | None = None
    patch_ref: str | None = None


class DeliveryResponse(BaseModel):
    """交付页：交付报告 + 效能数（第九步）；后续由第 10 章指标替换。"""

    model_config = ConfigDict(extra="forbid")

    task_id: UUID
    trace_id: str
    state: TaskState
    branch: str | None = None
    commit: CommitResult | None = None
    pr: PullRequest | None = None
    report: DeliveryReport | None = None
    markdown: str | None = None
    efficiency: EfficiencySummary = Field(default_factory=EfficiencySummary)


class PatchApplyResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    applied: bool
    already_applied: bool
    files: list[str] = Field(default_factory=list)
    rev: int
    event_id: UUID | None = None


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


class RecordMetricWindowRequest(BaseModel):
    """`POST /v1/metrics/windows`：把某个窗口的四个数写进 `metric_records`。

    只允许两种入参组合：`window`（如 `7d`，以 `end` 或当前时间为终点），
    或显式 `start` + `end`（用于补录历史窗口）；只给一端会被拒绝。
    """

    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    window: str = Field(default="7d", pattern=r"^\d+[dh]$", max_length=8)
    start: datetime | None = None
    end: datetime | None = None


class MetricWindowResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    window_start: datetime
    window_end: datetime
    recorded: int
    items: list[MetricRecordView] = Field(default_factory=list)


class MetricRecordsResponse(BaseModel):
    """`GET /v1/metrics/records`：按窗口查询已落库的指标记录。"""

    model_config = ConfigDict(extra="forbid")

    items: list[MetricRecordView] = Field(default_factory=list)
    total: int = 0
    limit: int = 200


class WorkspaceFileItem(BaseModel):
    """工作区里的一个文件：磁盘事实 + 索引状态（第十二章左栏）。"""

    model_config = ConfigDict(extra="forbid")

    path: str
    size_bytes: int
    lang: str | None = None
    indexed: bool = False
    symbols: int = 0


class WorkspaceTreeResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    root: str
    total: int
    index_available: bool = True
    items: list[WorkspaceFileItem] = Field(default_factory=list)


class WorkspaceFileContent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    lang: str | None = None
    size_bytes: int
    truncated: bool = False
    text: str
