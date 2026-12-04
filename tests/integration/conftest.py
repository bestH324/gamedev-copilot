"""集成测试共享夹具：重建独立测试库 gdc_test，并迁移到 head。

所有集成测试共用同一个库；数据隔离靠每个用例用唯一 key / id。
"""

import os
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import make_url

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_DSN = os.getenv(
    "GDC_TEST_PG_DSN",
    "postgresql+psycopg://postgres:gdc@localhost:5432/gdc_test",
)


@pytest.fixture(scope="session")
def migrated_db() -> Iterator[str]:
    url = make_url(TEST_DSN)
    dbname = url.database
    assert dbname, "测试 DSN 必须带库名"

    try:
        with psycopg.connect(
            host=url.host,
            port=url.port,
            user=url.username,
            password=url.password,
            dbname="postgres",
            autocommit=True,
            connect_timeout=3,
        ) as conn:
            conn.execute(
                psycopg.sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    psycopg.sql.Identifier(dbname)
                )
            )
            conn.execute(
                psycopg.sql.SQL("CREATE DATABASE {}").format(
                    psycopg.sql.Identifier(dbname)
                )
            )
    except psycopg.OperationalError as exc:
        pytest.skip(f"本地 PostgreSQL 不可用：{exc}")

    config = Config(str(REPO_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", TEST_DSN)
    command.upgrade(config, "head")

    yield TEST_DSN
