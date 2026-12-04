"""C-Code 链路测试：N1/N2/N6 顺序执行、产物落盘、重复执行幂等。"""

from pathlib import Path

from support import TASK_ID, FakeStateStore, event_types

from chain.codegen import run_codegen_chain
from core.artifacts import LocalArtifactStore
from core.demo_project import DEMO_FILES
from core.model_client import MockModel
from core.patch import check_patch_applies
from shared.enums import TaskState


async def test_chain_writes_artifacts_and_events(tmp_path: Path) -> None:
    store = FakeStateStore()
    artifacts = LocalArtifactStore(tmp_path)

    report = await run_codegen_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        model=MockModel(),
        artifacts=artifacts,
    )

    assert report.skipped is False
    assert report.state is TaskState.RUNNING
    assert [record.node_id for record in report.nodes] == ["N1", "N2", "N6"]
    assert report.patch_ref == f"art://pkg/{TASK_ID}/patch.diff"

    for name in ("context.json", "generation.json", "patch.diff", "delivery.json"):
        assert artifacts.path_for(TASK_ID, name).exists(), name

    patch = artifacts.path_for(TASK_ID, "patch.diff").read_text(encoding="utf-8")
    assert b"\r\n" not in artifacts.path_for(TASK_ID, "patch.diff").read_bytes()
    stats = check_patch_applies(patch, DEMO_FILES)
    assert stats.paths == ("Assets/Scripts/Battle/Skill.cs",)
    assert stats.additions == 2

    assert event_types(store) == [
        "TaskCreated",
        "PlanGenerated",
        "NodeStarted",
        "NodeCompleted",
        "NodeStarted",
        "NodeCompleted",
        "NodeStarted",
        "NodeCompleted",
    ]
    node_ids = [event.node_id for event in store.events_log if event.node_id]
    assert node_ids == ["N1", "N1", "N2", "N2", "N6", "N6"]


async def test_second_run_is_skipped_without_duplicate_events(tmp_path: Path) -> None:
    store = FakeStateStore()
    artifacts = LocalArtifactStore(tmp_path)

    first = await run_codegen_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        model=MockModel(),
        artifacts=artifacts,
    )
    count_after_first = len(store.events_log)
    second = await run_codegen_chain(
        TASK_ID,
        store=store,  # type: ignore[arg-type]
        model=MockModel(),
        artifacts=artifacts,
    )

    assert first.skipped is False
    assert second.skipped is True
    assert second.patch_ref == first.patch_ref
    assert second.nodes == ()
    assert len(store.events_log) == count_after_first
