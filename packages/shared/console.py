"""控制台编码：Windows 控制台默认 GBK，直接把中文/✓ 打到管道里会崩。

脚本入口统一调一次 `configure_stdio()`，输出固定 UTF-8；
不想改全局时也可以用 `PYTHONIOENCODING=utf-8` 或 `python -X utf8`。
"""

import sys


def configure_stdio() -> None:
    """把 stdout / stderr 切到 UTF-8，失败时保持原样（不影响主流程）。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue
