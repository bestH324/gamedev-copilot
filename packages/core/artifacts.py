"""产物存储抽象（第 16.1 章）：接口先定，实现后换。

Demo 用本地目录替代 MinIO；上层只认 `ArtifactStore`，以后接对象存储
不改节点代码。产物路径固定为 `{root}/{task_id}/{name}`，ref 用
`art://pkg/{task_id}/{name}`，与第 6.6 章的 `art://` 引用对齐。
"""

import os
from pathlib import Path
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from shared.settings import get_settings


class ArtifactRef(BaseModel):
    """产物引用：事件、节点产物、交付包里只传引用，不传内容。"""

    model_config = ConfigDict(extra="forbid")

    ref: str
    kind: str
    produced_by: str | None = None


class ArtifactStore(Protocol):
    """产物存储接口（ADR-87）：只做存取，不做命名策略或生命周期。"""

    async def put_text(
        self,
        task_id: UUID,
        name: str,
        text: str,
        *,
        kind: str = "text/plain",
        produced_by: str | None = None,
    ) -> ArtifactRef: ...

    async def read_text(self, task_id: UUID, name: str) -> str: ...


def _safe_name(name: str) -> str:
    """产物名只能是单层文件名，挡住 `../` 与 Windows ADS。"""
    if not name or name in {".", ".."}:
        raise ValueError(f"非法产物名：{name!r}")
    if "/" in name or "\\" in name or ":" in name or "\x00" in name:
        raise ValueError(f"产物名不能含路径分隔符：{name!r}")
    return name


class LocalArtifactStore:
    """本地目录实现：写入先落临时文件再原子替换，避免半截产物。"""

    def __init__(self, root: Path | None = None) -> None:
        self._root = (root or get_settings().artifacts_dir).resolve()

    @property
    def root(self) -> Path:
        return self._root

    def path_for(self, task_id: UUID, name: str) -> Path:
        return self._root / str(task_id) / _safe_name(name)

    async def put_text(
        self,
        task_id: UUID,
        name: str,
        text: str,
        *,
        kind: str = "text/plain",
        produced_by: str | None = None,
    ) -> ArtifactRef:
        path = self.path_for(task_id, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.tmp")
        # newline="" 禁止平台换行转换：patch.diff 必须保持 LF，否则 git apply 失败
        temporary.write_text(text, encoding="utf-8", newline="")
        os.replace(temporary, path)
        return ArtifactRef(
            ref=f"art://pkg/{task_id}/{_safe_name(name)}",
            kind=kind,
            produced_by=produced_by,
        )

    async def read_text(self, task_id: UUID, name: str) -> str:
        path = self.path_for(task_id, name)
        # newline="" 保留原始换行，读取 patch.diff 时不被平台转换
        with path.open("r", encoding="utf-8", newline="") as handle:
            return handle.read()
