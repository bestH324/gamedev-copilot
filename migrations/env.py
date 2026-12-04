"""Alembic 环境：连接串与 metadata 都从代码里取，配置文件不存 DSN。"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

import core.models  # noqa: F401  # 导入以把表注册到 Base.metadata
from core.db import Base
from shared.settings import get_settings

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    # 测试/脚本可用 config.set_main_option("sqlalchemy.url", ...) 覆盖
    return config.get_main_option("sqlalchemy.url") or get_settings().pg_dsn


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(_database_url(), poolclass=pool.NullPool)

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
