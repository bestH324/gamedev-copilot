"""检索与索引集成测试：真实 PG + 临时 demo 仓库（不碰 data/demo-repo）。"""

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
from core.indexer import DbCodeIndexer, IndexUnavailable
from core.model_client import MockModel
from core.models import Project
from core.retrieval import Retriever
from core.statestore import StateStore
from core.tasks import TaskSpec
from shared.enums import EventType

pytestmark = pytest.mark.integration


@pytest.fixture
async def env(migrated_db: str) -> AsyncIterator[tuple[StateStore, DbCodeIndexer, str]]:
    engine = create_async_engine(migrated_db, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield StateStore(factory), DbCodeIndexer(factory), migrated_db
    finally:
        await engine.dispose()


def _create_project(dsn: str) -> UUID:
    engine = create_engine(dsn)
    try:
        with Session(engine, expire_on_commit=False) as session:
            project = Project(
                key=f"retrieval-{uuid4().hex[:8]}",
                name="检索集成测试",
                engine="unity",
            )
            session.add(project)
            session.commit()
            return project.id
    finally:
        engine.dispose()


def _write_repo(root: Path) -> Path:
    for relative, content in DEMO_FILES.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    return root


async def test_indexer_is_idempotent_and_reindexes_changed_file(
    env: tuple[StateStore, DbCodeIndexer, str], tmp_path: Path
) -> None:
    _, indexer, dsn = env
    project_id = _create_project(dsn)
    repo = _write_repo(tmp_path / "repo")

    first = await indexer.ensure_indexed(project_id, repo)
    assert first.changed is True
    assert first.files == 1
    assert first.symbols == 4
    assert first.index_ver and first.index_ver.startswith("iv_")

    again = await indexer.ensure_indexed(project_id, repo)
    assert again.changed is False
    assert again.index_ver == first.index_ver
    assert len(await indexer.load_symbols(project_id)) == 4

    skill = repo / "Assets" / "Scripts" / "Battle" / "Skill.cs"
    skill.write_text(
        skill.read_text(encoding="utf-8").replace(
            "public float RemainingSeconds => CoolDown * 0.1f;",
            "public float RemainingSeconds => CoolDown * 0.1f;\n\n"
            "        public bool IsReady => CoolDown <= 0;",
        ),
        encoding="utf-8",
        newline="\n",
    )
    changed = await indexer.ensure_indexed(project_id, repo)
    assert changed.changed is True
    assert changed.index_ver != first.index_ver
    assert changed.symbols == 5


async def test_indexer_raises_when_repo_missing(
    env: tuple[StateStore, DbCodeIndexer, str], tmp_path: Path
) -> None:
    _, indexer, dsn = env
    project_id = _create_project(dsn)

    with pytest.raises(IndexUnavailable):
        await indexer.ensure_indexed(project_id, tmp_path / "missing")


async def test_n1_retrieval_records_used_and_dropped(
    env: tuple[StateStore, DbCodeIndexer, str], tmp_path: Path
) -> None:
    store, indexer, dsn = env
    project_id = _create_project(dsn)
    created = await store.create_task(
        TaskSpec(
            project_id=project_id,
            title="修复技能冷却负值导致的空引用",
            requirement="技能冷却为负时读取剩余时间会空引用",
        )
    )
    task_id = created.view.task_id
    repo = _write_repo(tmp_path / "repo")
    artifacts = LocalArtifactStore(tmp_path / "artifacts")

    report = await run_codegen_chain(
        task_id,
        store=store,
        model=MockModel(),
        artifacts=artifacts,
        retriever=Retriever(indexer, repo, budget_tokens=140),
    )

    assert report.skipped is False
    assert report.patch_ref is not None

    events = await store.events(task_id)
    n1 = next(
        event
        for event in events
        if event.type == EventType.NODE_COMPLETED.value and event.node_id == "N1"
    )
    facts = n1.payload["facts"]
    assert facts["retrieval"]["enabled"] is True
    assert facts["retrieval"]["fallback"] is not True
    assert facts["target"]["symbol"] == "Battle.Skill.CoolDown"
    assert str(facts["index_ver"]).startswith("iv_")
    assert facts["used"]
    assert facts["dropped"], "预算 140 应裁掉 UpdateCooldown"
    assert facts["dropped"][0]["reason"] == "budget"

    context = artifacts.path_for(task_id, "context.json").read_text(encoding="utf-8")
    assert "Battle.Skill.CoolDown" in context
    assert "budget" in context


async def test_n1_falls_back_when_repo_missing(
    env: tuple[StateStore, DbCodeIndexer, str], tmp_path: Path
) -> None:
    store, indexer, dsn = env
    project_id = _create_project(dsn)
    created = await store.create_task(
        TaskSpec(
            project_id=project_id,
            title="修复技能冷却负值导致的空引用",
            requirement="技能冷却为负时读取剩余时间会空引用",
        )
    )
    task_id = created.view.task_id
    artifacts = LocalArtifactStore(tmp_path / "artifacts")

    await run_codegen_chain(
        task_id,
        store=store,
        model=MockModel(),
        artifacts=artifacts,
        retriever=Retriever(indexer, tmp_path / "missing", budget_tokens=140),
    )

    events = await store.events(task_id)
    n1 = next(
        event
        for event in events
        if event.type == EventType.NODE_COMPLETED.value and event.node_id == "N1"
    )
    facts = n1.payload["facts"]
    assert facts["retrieval"]["enabled"] is True
    assert facts["retrieval"]["fallback"] is True
    assert "index_unavailable" in facts["retrieval"]["fallback_reason"]
    assert facts["fragments"] >= 1
