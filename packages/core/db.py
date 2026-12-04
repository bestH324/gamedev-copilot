"""数据库基座：async engine / session 工厂 / 声明基类。

Demo 用 PG16 单实例（第 16 章），连接串统一走 GDC_PG_DSN。
engine 延迟创建：进程启动不连库，DB 没起也不影响 /health 存活探针。
"""

import asyncio
import logging
from collections.abc import AsyncIterator

from sqlalchemy import MetaData, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from shared.settings import get_settings

logger = logging.getLogger(__name__)

# 约束命名统一，迁移里不出现 PG 自动生成的随机名（第 15.2 章）
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """所有表模型的声明基类，Alembic 的 target_metadata 来源。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_async_engine(
            settings.pg_dsn,
            echo=settings.pg_echo,
            pool_size=settings.pg_pool_size,
            pool_pre_ping=True,
        )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(get_engine(), expire_on_commit=False)
    return _session_factory


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI 依赖：一个请求一个 session。"""
    async with get_session_factory()() as session:
        yield session


async def ping_database(timeout_s: float = 2.0) -> bool:
    """轻量连通性检查；任何异常都按"不可用"处理，不向上抛。"""
    try:
        async with get_engine().connect() as conn:
            await asyncio.wait_for(conn.execute(text("SELECT 1")), timeout=timeout_s)
        return True
    except Exception as exc:  # noqa: BLE001 - 健康检查必须兜住全部异常
        logger.warning("database ping failed: %s", exc)
        return False


async def dispose_engine() -> None:
    """进程退出时释放连接池。"""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None
