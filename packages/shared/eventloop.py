"""事件循环工厂。

Windows 默认的 ProactorEventLoop 不支持 psycopg 的异步模式，会报
"Psycopg cannot use the 'ProactorEventLoop' to run in async mode"。
uvicorn 会显式传入 loop_factory（优先于 policy），所以从外部注入：

    uvicorn api.main:app --loop shared.eventloop:selector_loop_factory

uvicorn 对自定义路径的处理是"直接当作 loop factory 使用"（无参调用、
返回事件循环实例），因此这里的签名必须是无参函数。
Linux/macOS 不需要这个参数（默认就是 selector 语义）。
"""

import asyncio
import sys


def selector_loop_factory() -> asyncio.AbstractEventLoop:
    if sys.platform == "win32":
        return asyncio.SelectorEventLoop()
    return asyncio.new_event_loop()
