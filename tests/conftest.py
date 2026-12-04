"""测试环境准备：Windows 下 psycopg 异步需要 SelectorEventLoop。

pytest 与 TestClient 都用 asyncio 的默认 policy 建循环，
所以在收集阶段就把 policy 换掉，后续 DB 用例才能跑。
"""

import asyncio
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]
