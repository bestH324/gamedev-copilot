"""第十步演示数据：上周基线 + 本周一次成功 + 本周一次失败。

为什么单独一个脚本：`scripts/seed.py` 负责"能跑起来"的最小种子，这里造的是
"指标与归因"的演示样本（第 16.2 章第十步"造一个异常"）。两者都幂等，可以重复
执行，不会产生重复任务。

数据口径：
- 上周（[now-14d, now-7d)）：2 个已交付任务 → 成功率 100%、首轮通过率 100%；
- 本周：1 个 L1 已交付 + 1 个 L2 在 N2 失败（ModelSchemaError）
  → 成功率 50%、异常集中在 L2、首个失败节点 N2、错误族 C、根因 K3。
- 最后把上周窗口写进 `metric_records`，演示"写入 + 按窗口查询"。

用法：python scripts/seed_metrics.py [--project-key demo]
"""

import argparse
import asyncio
import sys
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from core.db import dispose_engine
from core.events import validate_event_payload
from core.metric_store import MetricStore
from core.metrics import parse_window, previous_window
from core.models import Project, Task, TaskEvent
from shared.enums import EventType, TaskLevel, TaskState
from shared.settings import get_settings

DEFAULT_PROJECT_KEY = "demo"
_SEED_NAMESPACE = "gdc:seed:metrics"


def _task_id(key: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"{_SEED_NAMESPACE}:{key}")


def _task_no(task_id: UUID) -> str:
    return f"TASK-{task_id.hex[:8].upper()}"


def _event(
    task: Task,
    rev: int,
    event_type: EventType,
    payload: dict[str, object],
    created_at: datetime,
    *,
    chain_id: str | None = None,
    node_id: str | None = None,
    attempt: int | None = None,
    actor: str = "manager",
) -> TaskEvent:
    return TaskEvent(
        task_id=task.id,
        rev=rev,
        type=event_type.value,
        chain_id=chain_id,
        node_id=node_id,
        attempt=attempt,
        base_rev=rev - 1,
        idempotency_key=f"seed-metrics:{task.trace_id}:{rev}",
        payload=validate_event_payload(event_type, dict(payload)),
        actor=actor,
        trace_id=task.trace_id,
        created_at=created_at,
    )


class _Stream:
    """按 rev 顺序攒事件，最后回填 task.rev。"""

    def __init__(self, task: Task, created_at: datetime) -> None:
        self.task = task
        self.created_at = created_at
        self.events: list[TaskEvent] = []
        self.clock = created_at

    def next(self, seconds: int = 20) -> datetime:
        self.clock += timedelta(seconds=seconds)
        return self.clock

    def add(
        self,
        event_type: EventType,
        payload: dict[str, object],
        *,
        at: datetime | None = None,
        chain_id: str | None = None,
        node_id: str | None = None,
        attempt: int | None = None,
        actor: str = "manager",
    ) -> None:
        self.events.append(
            _event(
                self.task,
                len(self.events) + 1,
                event_type,
                payload,
                at or self.next(),
                chain_id=chain_id,
                node_id=node_id,
                attempt=attempt,
                actor=actor,
            )
        )

    def finish(self, state: TaskState) -> list[TaskEvent]:
        self.task.rev = len(self.events)
        self.task.state = state.value
        self.task.updated_at = self.events[-1].created_at
        return self.events


def _created_payload(task: Task, project_id: UUID) -> dict[str, object]:
    return {
        "project_id": str(project_id),
        "task_no": _task_no(task.id),
        "title": task.title,
        "requirement": task.requirement,
        "level": task.level,
        "level_source": task.level_source,
        "external_ref": None,
    }


def _make_task(
    project_id: UUID,
    *,
    key: str,
    title: str,
    requirement: str,
    level: TaskLevel,
    created_at: datetime,
) -> Task:
    task_id = _task_id(key)
    return Task(
        id=task_id,
        project_id=project_id,
        title=title,
        requirement=requirement,
        level=level.value,
        level_source="rule:seed_metrics",
        state=TaskState.PENDING.value,
        trace_id=f"GDC-SEED-METRICS-{key.upper()}",
        rev=1,
        created_by="seed",
        created_at=created_at,
        updated_at=created_at,
    )


