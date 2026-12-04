"""工作区文件：Demo 单仓库的文件清单与文本预览（第 12.4 章左栏“工作区”）。

左栏读的是**磁盘上的真实工作区**（`settings.demo_repo_dir`），不是索引表：
索引可能过期，文件树必须和用户看到的仓库一致。索引状态（是否已索引、符号数）
由接口层从 `code_files` / `code_symbols` 另行拼装。

只做两件事：列文件、读文本。所有路径先规约到仓库根之内，越界一律拒绝。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from core.errors import WorkspacePathError

# 不参与展示的目录：版本库内部、IDE、Unity 的缓存与构建产物
SKIP_DIRS = frozenset(
    {
        ".git",
        ".vs",
        ".idea",
        ".vscode",
        "obj",
        "bin",
        "Library",
        "Temp",
        "Logs",
        "node_modules",
        "dist",
        "build",
    }
)

# Demo 只区分“能预览的文本 / 其它”，语言名给前端做高亮提示用
LANG_BY_SUFFIX = {
    ".cs": "csharp",
    ".md": "markdown",
    ".json": "json",
    ".meta": "yaml",
    ".asset": "yaml",
    ".prefab": "yaml",
    ".unity": "yaml",
    ".mat": "yaml",
    ".shader": "shaderlab",
    ".cginc": "shaderlab",
    ".hlsl": "shaderlab",
    ".csproj": "xml",
    ".sln": "xml",
    ".xml": "xml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".css": "css",
    ".html": "html",
    ".txt": "text",
    ".gd": "gdscript",
}

MAX_FILES = 4000
MAX_PREVIEW_BYTES = 200_000


@dataclass(frozen=True)
class WorkspaceFile:
    """一个工作区文件：相对仓库根的正斜杠路径 + 大小 + 语言。"""

    path: str
    size_bytes: int
    lang: str | None


def language_of(name: str) -> str | None:
    return LANG_BY_SUFFIX.get(Path(name).suffix.lower())


def resolve_within(root: Path, rel: str) -> Path:
    """把相对路径解析到仓库根之内；越界（含 `..`、绝对路径、符号链接逃逸）直接拒绝。"""

    root_resolved = root.resolve()
    raw = (rel or "").strip().replace("\\", "/")
    if not raw:
        raise WorkspacePathError("路径不能为空")
    candidate = (root_resolved / raw).resolve()
    if not candidate.is_relative_to(root_resolved):
        raise WorkspacePathError(f"路径越界：{rel}")
    return candidate


def scan_files(root: Path, *, max_files: int = MAX_FILES) -> list[WorkspaceFile]:
    """按目录深度遍历工作区，返回排序稳定的文件清单（跳过大目录与隐藏目录）。"""

    root = root.resolve()
    if not root.is_dir():
        return []

    files: list[WorkspaceFile] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            name for name in dirnames if name not in SKIP_DIRS and not name.startswith(".")
        )
        base = Path(dirpath)
        for name in sorted(filenames):
            if name.startswith(".") and name != ".gitignore":
                continue
            full = base / name
            try:
                size = full.stat().st_size
            except OSError:  # 遍历期间被删除/无权限：跳过即可，不为一个文件中断整棵树
                continue
            files.append(
                WorkspaceFile(
                    path=full.relative_to(root).as_posix(),
                    size_bytes=size,
                    lang=language_of(name),
                )
            )
            if len(files) >= max_files:
                break
    # 路径序：接口与前端都按稳定顺序渲染，不依赖文件系统遍历顺序
    files.sort(key=lambda item: item.path)
    return files


def read_text(root: Path, rel: str, *, max_bytes: int = MAX_PREVIEW_BYTES) -> tuple[str, bool]:
    """读文本预览，返回 `(正文, 是否截断)`；二进制文件与越界路径抛 `WorkspacePathError`。"""

    target = resolve_within(root, rel)
    if not target.is_file():
        raise WorkspacePathError(f"文件不存在：{rel}")

    with target.open("rb") as handle:
        raw = handle.read(max_bytes + 1)
    truncated = len(raw) > max_bytes
    body = raw[:max_bytes]
    if b"\x00" in body[:1024]:
        raise WorkspacePathError(f"二进制文件不支持预览：{rel}")
    return body.decode("utf-8", "replace"), truncated
