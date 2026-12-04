"""提交链路集成测试：真实 StateStore + 裸仓库（需要 PostgreSQL）。"""

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool
from tests.unit.commit_fixtures import make_workspace

from chain.codegen import run_codegen_chain
from chain.commit import (
    BRANCH_ARTIFACT,
    COMMIT_ARTIFACT,
    DELIVERY_REPORT_ARTIFACT,
    MESSAGE_ARTIFACT,
    PR_ARTIFACT,
    PR_MARKDOWN,
    run_commit_chain,
)
from chain.review import run_review_chain
from core.artifacts import LocalArtifactStore
from core.git_repo import log_subjects
from core.model_client import MockModel
from core.models import Project
from core.statestore import StateStore
from core.tasks import TaskSpec
from shared.enums import EventType, TaskState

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
                key=f"commit-{uuid4().hex[:8]}",
                name="提交集成测试",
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


async def test_commit_chain_end_to_end(
    store: StateStore, migrated_db: str, tmp_path: Path
) -> None:
    task_id = await _create_task(store, migrated_db)
    artifacts = LocalArtifactStore(tmp_path / "artifacts")
    workspace = make_workspace(tmp_path)

    await run_codegen_chain(
        task_id,
        store=store,
        model=MockModel(),
        artifacts=artifacts,
    )
    await run_review_chain(task_id, store=store, artifacts=artifacts)

    result = await run_commit_chain(
        task_id,
        store=store,
        artifacts=artifacts,
        workspace=workspace,
    )

    assert result.skipped is False
    assert [record.node_id for record in result.nodes] == ["G1", "G3", "G4", "G6", "G7"]
    assert result.state is TaskState.DELIVERED
    assert result.commit is not None
    assert result.pr is not None
    assert result.delivery is not None

    view = await store.replay(task_id)
    assert view.state is TaskState.DELIVERED
    assert result.commit.trace_id == view.trace_id

    events = await store.events(task_id)
    completed = [
        event.node_id
        for event in events
        if event.type == EventType.NODE_COMPLETED.value
    ]
    assert completed[-5:] == ["G1", "G3", "G4", "G6", "G7"]
    promoted = [
        event
        for event in events
        if event.type == EventType.CHAIN_RESULT_PROMOTED.value
    ]
    assert len(promoted) == 1
    assert promoted[0].payload["commit_sha"] == result.commit.commit_sha
    assert promoted[0].payload["trace_id"] == view.trace_id
    assert log_subjects(workspace.bare_repo, grep=view.trace_id)

    for name in (
        BRANCH_ARTIFACT,
        MESSAGE_ARTIFACT,
        COMMIT_ARTIFACT,
        PR_ARTIFACT,
        PR_MARKDOWN,
        DELIVERY_REPORT_ARTIFACT,
    ):
        assert artifacts.path_for(task_id, name).exists(), name

    again = await run_commit_chain(
        task_id,
        store=store,
        artifacts=artifacts,
        workspace=workspace,
    )
    assert again.skipped is True
    assert len(await store.events(task_id)) == len(events)