def _node(
    stream: _Stream,
    node_id: str,
    title: str,
    *,
    chain_id: str,
    attempt: int = 1,
    facts: dict[str, object] | None = None,
    metrics: dict[str, object] | None = None,
    summary: str | None = None,
) -> None:
    stream.add(
        EventType.NODE_STARTED,
        {"node": node_id, "title": title},
        chain_id=chain_id,
        node_id=node_id,
        attempt=attempt,
        actor=f"node.{node_id}",
    )
    stream.add(
        EventType.NODE_COMPLETED,
        {
            "node": node_id,
            "status": "succeeded",
            "summary": summary or f"{node_id} {title} 完成（种子数据）",
            "artifacts": [],
            "evidence": ["seed://metrics-demo"],
            "facts": facts or {},
            "metrics": metrics or {"duration_ms": 2000},
            "reuse_hint": None,
        },
        chain_id=chain_id,
        node_id=node_id,
        attempt=attempt,
        actor=f"node.{node_id}",
    )


def _delivered_stream(task: Task, *, branch: str, commit_sha: str) -> _Stream:
    stream = _Stream(task, task.created_at)
    chain = "chain.codegen"
    stream.add(EventType.TASK_CREATED, _created_payload(task, task.project_id))
    stream.add(
        EventType.PLAN_GENERATED,
        {"chain_id": chain, "nodes": ["N1", "N2", "N6"]},
        chain_id=chain,
    )
    _node(
        stream,
        "N1",
        "上下文装配与指令化",
        chain_id=chain,
        facts={"used": 4, "dropped": 1},
        metrics={"duration_ms": 1800, "tokens_est": 120},
    )
    _node(
        stream,
        "N2",
        "定向生成",
        chain_id=chain,
        facts={"model": "mock"},
        metrics={"duration_ms": 4200, "tokens_in": 900, "tokens_out": 320},
    )
    _node(
        stream,
        "N6",
        "交付封装",
        chain_id=chain,
        facts={"files": 1, "additions": 2, "deletions": 1},
        metrics={"duration_ms": 900},
    )
    _node(
        stream,
        "R6",
        "评审报告",
        chain_id="chain.review",
        facts={
            "verdict": "approve",
            "stats": {"severe": 0, "warning": 0, "suggestion": 0},
            "review_hash": "seedreview0",
        },
        metrics={"severe": 0, "warning": 0},
        summary="评审结论 approve：0 个问题",
    )
    _node(
        stream,
        "G2",
        "增量质量门禁",
        chain_id="chain.commit",
        facts={
            "verdict": "pass",
            "checks": {},
            "blocking_issues": [],
            "review_hash": "seedreview0",
            "current_hash": "seedreview0",
        },
        metrics={"blocking": 0},
        summary="门禁 pass：五项检查全绿",
    )
    stream.add(
        EventType.CHAIN_RESULT_PROMOTED,
        {
            "chain_id": "chain.commit",
            "stage": "delivered",
            "branch": branch,
            "commit_sha": commit_sha,
            "trace_id": task.trace_id,
            "pr_id": f"pr_seed_{task.id.hex[:8]}",
            "pr_ref": None,
        },
        chain_id="chain.commit",
        actor="manager",
    )
    return stream


def _failed_stream(task: Task) -> _Stream:
    stream = _Stream(task, task.created_at)
    chain = "chain.codegen"
    stream.add(EventType.TASK_CREATED, _created_payload(task, task.project_id))
    stream.add(
        EventType.PLAN_GENERATED,
        {"chain_id": chain, "nodes": ["N1", "N2", "N6"]},
        chain_id=chain,
    )
    _node(
        stream,
        "N1",
        "上下文装配与指令化",
        chain_id=chain,
        facts={"used": 3, "dropped": 2},
        metrics={"duration_ms": 1600, "tokens_est": 96},
    )
    stream.add(
        EventType.NODE_STARTED,
        {"node": "N2", "title": "定向生成"},
        chain_id=chain,
        node_id="N2",
        attempt=1,
        actor="node.N2",
    )
    stream.add(
        EventType.NODE_FAILED,
        {
            "node": "N2",
            "error_class": "ModelSchemaError",
            "message": "模型输出不符合 JSON Schema：缺少 symbol_contract",
            "retryable": False,
        },
        chain_id=chain,
        node_id="N2",
        attempt=1,
        actor="node.N2",
    )
    return stream


