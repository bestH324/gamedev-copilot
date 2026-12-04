"""任务领域对象与 TraceID 规则（第 5 章 / 第 9.7.4 章）。

TraceID 格式：GDC-{task}-{short_hash}，例 GDC-TASK-1234-A1B2C3D。
Demo 的任务号由 uuid 派生；short_hash 取需求内容摘要，创建后不再变
（提交阶段只把它写进 commit/PR，不重新生成，否则无法串联）。
"""

import hashlib
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from shared.enums import TaskLevel


class TaskSpec(BaseModel):
    """创建任务的领域输入（第 15.4.2 章）。"""

    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    title: str = Field(min_length=1, max_length=200)
    requirement: str = Field(min_length=1, max_length=8000)
    external_ref: str | None = Field(default=None, max_length=200)
    level_hint: TaskLevel | None = None


def make_task_no(task_id: UUID) -> str:
    """供人读的任务号，只出现在 idempotency_key / trace_id 里（ADR-90）。"""
    return f"TASK-{task_id.hex[:8].upper()}"


def make_trace_id(task_no: str, requirement: str) -> str:
    short_hash = hashlib.sha256(requirement.encode("utf-8")).hexdigest()[:7]
    return f"GDC-{task_no}-{short_hash}"


def make_idempotency_key(trace_id: str, event_type: str, rev: int) -> str:
    """默认幂等键：同一任务同一事件同一 rev 只可能写一次。"""
    return f"{trace_id}:{event_type}:r{rev}"


def resolve_level(spec: TaskSpec) -> tuple[TaskLevel, str]:
    """临时判级：Demo 的规则直定级在 Manager 落地前先给确定性默认值。

    第 4.2 章的 fixed/infer 规则属于 Manager 范围，Step 4 之后替换。
    """
    if spec.level_hint is not None:
        return spec.level_hint, "hint:manual"
    return TaskLevel.L2, "rule:default_l2"
