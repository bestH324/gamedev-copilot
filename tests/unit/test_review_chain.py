"""评审链路测试：R1/R2/R6/G2 事件、产物、幂等与阻断。"""

from pathlib import Path

import pytest
from review_fixtures import EMPTY_PATCH, FIXED_PATCH, MAGIC_PATCH
from support import TASK_ID, FakeStateStore, event_types

from chain.review import run_review_chain
from core.artifacts import LocalArtifactStore
from core.errors import ReviewInputError
from shared.enums import GateVerdict, NodeStatus, ReviewVerdict


def _events(store: FakeStateStore, node_id: str) -> list:
    return [
        event
        for event in store.events_log
        if event.type == "NodeCompleted" and event.node_id == node_id
    ]


async def test_review_chain_writes_report_gate_and_events(tmp_path: Path) -> None:
    store = FakeStateStore()
    artifacts = LocalArtifactStore(tmp_path)

    result = await run_review_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        artifacts=artifacts,
        patch_text=FIXED_PATCH,
    )

    assert result.skipped is False
    assert [record.node_id for record in result.nodes] == ["R1", "R2", "R6", "G2"]
    assert result.report is not None
    assert result.report.verdict is ReviewVerdict.APPROVE
    assert result.gate is not None
    assert result.gate.verdict is GateVerdict.PASS

    for name in ("review_scope.json", "rule_result.json", "review.json", "gate.json"):
        assert artifacts.path_for(TASK_ID, name).exists(), name

    assert event_types(store)[1] == "PlanGenerated"
    node_ids = [event.node_id for event in store.events_log if event.node_id]
    assert node_ids == ["R1", "R1", "R2", "R2", "R6", "R6", "G2", "G2"]
    assert _events(store, "G2")[0].payload["status"] == NodeStatus.SUCCEEDED.value
    assert _events(store, "R6")[0].payload["facts"]["review_hash"] == result.report.review_hash


async def test_review_chain_is_idempotent_for_same_patch(tmp_path: Path) -> None:
    store = FakeStateStore()
    artifacts = LocalArtifactStore(tmp_path)

    first = await run_review_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        artifacts=artifacts,
        patch_text=FIXED_PATCH,
    )
    count = len(store.events_log)
    second = await run_review_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        artifacts=artifacts,
        patch_text=FIXED_PATCH,
    )

    assert first.skipped is False
    assert second.skipped is True
    assert second.report is not None
    assert second.report.report_id == first.report.report_id
    assert len(store.events_log) == count


async def test_review_chain_reruns_after_patch_changes(tmp_path: Path) -> None:
    store = FakeStateStore()
    artifacts = LocalArtifactStore(tmp_path)

    await run_review_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        artifacts=artifacts,
        patch_text=FIXED_PATCH,
    )
    count = len(store.events_log)
    result = await run_review_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        artifacts=artifacts,
        patch_text=MAGIC_PATCH,
    )

    assert result.skipped is False
    assert result.report is not None
    assert result.report.stats.warning == 1
    assert result.gate is not None
    assert result.gate.verdict is GateVerdict.WARN
    assert len(store.events_log) > count


async def test_empty_implementation_blocks_and_g2_status_is_blocked(tmp_path: Path) -> None:
    store = FakeStateStore()
    artifacts = LocalArtifactStore(tmp_path)

    result = await run_review_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        artifacts=artifacts,
        patch_text=EMPTY_PATCH,
    )

    assert result.report is not None
    assert result.report.verdict is ReviewVerdict.REJECT
    assert result.gate is not None
    assert result.gate.verdict is GateVerdict.BLOCK
    assert result.nodes[-1].status == NodeStatus.BLOCKED.value
    assert _events(store, "G2")[0].payload["status"] == NodeStatus.BLOCKED.value


async def test_review_chain_requires_patch_from_n6(tmp_path: Path) -> None:
    store = FakeStateStore()
    artifacts = LocalArtifactStore(tmp_path)

    with pytest.raises(ReviewInputError):
        await run_review_chain(
            TASK_ID,
            store=store,  # type: ignore[arg-type]
            artifacts=artifacts,
        )


async def test_review_chain_rejects_malformed_patch(tmp_path: Path) -> None:
    store = FakeStateStore()
    artifacts = LocalArtifactStore(tmp_path)

    with pytest.raises(ReviewInputError):
        await run_review_chain(
            TASK_ID,
            store=store,  # type: ignore[arg-type]
            artifacts=artifacts,
            patch_text="not a diff",
        )