def _insert_if_missing(
    session: Session,
    project_id: UUID,
    *,
    key: str,
    title: str,
    requirement: str,
    level: TaskLevel,
    created_at: datetime,
    delivered: bool,
) -> bool:
    task = _make_task(
        project_id,
        key=key,
        title=title,
        requirement=requirement,
        level=level,
        created_at=created_at,
    )
    existing = session.scalar(select(Task).where(Task.trace_id == task.trace_id))
    if existing is not None:
        return False
    session.add(task)
    session.flush()
    if delivered:
        stream = _delivered_stream(
            task,
            branch=f"feat/seed-metrics-{key}",
            commit_sha=(key.encode().hex() + "0" * 40)[:40],
        )
        state = TaskState.DELIVERED
    else:
        stream = _failed_stream(task)
        state = TaskState.FAILED
    session.add_all(stream.finish(state))
    return True


def seed_metrics_demo(project_id: UUID, *, now: datetime | None = None) -> tuple[int, int]:
    """写入演示样本；返回 (新增数, 跳过数)。"""
    now = now or datetime.now(UTC)
    created = 0
    skipped = 0
    engine = create_engine(get_settings().pg_dsn)
    try:
        with Session(engine, expire_on_commit=False) as session:
            rows = [
                (
                    "history-1",
                    "修复技能冷却负值导致的空引用",
                    "技能冷却为负时读取剩余时间会空引用",
                    TaskLevel.L2,
                    now - timedelta(days=9, minutes=30),
                    True,
                ),
                (
                    "history-2",
                    "补齐战斗配置表字段",
                    "新增技能冷却上限配置项",
                    TaskLevel.L1,
                    now - timedelta(days=10, minutes=10),
                    True,
                ),
                (
                    "current-ok",
                    "修复技能冷却显示为负",
                    "冷却小于 0 时显示 0",
                    TaskLevel.L1,
                    now - timedelta(hours=3),
                    True,
                ),
                (
                    "current-fail",
                    "新增技能冷却上限校验",
                    "生成冷却上限校验时缺少 symbol_contract",
                    TaskLevel.L2,
                    now - timedelta(minutes=80),
                    False,
                ),
            ]
            for key, title, requirement, level, created_at, delivered in rows:
                if _insert_if_missing(
                    session,
                    project_id,
                    key=key,
                    title=title,
                    requirement=requirement,
                    level=level,
                    created_at=created_at,
                    delivered=delivered,
                ):
                    created += 1
                else:
                    skipped += 1
            session.commit()
    finally:
        engine.dispose()
    return created, skipped


async def record_baseline(project_id: UUID) -> int:
    """把上周窗口写进 metric_records；返回写入行数。"""
    start, end = previous_window(*parse_window("7d"))
    store = MetricStore()
    try:
        records = await store.record_window(start, end, project_id=project_id)
    finally:
        await dispose_engine()
    return len(records)


def _project_id(project_key: str) -> UUID:
    engine = create_engine(get_settings().pg_dsn)
    try:
        with Session(engine) as session:
            project_id = session.scalar(
                select(Project.id).where(Project.key == project_key)
            )
    finally:
        engine.dispose()
    if project_id is None:
        raise SystemExit(f"找不到项目 {project_key}，请先执行 python scripts/seed.py")
    return project_id


def main() -> None:
    parser = argparse.ArgumentParser(description="第十步演示数据：基线 + 一个异常")
    parser.add_argument("--project-key", default=DEFAULT_PROJECT_KEY)
    args = parser.parse_args()

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]

    project_id = _project_id(args.project_key)
    created, skipped = seed_metrics_demo(project_id)
    print(f"项目    {project_id}")
    print(f"任务    新增 {created} 条，已存在 {skipped} 条（幂等）")

    rows = asyncio.run(record_baseline(project_id))
    print(f"基线    上周窗口写入 metric_records {rows} 行")
    print()
    print("下一步：")
    print("  python -m cli.main metrics show --project-id", project_id)
    print("  python -m cli.main metrics attribute task.success_rate --project-id", project_id)


if __name__ == "__main__":
    main()
