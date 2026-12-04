"""第十一步：种出 2 个历史任务（真实链路跑出来的，不是假事件）。

为什么不用假事件：演示时要能点开历史任务看节点时间线、上下文清单、评审报告、
提交 sha 与 PR 描述。这些产物只有真的跑一遍链路才有，所以这里直接调用
`chain.codegen` / `chain.review` / `chain.commit` 的公开入口，与
`gdc task run` + `gdc review run` + `gdc commit run` 走同一套代码。

Mock 模型（默认 `GDC_MODEL_MOCK=true`）下一条任务 1–3 秒；接真实网关只影响 N2。

幂等：任务用固定 Idempotency-Key 创建，已交付的整条跳过；链路本身也幂等
（事件写过就不再写），所以可以重复执行。

用法：
    python scripts/seed_history.py
    python scripts/seed_history.py --project-key demo
"""

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from chain.codegen import run_codegen_chain
from chain.commit import CommitRun, run_commit_chain
from chain.review import ReviewRun, run_review_chain
from core.artifacts import LocalArtifactStore
from core.commit import CommitOptions, CommitWorkspace, workspace_from_settings
from core.db import dispose_engine, get_session_factory
from core.indexer import DbCodeIndexer
from core.model_client import ModelClient, create_model_client
from core.models import Project
from core.retrieval import Retriever
from core.statestore import StateStore
from core.tasks import TaskSpec
from shared.console import configure_stdio
from shared.enums import GateVerdict, TaskLevel, TaskState
from shared.settings import Settings, get_settings

DEFAULT_PROJECT_KEY = "demo"
IDEMPOTENCY_PREFIX = "gdc:seed:history"


@dataclass(frozen=True)
class HistorySpec:
    key: str
    title: str
    requirement: str
    level: TaskLevel


# 两个历史任务都围绕"冷却下限"，与 Mock 模型产出的补丁一致，
# 演示时点开任意一条都能看到同一份可 git apply 的 diff。
HISTORY: tuple[HistorySpec, ...] = (
    HistorySpec(
        key="history-1",
        title="修复技能冷却负值导致的空引用",
        requirement=(
            "技能冷却降到 0 以下后，读取剩余时间会在 UI 层空引用。"
            "要求不改配置表默认值，在读取侧把冷却钳制到 0。"
        ),
        level=TaskLevel.L2,
    ),
    HistorySpec(
        key="history-2",
        title="技能冷却为负时按 0 秒显示",
        requirement=(
            "冷却被连续扣减成负数时，技能面板显示负的剩余时间。"
            "要求读取侧兜底为 0，并保留原有的冷却递减行为。"
        ),
        level=TaskLevel.L1,
    ),
)


@dataclass(frozen=True)
class HistoryResult:
    spec: HistorySpec
    task_id: UUID
    trace_id: str
    state: TaskState
    review_verdict: str | None = None
    gate_verdict: str | None = None
    commit_sha: str | None = None
    created: bool = True
    notes: list[str] = field(default_factory=list)


def _retriever(settings: Settings) -> Retriever | None:
    """与 CLI/API 同一个装配：检索不可用会自行回退，不阻断种子。"""
    if not settings.retrieval_enabled:
        return None
    return Retriever(
        DbCodeIndexer(max_file_bytes=settings.index_max_file_bytes),
        settings.demo_repo_dir,
        budget_tokens=settings.context_budget_tokens,
        top_k=settings.retrieval_top_k,
    )


async def _project_id(project_key: str) -> UUID:
    async with get_session_factory()() as session:
        project_id = await session.scalar(
            select(Project.id).where(Project.key == project_key)
        )
    if project_id is None:
        raise SystemExit(
            f"找不到项目 {project_key}，请先执行 python scripts/seed.py"
        )
    return project_id


