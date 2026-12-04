"""配置：单一来源，全部走环境变量（前缀 GDC_），本地从 .env 读取。

字段命名对齐第 15.6 章配置清单；Demo 阶段只保留真正用得上的项，
其余（对象存储、向量检索等）等对应步骤再加，避免"配置先行、代码未到"。
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="GDC_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # 基础
    env: Literal["dev", "staging", "prod"] = "dev"
    api_host: str = "127.0.0.1"
    api_port: int = 8080
    log_level: str = "info"

    # 数据库（Demo 单实例 PG16）
    pg_dsn: str = "postgresql+psycopg://postgres:gdc@localhost:5432/gdc"
    pg_pool_size: int = 5
    pg_echo: bool = False

    # 产物：本地目录替代 MinIO（第 16 章）
    artifacts_dir: Path = Path("./data/artifacts")
    # Demo 目标仓库：只接收 patch，不碰真实仓库（第 16.3 章）
    demo_repo_dir: Path = Path("./data/demo-repo")

    # 模型：Demo 默认 Mock，真实模型是可选展示路径（ADR-89）
    model_mock: bool = True
    model_gateway_url: str = ""
    model_default: str = "gpt-4.1"
    model_api_key: str = ""
    model_timeout_s: int = 120


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
