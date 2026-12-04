"""平台接口：健康检查与版本（第 15.5.2 章「平台」组）。

/health 是存活探针，不依赖任何外部组件；/v1/health 额外检查数据库。
"""

from datetime import UTC, datetime

from fastapi import APIRouter

from api.schemas import HealthChecks, HealthResponse, VersionResponse
from core.db import ping_database
from shared import __version__
from shared.settings import get_settings

router = APIRouter(tags=["platform"])


def _now() -> datetime:
    return datetime.now(UTC)


@router.get("/health", response_model=HealthResponse, summary="存活探针")
async def health() -> HealthResponse:
    settings = get_settings()
    return HealthResponse(
        status="ok",
        service="gdc-api",
        version=__version__,
        env=settings.env,
        time=_now(),
    )


@router.get("/v1/health", response_model=HealthResponse, summary="健康检查（含依赖）")
async def health_with_checks() -> HealthResponse:
    settings = get_settings()
    database_ok = await ping_database()
    return HealthResponse(
        status="ok" if database_ok else "degraded",
        service="gdc-api",
        version=__version__,
        env=settings.env,
        checks=HealthChecks(database="ok" if database_ok else "down"),
        time=_now(),
    )


@router.get("/v1/version", response_model=VersionResponse, summary="版本与契约版本")
async def version() -> VersionResponse:
    return VersionResponse(api="v1", app_version=__version__)
