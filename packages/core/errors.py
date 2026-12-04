"""领域错误：不依赖 HTTP，由 API 层翻译成统一错误信封。"""

from uuid import UUID


class TaskNotFound(Exception):
    def __init__(self, task_id: UUID) -> None:
        super().__init__(f"任务 {task_id} 不存在")
        self.task_id = task_id


class ProjectNotFound(Exception):
    def __init__(self, project_id: UUID) -> None:
        super().__init__(f"项目 {project_id} 不存在")
        self.project_id = project_id


class RevisionConflict(Exception):
    """乐观锁冲突：写入期望的 base_rev 与当前 rev 不一致。"""

    def __init__(
        self,
        task_id: UUID,
        expected: int,
        current: int,
        trace_id: str | None = None,
    ) -> None:
        super().__init__(f"base_rev {expected} 与当前 {current} 不一致")
        self.task_id = task_id
        self.expected = expected
        self.current = current
        self.trace_id = trace_id


class ReviewInputError(Exception):
    """任务还没有可评审的补丁，或补丁无法解析。"""


class ReviewNotFound(Exception):
    """任务还没有评审报告。"""
