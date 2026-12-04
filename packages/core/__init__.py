"""核心层：任务模型、状态机、事件、回滚（第 5 章）。

本步只落数据库基座（engine / session / Base），三张表与 StateStore 在下一步加。
"""

from core.db import Base, dispose_engine, get_engine, get_session, get_session_factory

__all__ = [
    "Base",
    "dispose_engine",
    "get_engine",
    "get_session",
    "get_session_factory",
]
