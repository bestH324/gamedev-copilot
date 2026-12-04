"""代码索引（第 16.2 章第六步）：`Indexer` 抽象 + 本地 PG 实现。

接口先定（ADR-87）：
- `ensure_indexed(project_id, root)`：必要时重建项目索引，幂等；
- `load_symbols(project_id)`：检索器只读符号表，不直接拼 SQL；
- `index_ver(project_id)`：索引版本，随文件 sha 变化，用于判断过期。

Demo 不做增量：文件集合或 sha 变了就整项目替换；仓库很小，一次解析毫秒级。
以后换向量索引或多语言，只替换实现，检索与装配不动。

注意：索引只读目标仓库，任何情况下不写目标仓库（第 16.3 章铁律）。
"""

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from typing import Protocol
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.code_parser import ParsedFile, iter_repo_files, parse_file
from core.db import get_session_factory
from core.models import CodeFile, CodeSymbol

logger = logging.getLogger(__name__)


class IndexUnavailable(Exception):
    """目标仓库不存在或不可读，索引与检索无法进行。"""


@dataclass(frozen=True)
class IndexStats:
    project_id: UUID
    root: str
    files: int
    symbols: int
    index_ver: str | None
    changed: bool
    duration_ms: int
    parse_errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class IndexedSymbol:
    """检索用的符号视图：扁平化文件信息，避免每个候选再查一次库。"""

    symbol_id: UUID
    file_id: UUID
    path: str
    lang: str
    fqn: str
    kind: str
    signature: str | None
    docstring: str | None
    modifiers: tuple[str, ...]
    start_line: int | None
    end_line: int | None

    @property
    def name(self) -> str:
        return self.fqn.rsplit(".", 1)[-1]

    @property
    def container(self) -> str:
        """所属类型全限定名；成员符号用于定位目标类。"""
        parts = self.fqn.rsplit(".", 1)
        return parts[0] if len(parts) == 2 else ""


class Indexer(Protocol):
    async def ensure_indexed(
        self,
        project_id: UUID,
        root: Path,
        *,
        force: bool = False,
    ) -> IndexStats: ...

    async def load_symbols(self, project_id: UUID) -> list[IndexedSymbol]: ...

    async def index_ver(self, project_id: UUID) -> str | None: ...


def compute_index_ver(files: list[tuple[str, str]]) -> str | None:
    """索引版本 = 文件路径与 sha 的摘要；无文件时返回 None。"""
    if not files:
        return None

    digest = hashlib.sha256(
        "\n".join(f"{path}:{sha}" for path, sha in sorted(files)).encode("utf-8")
    ).hexdigest()
    return f"iv_{digest[:8]}"


class DbCodeIndexer:
    """PostgreSQL 实现：code_files / code_symbols（第 15.2.3 章）。"""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
        *,
        max_file_bytes: int = 512_000,
    ) -> None:
        self._session_factory = session_factory or get_session_factory()
        self._max_file_bytes = max_file_bytes

    async def ensure_indexed(
        self,
        project_id: UUID,
        root: Path,
        *,
        force: bool = False,
    ) -> IndexStats:
        started = perf_counter()
        root = Path(root).resolve()
        if not root.is_dir():
            raise IndexUnavailable(f"目标仓库不存在：{root}")

        parsed_files: list[ParsedFile] = []
        parse_errors: list[str] = []
        for path, lang in iter_repo_files(root, max_file_bytes=self._max_file_bytes):
            try:
                parsed = parse_file(root, path, lang)
            except Exception as exc:  # noqa: BLE001 - 单文件失败不拖垮整个索引
                logger.warning("index skip %s: %s", path, exc)
                parse_errors.append(path.relative_to(root).as_posix())
                continue
            if parsed.has_errors:
                parse_errors.append(parsed.path)
            parsed_files.append(parsed)

        expected = compute_index_ver([(item.path, item.sha) for item in parsed_files])
        current = await self.index_ver(project_id)
        symbol_count = sum(len(item.symbols) for item in parsed_files)

        if not force and current == expected:
            return IndexStats(
                project_id=project_id,
                root=str(root),
                files=len(parsed_files),
                symbols=symbol_count,
                index_ver=expected,
                changed=False,
                duration_ms=int((perf_counter() - started) * 1000),
                parse_errors=tuple(parse_errors),
            )

        async with self._session_factory() as session:
            # 整项目替换：先删文件（符号级联删除），再批量插入
            await session.execute(delete(CodeFile).where(CodeFile.project_id == project_id))
            for parsed in parsed_files:
                file_id = uuid4()
                session.add(
                    CodeFile(
                        id=file_id,
                        project_id=project_id,
                        path=parsed.path,
                        lang=parsed.lang,
                        sha=parsed.sha,
                        is_generated=False,
                        size_bytes=parsed.size_bytes,
                    )
                )
                for symbol in parsed.symbols:
                    session.add(
                        CodeSymbol(
                            file_id=file_id,
                            fqn=symbol.fqn,
                            kind=symbol.kind,
                            signature=symbol.signature or None,
                            docstring=symbol.docstring,
                            modifiers=list(symbol.modifiers) or None,
                            start_line=symbol.start_line,
                            end_line=symbol.end_line,
                        )
                    )
            await session.commit()

        return IndexStats(
            project_id=project_id,
            root=str(root),
            files=len(parsed_files),
            symbols=symbol_count,
            index_ver=expected,
            changed=True,
            duration_ms=int((perf_counter() - started) * 1000),
            parse_errors=tuple(parse_errors),
        )

    async def load_symbols(self, project_id: UUID) -> list[IndexedSymbol]:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(CodeSymbol, CodeFile)
                    .join(CodeFile, CodeSymbol.file_id == CodeFile.id)
                    .where(CodeFile.project_id == project_id)
                    .order_by(
                        CodeFile.path,
                        CodeSymbol.start_line,
                        CodeSymbol.fqn,
                    )
                )
            ).all()

        return [
            IndexedSymbol(
                symbol_id=symbol.id,
                file_id=file.id,
                path=file.path,
                lang=file.lang,
                fqn=symbol.fqn,
                kind=symbol.kind,
                signature=symbol.signature,
                docstring=symbol.docstring,
                modifiers=tuple(symbol.modifiers or ()),
                start_line=symbol.start_line,
                end_line=symbol.end_line,
            )
            for symbol, file in rows
        ]

    async def index_ver(self, project_id: UUID) -> str | None:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(CodeFile.path, CodeFile.sha)
                    .where(CodeFile.project_id == project_id)
                    .order_by(CodeFile.path)
                )
            ).all()
        return compute_index_ver([(path, sha) for path, sha in rows])
