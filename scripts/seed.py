"""本地 Demo 种子：确保 demo 项目存在（第 11 步扩展为 make seed）。

创建任务需要一个 projects 行；Demo 单用户，种子脚本只建一个 demo 项目。
用法：python scripts/seed.py   # 打印项目 id，供 curl 使用
"""

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from core.models import Project
from shared.settings import get_settings

DEMO_PROJECT_KEY = "demo"


def ensure_demo_project(dsn: str | None = None) -> str:
    engine = create_engine(dsn or get_settings().pg_dsn)
    try:
        with Session(engine, expire_on_commit=False) as session:
            project = session.scalar(
                select(Project).where(Project.key == DEMO_PROJECT_KEY)
            )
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


if __name__ == "__main__":
    print(ensure_demo_project())
