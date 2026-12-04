"""工作区文件接口（第 12.4 章左栏“工作区”）：文件树 + 文本预览。

- `GET /v1/projects/{id}/files`：磁盘真实文件清单，附带索引状态（indexed / symbols）
- `GET /v1/projects/{id}/files/content?path=`：只读文本预览

Demo 单仓库：根目录取 `settings.demo_repo_dir`（与补丁应用同一个工作区），
不按 project 区分；索引状态查不到时降级成“全部未索引”，不让左栏整体失败。
"""

import logging
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_demo_repo_path
from api.schemas import WorkspaceFileContent, WorkspaceFileItem, WorkspaceTreeResponse
from core.db import get_session
from core.models import CodeFile, CodeSymbol
from core.workspace import language_of, read_text, scan_files

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/projects", tags=["workspace"])

IndexMeta = tuple[bool, dict[str, int]]


async def read_index_meta(
    project_id: UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> IndexMeta:
    """`path -> 索引符号数`；DB 不可用时返回 `(False, {})`，左栏只少了徽标。"""

    try:
        rows = await session.execute(
            select(CodeFile.path, func.count(CodeSymbol.id))
            .outerjoin(CodeSymbol, CodeSymbol.file_id == CodeFile.id)
            .where(CodeFile.project_id == project_id)
            .group_by(CodeFile.path)
        )
    except SQLAlchemyError as exc:
        logger.warning("workspace index meta unavailable: %s", exc)
        return False, {}
    return True, {path: int(count) for path, count in rows.all()}


@router.get("/{project_id}/files", response_model=WorkspaceTreeResponse, summary="工作区文件树")
async def list_files(
    project_id: UUID,
    root: Annotated[Path, Depends(get_demo_repo_path)],
    meta: Annotated[IndexMeta, Depends(read_index_meta)],
) -> WorkspaceTreeResponse:
    index_available, symbols_by_path = meta
    entries = scan_files(root)

    items = [
        WorkspaceFileItem(
            path=entry.path,
            size_bytes=entry.size_bytes,
            lang=entry.lang,
            indexed=entry.path in symbols_by_path,
            symbols=symbols_by_path.get(entry.path, 0),
        )
        for entry in entries
    ]
    return WorkspaceTreeResponse(
        project_id=project_id,
        root=root.name,
        total=len(items),
        index_available=index_available,
        items=items,
    )


@router.get(
    "/{project_id}/files/content",
    response_model=WorkspaceFileContent,
    summary="工作区文件预览",
)
async def file_content(
    project_id: UUID,
    path: Annotated[str, Query(min_length=1, max_length=400)],
    root: Annotated[Path, Depends(get_demo_repo_path)],
) -> WorkspaceFileContent:
    text, truncated = read_text(root, path)
    return WorkspaceFileContent(
        path=path.replace("\\", "/"),
        lang=language_of(path),
        size_bytes=len(text.encode("utf-8")),
        truncated=truncated,
        text=text,
    )
