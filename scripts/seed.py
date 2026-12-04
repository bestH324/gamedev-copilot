"""本地 Demo 种子：确保 demo 项目、目标仓库与代码索引存在。

创建任务需要一个 projects 行；Demo 单用户，种子脚本只建一个 demo 项目。
目标仓库只用于验证 `git apply` 与提交链路演示，不是真实仓库。
第六步起种子会顺手建一份代码索引，`POST /v1/retrieve` 与 N1 立即能用；
索引失败只告警，不影响项目与仓库初始化。
用法：python scripts/seed.py   # 打印项目 id、目标仓库路径与索引版本
"""

import asyncio
import sys
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from core.db import dispose_engine
from core.demo_project import ensure_demo_repo
from core.indexer import DbCodeIndexer, IndexStats
from core.models import Project
from shared.console import configure_stdio
from shared.settings import get_settings

DEMO_PROJECT_KEY = "demo"


def ensure_demo_project(dsn: str | None = None) -> str:
    engine = create_engine(dsn or get_settings().pg_dsn)
    try:
        with Session(engine, expire_on_commit=False) as session:
            project = session.scalar(select(Project).where(Project.key == DEMO_PROJECT_KEY))
            if project is None:
                project = Project(
                    key=DEMO_PROJECT_KEY,
                    name="Demo 项目",
                    engine="unity",
                    engine_version="2022.3.45f1",
                )
                session.add(project)
                session.commit()
            return str(project.id)
    finally:
        engine.dispose()


def build_index(project_id: str, root: Path) -> IndexStats:
    """同步脚本里跑异步索引器；Windows 需要 SelectorEventLoop 才能连 psycopg。"""

    async def run() -> IndexStats:
        try:
            indexer = DbCodeIndexer(max_file_bytes=get_settings().index_max_file_bytes)
            return await indexer.ensure_indexed(UUID(project_id), root)
        finally:
            await dispose_engine()

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]
    return asyncio.run(run())


def main() -> None:
    configure_stdio()
    settings = get_settings()
    project_id = ensure_demo_project()
    repo = ensure_demo_repo(settings.demo_repo_dir)
    print(project_id)
    print(f"demo-repo: {repo}")

    try:
        stats = build_index(project_id, repo)
    except Exception as exc:  # noqa: BLE001 - 索引是增强项，失败不阻断种子
        print(f"索引告警：{exc}")
        return
    print(
        f"index: {stats.index_ver or '<空>'} "
        f"files={stats.files} symbols={stats.symbols} "
        f"changed={stats.changed} {stats.duration_ms}ms"
    )


if __name__ == "__main__":
    main()
