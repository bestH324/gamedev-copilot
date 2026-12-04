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