async def _seed_one(
    spec: HistorySpec,
    *,
    project_id: UUID,
    settings: Settings,
    store: StateStore,
    artifacts: LocalArtifactStore,
    model: ModelClient,
    retriever: Retriever | None,
    workspace: CommitWorkspace,
) -> HistoryResult:
    created = await store.create_task(
        TaskSpec(
            project_id=project_id,
            title=spec.title,
            requirement=spec.requirement,
            level_hint=spec.level,
        ),
        actor="seed",
        idempotency_key=f"{IDEMPOTENCY_PREFIX}:{spec.key}",
    )
    task_id = created.view.task_id
    trace_id = created.view.trace_id

    if not created.created and created.view.state is TaskState.DELIVERED:
        return HistoryResult(
            spec=spec,
            task_id=task_id,
            trace_id=trace_id,
            state=created.view.state,
            created=False,
        )

    notes: list[str] = []
    await run_codegen_chain(
        task_id,
        store=store,
        model=model,
        artifacts=artifacts,
        retriever=retriever,
    )
    review: ReviewRun = await run_review_chain(
        task_id,
        store=store,
        artifacts=artifacts,
        warning_threshold=settings.review_warning_threshold,
    )

    commit: CommitRun | None = None
    review_verdict = review.report.verdict.value if review.report is not None else None
    gate_verdict = review.gate.verdict.value if review.gate is not None else None
    if review.gate is not None and review.gate.verdict is GateVerdict.BLOCK:
        notes.append("门禁阻断，跳过提交（历史任务停在评审阶段）")
    else:
        commit = await run_commit_chain(
            task_id,
            store=store,
            artifacts=artifacts,
            workspace=workspace,
            options=CommitOptions(),
        )

    view = await store.replay(task_id)
    return HistoryResult(
        spec=spec,
        task_id=task_id,
        trace_id=trace_id,
        state=view.state,
        review_verdict=review_verdict,
        gate_verdict=gate_verdict,
        commit_sha=commit.commit.commit_sha if commit and commit.commit else None,
        created=created.created,
        notes=notes,
    )


async def seed_history(
    project_id: UUID, settings: Settings
) -> list[HistoryResult]:
    store = StateStore()
    artifacts = LocalArtifactStore(settings.artifacts_dir)
    model = create_model_client(settings)
    retriever = _retriever(settings)
    workspace = workspace_from_settings()
    results: list[HistoryResult] = []
    try:
        for spec in HISTORY:
            results.append(
                await _seed_one(
                    spec,
                    project_id=project_id,
                    settings=settings,
                    store=store,
                    artifacts=artifacts,
                    model=model,
                    retriever=retriever,
                    workspace=workspace,
                )
            )
    finally:
        await dispose_engine()
    return results


async def _run(
    project_key: str, settings: Settings
) -> tuple[UUID, list[HistoryResult]]:
    """查项目与种子放在同一个事件循环里：engine 绑定 loop，不能跨循环复用。"""
    project_id = await _project_id(project_key)
    return project_id, await seed_history(project_id, settings)


def _print_result(index: int, result: HistoryResult, artifacts_dir: Path) -> None:
    state = result.state.value
    print(f"[{index}/{len(HISTORY)}] {result.spec.title}")
    print(f"      任务     {result.task_id}")
    print(f"      TraceID  {result.trace_id}")
    if not result.created:
        print(f"      状态     {state}（已存在，跳过）")
        return
    print(f"      状态     {state}")
    if result.review_verdict is not None:
        print(f"      评审     {result.review_verdict}")
    if result.gate_verdict is not None:
        print(f"      门禁     {result.gate_verdict}")
    if result.commit_sha is not None:
        print(f"      提交     {result.commit_sha[:7]}")
    for note in result.notes:
        print(f"      注意     {note}")
    print(f"      产物     {artifacts_dir / str(result.task_id)}")


def main() -> None:
    configure_stdio()
    parser = argparse.ArgumentParser(
        description="第十一步种子：2 个走完整链路的历史任务"
    )
    parser.add_argument("--project-key", default=DEFAULT_PROJECT_KEY)
    args = parser.parse_args()

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]

    settings = get_settings()
    project_id, results = asyncio.run(_run(args.project_key, settings))

    print(f"项目     {project_id}")
    for index, result in enumerate(results, start=1):
        _print_result(index, result, settings.artifacts_dir)

    created = sum(1 for item in results if item.created)
    print(
        f"历史任务  {len(results)} 条就绪"
        f"（新建 {created}，已存在 {len(results) - created}）"
    )
    print()
    print("下一步：python scripts/demo.py    # 起服务并打开工作台")


if __name__ == "__main__":
    main()
