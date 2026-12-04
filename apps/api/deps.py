"""API 依赖：路由只拿到 StateStore 入口，测试可整体替换。"""

from core.statestore import StateStore


def get_state_store() -> StateStore:
    return StateStore()
