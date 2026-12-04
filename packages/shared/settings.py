"""配置：单一来源，全部走环境变量（前缀 GDC_），本地从 .env 读取。

字段命名对齐第 15.6 章配置清单；Demo 阶段只保留真正用得上的项，
其余（对象存储、向量检索等）等对应步骤再加，避免"配置先行、代码未到"。
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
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

    # 检索与上下文预算（第六步）：Demo 只做符号 + 关键词两路
    retrieval_enabled: bool = True
    # 融合后最多带几个候选片段进装配；N1 场景配额见 10.5.7
    retrieval_top_k: int = Field(default=8, ge=1, le=50)
    # 片段预算（不含输出预留）；装不下按 P3 → P2 → P1 裁剪并记录
    context_budget_tokens: int = Field(default=140, ge=32)
    # 单文件索引上限，挡住资源/日志等大文件
    index_max_file_bytes: int = Field(default=512_000, ge=1024)

    # 评审与门禁（第七步）：warning 超过阈值才给 conditional（第 7.6.2 章）
    review_warning_threshold: int = Field(default=5, ge=0, le=100)

    # 提交与 PR（第八步）：提交只写本地裸仓库，不碰真实仓库（第 16.3 章）
    commit_bare_repo_dir: Path = Path("./data/demo-repo.git")
    commit_base_branch: str = "main"
    # 分支名 version 段；真实系统取 projects.current_version
    commit_default_version: str = "0.1.0"
    commit_author_name: str = "GDC Demo"
    commit_author_email: str = "demo@gdc.local"
    # H8 大文件阈值：补丁超过上限即阻断
    commit_max_patch_bytes: int = Field(default=2_000_000, ge=1024)

    # 模型：Demo 默认 Mock，真实模型是可选展示路径（ADR-89）
    model_mock: bool = True
    # OpenAI 兼容网关，填到 /v1 为止；代码会拼 /chat/completions
    model_gateway_url: str = ""
    model_default: str = "gpt-4.1"
    model_api_key: str = ""
    model_timeout_s: int = 120
    # 输出不合格时的修正次数（不含首答）；第 16.2 章要求 2 次
    model_json_retries: int = Field(default=2, ge=0, le=5)
    # 部分本地网关不认 response_format，可关掉；Schema 仍在提示词里
    model_json_mode: bool = True
    # 网关不可达/限流/5xx 时回退 Mock，保证离线演示能跑完
    model_fallback_mock: bool = True


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
