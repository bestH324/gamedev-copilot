from sqlalchemy import CheckConstraint

from core.models import Task
from shared.enums import NodeStatus, ProjectEngine, TaskLevel, TaskState


def test_task_state_values_match_design() -> None:
    assert [state.value for state in TaskState] == [
        "PENDING",
        "PLANNED",
        "RUNNING",
        "BLOCKED",
        "DELIVERED",
        "SUCCEEDED",
        "FAILED",
        "ESCALATED",
        "ROLLED_BACK",
    ]


def test_node_status_values_match_design() -> None:
    assert [status.value for status in NodeStatus] == [
        "pending",
        "queued",
        "running",
        "retrying",
        "succeeded",
        "warning",
        "failed",
        "blocked",
        "skipped",
        "rolled_back",
        "cancelled",
    ]


def test_task_level_and_engine_values_match_ddl() -> None:
    assert [level.value for level in TaskLevel] == ["L1", "L2", "L3"]
    assert [engine.value for engine in ProjectEngine] == ["unity", "ue", "other"]


def test_enums_are_string_compatible() -> None:
    assert TaskState.PENDING == "PENDING"
    assert NodeStatus.SUCCEEDED == "succeeded"


def _check_sqltext_for(column: str) -> str:
    """取 tasks 表上某列的 CHECK 表达式。"""
    for constraint in Task.__table__.constraints:
        if not isinstance(constraint, CheckConstraint):
            continue
        sqltext = str(constraint.sqltext)
        if sqltext.startswith(f"{column} IN"):
            return sqltext
    raise AssertionError(f"tasks.{column} 缺少 CHECK 约束")


def test_task_state_check_covers_every_enum_value() -> None:
    """DB 的 CHECK 必须由枚举派生，不能是手抄的一份字面量。"""
    sqltext = _check_sqltext_for("state")
    for state in TaskState:
        assert f"'{state.value}'" in sqltext


def test_task_level_check_covers_every_enum_value() -> None:
    sqltext = _check_sqltext_for("level")
    for level in TaskLevel:
        assert f"'{level.value}'" in sqltext
