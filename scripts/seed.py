"""本地 Demo 种子：确保 demo 项目与 demo 目标仓库存在。

创建任务需要一个 projects 行；Demo 单用户，种子脚本只建一个 demo 项目。
目标仓库只用于第四步验证 `git apply` 与第八步提交链路演示，不是真实仓库。
用法：python scripts/seed.py   # 打印项目 id 与目标仓库路径
"""

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from core.demo_project import ensure_demo_repo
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


def main() -> None:
    settings = get_settings()
    project_id = ensure_demo_project()
    repo = ensure_demo_repo(settings.demo_repo_dir)
    print(project_id)
    print(f"demo-repo: {repo}")


if __name__ == "__main__":
    main()
