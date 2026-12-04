"""产物存储测试：落盘、读取、ref 格式与路径越界。"""

from pathlib import Path
from uuid import UUID

import pytest

from core.artifacts import LocalArtifactStore

TASK_ID = UUID("8c1d2a44-5e6f-4a0b-9d21-c3b7e8f0a412")


async def test_put_and_read_roundtrip(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path)

    reference = await store.put_text(
        TASK_ID, "patch.diff", "hello\n", kind="text/x-diff", produced_by="N6"
    )

    assert reference.ref == f"art://pkg/{TASK_ID}/patch.diff"
    assert reference.kind == "text/x-diff"
    assert reference.produced_by == "N6"
    assert await store.read_text(TASK_ID, "patch.diff") == "hello\n"
    assert store.path_for(TASK_ID, "patch.diff").read_text(encoding="utf-8") == "hello\n"


async def test_preserves_line_endings(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path)
    payload = "line1\r\nline2\n"

    await store.put_text(TASK_ID, "patch.diff", payload)

    assert store.path_for(TASK_ID, "patch.diff").read_bytes() == payload.encode("utf-8")
    assert await store.read_text(TASK_ID, "patch.diff") == payload


@pytest.mark.parametrize("name", ["../evil", "a/b", "a\\b", "C:evil", "", "."])
async def test_rejects_unsafe_names(tmp_path: Path, name: str) -> None:
    store = LocalArtifactStore(tmp_path)

    with pytest.raises(ValueError):
        await store.put_text(TASK_ID, name, "x")
