"""核心层：任务模型、状态机、事件、回滚（第 5 章）。

本步落地三张表（projects / tasks / task_events）；StateStore 与状态机在下一步。
"""

from core.db import Base, dispose_engine, get_engine, get_session, get_session_factory
from core.models import Project, Task, TaskEvent

__all__ = [
    "Base",
    "Project",
    "Task",
    "TaskEvent",
    "dispose_engine",
    "get_engine",
    "get_session",
    "get_session_factory",
]
