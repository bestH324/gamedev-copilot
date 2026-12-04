"""枚举单一来源（第 15.3 章 / ADR-73）。

DB 用 text + CHECK，值从这里的 StrEnum 派生，避免"三处定义、三处不一致"。
值一旦发布不可改名，只能新增。
"""

from enum import StrEnum


class TaskState(StrEnum):
    PENDING = "PENDING"
    PLANNED = "PLANNED"
    RUNNING = "RUNNING"
    BLOCKED = "BLOCKED"
    DELIVERED = "DELIVERED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    ESCALATED = "ESCALATED"
    ROLLED_BACK = "ROLLED_BACK"


class NodeStatus(StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    RETRYING = "retrying"
    SUCCEEDED = "succeeded"
    WARNING = "warning"
    FAILED = "failed"
    BLOCKED = "blocked"
    SKIPPED = "skipped"
    ROLLED_BACK = "rolled_back"
    CANCELLED = "cancelled"


class TaskLevel(StrEnum):
    """第 4.2 章三档任务；DDL 里是 CHECK ('L1','L2','L3')。"""

    L1 = "L1"
    L2 = "L2"
    L3 = "L3"


class ProjectEngine(StrEnum):
    """引擎类型；Demo 不接引擎插件，但字段值先固定下来。"""

    UNITY = "unity"
    UE = "ue"
    OTHER = "other"


class EventType(StrEnum):
    """事件类型（第 5.4 章）。落库为 task_events.type 的文本值。"""

    TASK_CREATED = "TaskCreated"
    TASK_CONTEXT_UPDATED = "TaskContextUpdated"
    PLAN_GENERATED = "PlanGenerated"
    NODE_STARTED = "NodeStarted"
    NODE_COMPLETED = "NodeCompleted"
    NODE_FAILED = "NodeFailed"
    CHAIN_RESULT_PROMOTED = "ChainResultPromoted"
    DECISION_RECORDED = "DecisionRecorded"
    HUMAN_GATE_OPENED = "HumanGateOpened"
    HUMAN_GATE_RESOLVED = "HumanGateResolved"
    ROLLBACK_APPLIED = "RollbackApplied"
    TASK_SEALED = "TaskSealed"


class ErrorCode(StrEnum):
    """统一错误信封的错误码（第 15.5.1 章）。"""

    UNAUTHORIZED = "UNAUTHORIZED"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    STATE_CONFLICT = "STATE_CONFLICT"
    PRESET_UNKNOWN = "PRESET_UNKNOWN"
    INDEX_STALE = "INDEX_STALE"
    NO_RESULT = "NO_RESULT"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    RATE_LIMITED = "RATE_LIMITED"
    INTERNAL = "INTERNAL"
