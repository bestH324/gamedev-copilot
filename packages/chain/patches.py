"""补丁产物的读取口径（第八步复用）。

N6 是唯一写 `patch.diff` 的节点；评审链路与提交链路都从最近一次
`NodeCompleted:N6` 的产物引用里找它，避免各自扫描事件时口径漂移。
"""

from collections.abc import Sequence
from uuid import UUID

from core.artifacts import ArtifactStore
from core.errors import ReviewInputError
from core.replay import EventView
from shared.enums import EventType

PATCH_ARTIFACT = "patch.diff"


def find_patch_ref(events: Sequence[EventView]) -> str | None:
    for event in reversed(events):
        if event.type != EventType.NODE_COMPLETED.value or event.node_id != "N6":
            continue
        for artifact in event.payload.get("artifacts", []):
            ref = str(artifact.get("ref", ""))
            if ref.endswith(f"/{PATCH_ARTIFACT}"):
                return ref
    return None


async def read_task_patch(
    task_id: UUID,
    events: Sequence[EventView],
    artifacts: ArtifactStore,
) -> tuple[str, str | None]:
    """返回 `(patch 文本, 产物引用)`；没有交付过补丁时抛 ReviewInputError。"""
    ref = find_patch_ref(events)
    if ref is None:
        raise ReviewInputError("任务还没有 N6 交付的 patch.diff，请先执行 gdc task run")
    try:
        text = await artifacts.read_text(task_id, PATCH_ARTIFACT)
    except FileNotFoundError as exc:
        raise ReviewInputError(
            f"找不到补丁产物 {ref}，请重新执行 gdc task run"
        ) from exc
    return text, ref
