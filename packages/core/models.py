"""任务域三张表：projects / tasks / task_events（第 15.2.3 章）。

约定：
- 主键 uuid + gen_random_uuid()，时间 timestamptz + now()
- 枚举列用 text + CHECK（值来自 shared.enums，不建 PG enum 类型）
- 事件表是唯一事实源：rev 单调、idempotency_key 唯一、base_rev 乐观锁
- Demo 单用户，teams 表不建；projects.team_id 先留字段不建外键（ADR-88）
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from core.db import Base
from shared.enums import MetricId, ProjectEngine, TaskLevel, TaskState


def _check_in(column: str, values: tuple[str, ...]) -> str:
    """把枚举值渲染成 CHECK 表达式，保证 DB 与 Python 同源。"""
    allowed = ", ".join(f"'{value}'" for value in values)
    return f"{column} IN ({allowed})"


_PROJECT_ENGINES = tuple(engine.value for engine in ProjectEngine)
_TASK_LEVELS = tuple(level.value for level in TaskLevel)
_TASK_STATES = tuple(state.value for state in TaskState)
# 第十步：指标记录（第 16.2 章）。source 区分"从事件算"与"种子基线"。
_METRIC_IDS = tuple(metric.value for metric in MetricId)
_METRIC_SOURCES = ("events", "seed")


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (
        CheckConstraint(_check_in("engine", _PROJECT_ENGINES), name="engine"),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    # Demo 不建 teams 表，字段先预留
    team_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True)
    engine: Mapped[str] = mapped_column(Text, nullable=False)
    engine_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    current_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint(_check_in("level", _TASK_LEVELS), name="level"),
        CheckConstraint(_check_in("state", _TASK_STATES), name="state"),
        Index("idx_tasks_project_state", "project_id", "state"),
        Index("idx_tasks_created_at", text("created_at DESC")),
        Index("idx_tasks_trace", "trace_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    project_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("projects.id"), nullable=False
    )
    external_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    requirement: Mapped[str] = mapped_column(Text, nullable=False)
    # 级别：L1/L2/L3；level_source 记录 rule:xxx / llm:fallback（第 4.2 章）
    level: Mapped[str] = mapped_column(Text, nullable=False)
    level_source: Mapped[str] = mapped_column(Text, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    repo_sha: Mapped[str | None] = mapped_column(Text, nullable=True)
    branch: Mapped[str | None] = mapped_column(Text, nullable=True)
    engine_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    trace_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    rev: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("1")
    )
    created_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class TaskEvent(Base):
    """事件日志：唯一事实源（第 5.2 章），只追加不修改。"""

    __tablename__ = "task_events"
    __table_args__ = (
        UniqueConstraint("task_id", "rev", name="uq_events_task_rev"),
        UniqueConstraint("idempotency_key", name="uq_events_idem"),
        Index("idx_events_task_time", "task_id", "created_at"),
        Index("idx_events_type_time", "type", text("created_at DESC")),
    )

    event_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    task_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("tasks.id"), nullable=False
    )
    # 任务内单调递增；base_rev 是写入前期望的 rev（乐观锁）
    rev: Mapped[int] = mapped_column(BigInteger, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    chain_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    node_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempt: Mapped[int | None] = mapped_column(Integer, nullable=True)
    base_rev: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    trace_id: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class CodeFile(Base):
    """代码索引：文件与 sha（第 15.2.3 章 `code_files`）。

    Demo 只索引目标语言一种（C#），`sha` 用于判断索引是否过期；
    重索引按项目整体替换，不做增量（第 16.1 章"实现可以糙"）。
    """

    __tablename__ = "code_files"
    __table_args__ = (
        UniqueConstraint("project_id", "path", name="uq_code_files_project_path"),
        Index("idx_code_files_project", "project_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    project_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    path: Mapped[str] = mapped_column(Text, nullable=False)
    lang: Mapped[str] = mapped_column(Text, nullable=False)
    sha: Mapped[str] = mapped_column(Text, nullable=False)
    is_generated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class CodeSymbol(Base):
    """代码索引：符号表（第 15.2.3 章 `code_symbols`）。

    `fqn` 是 `命名空间.类.成员` 全限定名，N1 装配与 N2 的 symbol_contract
    都以它对齐；`start_line` / `end_line` 为 1-based，用于回读片段正文。
    """

    __tablename__ = "code_symbols"
    __table_args__ = (
        Index(
            "idx_symbols_fqn",
            "fqn",
            postgresql_ops={"fqn": "text_pattern_ops"},
        ),
        Index("idx_symbols_file", "file_id"),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    file_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("code_files.id", ondelete="CASCADE"),
        nullable=False,
    )
    fqn: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    signature: Mapped[str | None] = mapped_column(Text, nullable=True)
    docstring: Mapped[str | None] = mapped_column(Text, nullable=True)
    modifiers: Mapped[list[str] | None] = mapped_column(ARRAY(Text), nullable=True)
    start_line: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_line: Mapped[int | None] = mapped_column(Integer, nullable=True)


class MetricRecord(Base):
    """指标窗口记录（第 16.2 章第十步 / 第 11.6 章 `MetricRecord`）。

    一个窗口 × 一个指标一行；`(project_id, metric_id, window_start, window_end)`
    唯一，重复记录是 upsert 而不是追加。指标一律从事件派生，`source` 只说明
    这一行是"从事件现算"还是"种子基线"，不允许手填数值。
    """

    __tablename__ = "metric_records"
    __table_args__ = (
        CheckConstraint(_check_in("metric_id", _METRIC_IDS), name="metric_id"),
        CheckConstraint(_check_in("source", _METRIC_SOURCES), name="source"),
        UniqueConstraint(
            "project_id",
            "metric_id",
            "window_start",
            "window_end",
            name="uq_metric_records_window",
        ),
        Index(
            "idx_metric_records_project_window",
            "project_id",
            text("window_end DESC"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    project_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    metric_id: Mapped[str] = mapped_column(Text, nullable=False)
    window_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    window_end: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    value: Mapped[float] = mapped_column(Float, nullable=False)
    unit: Mapped[str] = mapped_column(Text, nullable=False)
    sample_size: Mapped[int] = mapped_column(Integer, nullable=False)
    source: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=text("'events'")
    )
    dimensions: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
