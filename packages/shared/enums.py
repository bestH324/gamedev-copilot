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


class ReviewSeverity(StrEnum):
    """评审问题三级（第 7.4.2 章）：severe 阻断，warning 应修，suggestion 建议。"""

    SEVERE = "severe"
    WARNING = "warning"
    SUGGESTION = "suggestion"


class ReviewVerdict(StrEnum):
    """评审结论（第 7.6.2 章）：由规则计算，不由模型决定。"""

    APPROVE = "approve"
    REJECT = "reject"
    CONDITIONAL = "conditional"


class ReviewExecution(StrEnum):
    """评审流程执行状态（第 7.6.1 章），与 verdict 正交。"""

    COMPLETED = "completed"
    FAILED = "failed"
    PARTIAL = "partial"


class FixKind(StrEnum):
    """修复建议类型（第 7.5.1 章）；Demo 只标注，不自动应用。"""

    AUTO_SAFE = "auto_safe"
    AUTO_VERIFIED = "auto_verified"
    GUIDED = "guided"
    MANUAL = "manual"
    BLOCKED = "blocked"


class GateVerdict(StrEnum):
    """门禁结论（第 9.2.6 章）。"""

    PASS = "pass"
    WARN = "warn"
    BLOCK = "block"


class CommitType(StrEnum):
    """提交类型（第 9.1.1 / 9.3.1 章）：分支名与提交首行共用同一枚举。"""

    FEAT = "feat"
    FIX = "fix"
    REFACTOR = "refactor"
    CHORE = "chore"
    PERF = "perf"
    TEST = "test"
    DOCS = "docs"
    BUILD = "build"


class HookStatus(StrEnum):
    """提交前钩子结论（第 9.4.2 章）：skipped 不算通过，也不阻断。"""

    PASS = "pass"
    FIXED = "fixed"
    SKIPPED = "skipped"
    FAILED = "failed"


class MetricId(StrEnum):
    """第十步的四个核心指标（第 16.2 章 / 第 11.3 章）。

    值一旦发布不可改名：`metric_records.metric_id` 与接口字段都用这些值。
    """

    TASK_SUCCESS_RATE = "task.success_rate"
    FIRST_PASS_RATE = "capability.codegen.first_pass_rate"
    AVG_DURATION_MS = "latency.avg_task_ms"
    AVG_ROUNDS = "efficiency.avg_rounds"


class MetricStatus(StrEnum):
    """指标与上周基线的比较结论（第 16.2 章第十步）。

    异常规则只有一条：higher_better 低于基线 10%（或 lower_better 高于 10%）。
    """

    OK = "ok"
    ANOMALY = "anomaly"
    NO_BASELINE = "no_baseline"
    NO_SAMPLE = "no_sample"


class ErrorFamily(StrEnum):
    """错误分类树（第 11.7.4 章 A–H）；Demo 只做可规则判定的映射。"""

    A_RETRIEVAL = "A"
    B_CONTEXT = "B"
    C_GENERATION = "C"
    D_REVIEW = "D"
    E_DEBUG = "E"
    F_COMMIT = "F"
    G_GAME = "G"
    H_ENGINEERING = "H"


class RootCauseCode(StrEnum):
    """根因要素（第 11.7.5 章 K1–K9）。"""

    K1_CONTEXT_MISSING = "K1"
    K2_RETRIEVAL_MISSED = "K2"
    K3_PROMPT_DEFECT = "K3"
    K4_RULE_MISSING = "K4"
    K5_MODEL_LIMIT = "K5"
    K6_TOOL_DEFECT = "K6"
    K7_UNCLEAR_TASK = "K7"
    K8_ENGINEERING = "K8"
    K9_KNOWLEDGE_MISSING = "K9"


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
