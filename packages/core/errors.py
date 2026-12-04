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


class CommitInputError(Exception):
    """提交前置条件不满足：缺补丁、缺评审、缺门禁，或基线不可用。"""


class CommitNotFound(Exception):
    """任务还没有提交记录或 PR。"""


class CommitBlockedError(Exception):
    """门禁结论为 block：拒绝创建提交，并把阻断项带回调用方。"""

    def __init__(self, message: str, *, blocking: list[str] | None = None) -> None:
        super().__init__(message)
        self.blocking = blocking or []


class CommitHookError(Exception):
    """提交前钩子失败：本次提交整体回滚，不产生 commit。"""

    def __init__(self, message: str, *, failed: list[str] | None = None) -> None:
        super().__init__(message)
        self.failed = failed or []


class NodeNotFound(Exception):
    """节点 id 不在 Demo 的 12 节点目录里。"""

    def __init__(self, node: str) -> None:
        super().__init__(f"未知节点：{node}")
        self.node = node


class NodeActionError(Exception):
    """节点操作被状态机拒绝：执行中、已完成、上游未完成等。"""


class PatchApplyError(Exception):
    """补丁应用不到目标工作区：工作区有未提交改动，或补丁与基线不匹配。"""


class MetricInputError(Exception):
    """指标窗口参数不合法：格式、长度或起止时间矛盾。"""


class GoldenSetError(Exception):
    """Golden Set 缺失、格式不合法或用例不足。"""


class WorkspacePathError(Exception):
    """工作区文件路径不合法：越界、不存在、或不是可预览的文本。"""

