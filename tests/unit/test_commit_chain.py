"""提交链路测试：G1/G3/G4/G6 事件、产物、幂等与门禁阻断。"""

from pathlib import Path

import pytest
from commit_fixtures import make_workspace
from review_fixtures import EMPTY_PATCH, MAGIC_PATCH
from support import TASK_ID, TRACE_ID, FakeStateStore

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
from core.commit import CommitOptions, CommitWorkspace
from core.errors import CommitBlockedError, CommitInputError
from core.git_repo import branch_sha, log_subjects
from core.model_client import MockModel
from shared.enums import CommitType, EventType, TaskState


async def _prepared(
    tmp_path: Path,
    *,
    patch: str | None = None,
) -> tuple[FakeStateStore, LocalArtifactStore, CommitWorkspace]:
    store = FakeStateStore()
    artifacts = LocalArtifactStore(tmp_path / "artifacts")
    workspace = make_workspace(tmp_path)
    await run_codegen_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        model=MockModel(),
        artifacts=artifacts,
    )
    if patch is not None:
        await artifacts.put_text(TASK_ID, "patch.diff", patch, kind="text/x-diff")
    await run_review_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        artifacts=artifacts,
    )
    return store, artifacts, workspace


async def test_commit_chain_delivers_branch_commit_and_pr(tmp_path: Path) -> None:
    store, artifacts, workspace = await _prepared(tmp_path)

    result = await run_commit_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        artifacts=artifacts,
        workspace=workspace,
    )

    assert result.skipped is False
    assert [record.node_id for record in result.nodes] == ["G1", "G3", "G4", "G6", "G7"]
    assert result.state is TaskState.DELIVERED
    assert result.commit is not None
    assert result.pr is not None
    assert result.delivery is not None
    assert result.branch == result.commit.branch
    assert branch_sha(workspace.bare_repo, result.branch) == result.commit.commit_sha
    assert log_subjects(workspace.bare_repo, grep=TRACE_ID)

    for name in (
        BRANCH_ARTIFACT,
        MESSAGE_ARTIFACT,
        COMMIT_ARTIFACT,
        PR_ARTIFACT,
        PR_MARKDOWN,
        DELIVERY_REPORT_ARTIFACT,
    ):
        assert artifacts.path_for(TASK_ID, name).exists(), name

    promoted = [
        event
        for event in store.events_log
        if event.type == EventType.CHAIN_RESULT_PROMOTED.value
    ]
    assert len(promoted) == 1
    assert promoted[0].payload["commit_sha"] == result.commit.commit_sha
    assert promoted[0].payload["trace_id"] == TRACE_ID
    assert promoted[0].payload["branch"] == result.branch
    assert promoted[0].payload["stage"] == "delivered"

    view = await store.replay(TASK_ID)
    assert view.state is TaskState.DELIVERED
    assert view.context == {}

    pr_text = await artifacts.read_text(TASK_ID, PR_MARKDOWN)
    assert pr_text.count(TRACE_ID) >= 2
    assert result.commit.commit_sha in pr_text


async def test_commit_chain_is_idempotent_for_same_patch(tmp_path: Path) -> None:
    store, artifacts, workspace = await _prepared(tmp_path)
    first = await run_commit_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        artifacts=artifacts,
        workspace=workspace,
    )
    count = len(store.events_log)

    second = await run_commit_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        artifacts=artifacts,
        workspace=workspace,
    )

    assert first.skipped is False
    assert second.skipped is True
    assert second.commit is not None
    assert second.commit.commit_sha == first.commit.commit_sha
    assert len(store.events_log) == count


async def test_blocked_gate_refuses_commit_and_creates_no_repo(tmp_path: Path) -> None:
    store, artifacts, workspace = await _prepared(tmp_path, patch=EMPTY_PATCH)
    count = len(store.events_log)

    with pytest.raises(CommitBlockedError) as excinfo:
        await run_commit_chain(
            TASK_ID,
            store=store,  # type: ignore[arg-type]
            artifacts=artifacts,
            workspace=workspace,
        )

    assert excinfo.value.blocking
    assert len(store.events_log) == count
    assert not workspace.bare_repo.exists()

    view = await store.replay(TASK_ID)
    assert view.state is TaskState.RUNNING


async def test_stale_review_is_rejected(tmp_path: Path) -> None:
    store, artifacts, workspace = await _prepared(tmp_path)
    await artifacts.put_text(TASK_ID, "patch.diff", MAGIC_PATCH, kind="text/x-diff")

    with pytest.raises(CommitInputError):
        await run_commit_chain(
            TASK_ID,
            store=store,  # type: ignore[arg-type]
            artifacts=artifacts,
            workspace=workspace,
        )


async def test_missing_review_is_rejected(tmp_path: Path) -> None:
    store = FakeStateStore()
    artifacts = LocalArtifactStore(tmp_path / "artifacts")
    workspace = make_workspace(tmp_path)
    await run_codegen_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        model=MockModel(),
        artifacts=artifacts,
    )

    with pytest.raises(CommitInputError):
        await run_commit_chain(
            TASK_ID,
            store=store,  # type: ignore[arg-type]
            artifacts=artifacts,
            workspace=workspace,
        )


async def test_options_override_branch_type_and_version(tmp_path: Path) -> None:
    store, artifacts, workspace = await _prepared(tmp_path)

    result = await run_commit_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        artifacts=artifacts,
        workspace=workspace,
        options=CommitOptions(version="1.2.3", commit_type=CommitType.FEAT),
    )

    assert result.branch == "feat/1.2.3/TASK-8C1D2A44-skill-cooldown"
    assert result.commit is not None
    assert result.commit.message.startswith("feat(battle): ")
