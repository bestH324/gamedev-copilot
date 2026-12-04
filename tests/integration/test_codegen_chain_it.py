"""代码链路集成测试：真实 StateStore + 本地产物目录（需要 PostgreSQL）。"""

from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from chain.codegen import run_codegen_chain
from core.artifacts import LocalArtifactStore
from core.demo_project import DEMO_FILES
from core.model_client import MockModel, ModelRequest, ModelResponse
from core.models import Project
from core.patch import check_patch_applies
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
                key=f"chain-{uuid4().hex[:8]}",
                name="链路集成测试",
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


class FlakyModel(MockModel):
    """第一次调用失败，第二次成功，用来验证执行器的"重试一次"。"""

    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("模拟模型超时")
        return await super().complete(request)


async def test_codegen_chain_end_to_end(
    store: StateStore, migrated_db: str, tmp_path: Path
) -> None:
    task_id = await _create_task(store, migrated_db)
    artifacts = LocalArtifactStore(tmp_path)

    report = await run_codegen_chain(
        task_id,
        store=store,
        model=MockModel(),
        artifacts=artifacts,
    )

    assert report.skipped is False
    assert [record.node_id for record in report.nodes] == ["N1", "N2", "N6"]
    assert report.patch_ref == f"art://pkg/{task_id}/patch.diff"

    view = await store.replay(task_id)
    assert view.state is TaskState.RUNNING

    events = await store.events(task_id)
    types = [event.type for event in events]
    assert types.count(EventType.NODE_STARTED.value) == 3
    assert types.count(EventType.NODE_COMPLETED.value) == 3
    assert types.count(EventType.NODE_FAILED.value) == 0
    assert types[1] == EventType.PLAN_GENERATED.value

    patch = artifacts.path_for(task_id, "patch.diff").read_text(encoding="utf-8")
    stats = check_patch_applies(patch, DEMO_FILES)
    assert stats.paths == ("Assets/Scripts/Battle/Skill.cs",)

    again = await run_codegen_chain(
        task_id,
        store=store,
        model=MockModel(),
        artifacts=artifacts,
    )
    assert again.skipped is True
    assert len(await store.events(task_id)) == len(events)


async def test_node_failure_is_retried_once(
    store: StateStore, migrated_db: str, tmp_path: Path
) -> None:
    task_id = await _create_task(store, migrated_db)
    artifacts = LocalArtifactStore(tmp_path)
    model = FlakyModel()

    report = await run_codegen_chain(
        task_id,
        store=store,
        model=model,
        artifacts=artifacts,
    )

    assert model.calls == 2
    assert report.patch_ref == f"art://pkg/{task_id}/patch.diff"
    view = await store.replay(task_id)
    assert view.state is TaskState.RUNNING

    events = await store.events(task_id)
    types = [event.type for event in events]
    assert types.count(EventType.NODE_STARTED.value) == 4
    assert types.count(EventType.NODE_FAILED.value) == 1
    assert types.count(EventType.NODE_COMPLETED.value) == 3

    failed = next(event for event in events if event.type == EventType.NODE_FAILED.value)
    assert failed.node_id == "N2"
    assert failed.attempt == 1
    assert "模拟模型超时" in failed.payload["message"]
