"""评审链路集成测试：真实 StateStore + 产物目录（需要 PostgreSQL）。"""

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool
from tests.unit.review_fixtures import EMPTY_PATCH

from chain.codegen import run_codegen_chain
from chain.review import run_review_chain
from core.artifacts import LocalArtifactStore
from core.model_client import MockModel
from core.models import Project
from core.statestore import StateStore
from core.tasks import TaskSpec
from shared.enums import EventType, GateVerdict, TaskState

pytestmark = pytest.mark.integration


@pytest.fixture
async def store(migrated_db: str) -> AsyncIterator[StateStore]:
    engine = create_async_engine(migrated_db, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield StateStore(factory)
    finally:
        await engine.dispose()


def _create_project(dsn: str) -> str:
    engine = create_engine(dsn)
    try:
        with Session(engine, expire_on_commit=False) as session:
            project = Project(
                key=f"review-{uuid4().hex[:8]}",
                name="评审集成测试",
                engine="unity",
            )
            session.add(project)
            session.commit()
            return str(project.id)
    finally:
        engine.dispose()


async def _create_task(store: StateStore, dsn: str) -> UUID:
    created = await store.create_task(
        TaskSpec(
            project_id=UUID(_create_project(dsn)),
            title="修复技能冷却负值导致的空引用",
            requirement="技能冷却为负时读取剩余时间会空引用",
        )
    )
    return created.view.task_id


async def test_review_chain_end_to_end(
    store: StateStore, migrated_db: str, tmp_path: Path
) -> None:
    task_id = await _create_task(store, migrated_db)
    artifacts = LocalArtifactStore(tmp_path)

    await run_codegen_chain(
        task_id,
        store=store,
        model=MockModel(),
        artifacts=artifacts,
    )
    result = await run_review_chain(task_id, store=store, artifacts=artifacts)

    assert result.skipped is False
    assert [record.node_id for record in result.nodes] == ["R1", "R2", "R6", "G2"]
    assert result.report is not None
    assert result.report.verdict.value == "approve"
    assert result.gate is not None
    assert result.gate.verdict is GateVerdict.PASS

    view = await store.replay(task_id)
    assert view.state is TaskState.RUNNING
    events = await store.events(task_id)
    completed = [
        event.node_id
        for event in events
        if event.type == EventType.NODE_COMPLETED.value
    ]
    assert completed[-4:] == ["R1", "R2", "R6", "G2"]
    assert (await store.events(task_id))[-1].payload["facts"]["gate_id"] == result.gate.gate_id

    for name in ("review_scope.json", "rule_result.json", "review.json", "gate.json"):
        assert artifacts.path_for(task_id, name).exists(), name

    again = await run_review_chain(task_id, store=store, artifacts=artifacts)
    assert again.skipped is True
    assert len(await store.events(task_id)) == len(events)


async def test_review_chain_blocks_empty_implementation(
    store: StateStore, migrated_db: str, tmp_path: Path
) -> None:
    task_id = await _create_task(store, migrated_db)
    artifacts = LocalArtifactStore(tmp_path)
    await run_codegen_chain(
        task_id,
        store=store,
        model=MockModel(),
        artifacts=artifacts,
    )

    result = await run_review_chain(
        task_id,
        store=store,
        artifacts=artifacts,
        patch_text=EMPTY_PATCH,
    )

    assert result.report is not None
    assert result.report.stats.severe == 1
    assert result.gate is not None
    assert result.gate.verdict is GateVerdict.BLOCK
    g2 = (await store.events(task_id))[-1]
    assert g2.node_id == "G2"
    assert g2.payload["status"] == "blocked"
    assert g2.payload["facts"]["blocking_issues"]
