"""FastAPI 入口：装配应用、注册路由、管理生命周期。

启动命令（第 15.7 章）：uvicorn api.main:app --reload
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from api.errors import install_error_handlers
from api.routers import commits, health, retrieve, reviews, tasks
from core.db import dispose_engine
from shared import __version__
from shared.logging import setup_logging
from shared.settings import get_settings

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    settings.artifacts_dir.mkdir(parents=True, exist_ok=True)
    logger.info(
        "gdc-api started env=%s artifacts=%s",
        settings.env,
        settings.artifacts_dir.resolve(),
    )
    yield
    await dispose_engine()
    logger.info("gdc-api stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings.log_level)

    app = FastAPI(
        title="GameDev Copilot API",
        description="需求 → 装配 → 生成 → 评审 → 提交 → PR 的本地 Demo API",
        version=__version__,
        lifespan=lifespan,
    )
    app.include_router(health.router)
    app.include_router(tasks.router)
    app.include_router(retrieve.router)
    app.include_router(reviews.router)
    app.include_router(commits.router)
    install_error_handlers(app)

    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        return {
            "service": "gdc-api",
            "version": __version__,
            "docs": "/docs",
            "health": "/health",
        }

    return app


app = create_app()
