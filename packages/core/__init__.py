"""核心层：任务模型、状态机、事件、StateStore（第 5 章）。"""

from core.db import Base, dispose_engine, get_engine, get_session, get_session_factory
from core.errors import ProjectNotFound, RevisionConflict, TaskNotFound
from core.models import Project, Task, TaskEvent
from core.replay import EventView, TaskView
from core.statestore import AppendResult, CreateResult, StateStore
from core.tasks import TaskSpec

__all__ = [
    "AppendResult",
    "Base",
    "CreateResult",
    "EventView",
    "Project",
    "ProjectNotFound",
    "RevisionConflict",
    "StateStore",
    "Task",
    "TaskEvent",
    "TaskNotFound",
    "TaskSpec",
    "TaskView",
    "dispose_engine",
    "get_engine",
    "get_session",
    "get_session_factory",
]
