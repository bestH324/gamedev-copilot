"""日志：进程级一次配置，格式里固定带时间、级别、logger 名。

TraceID 在后续事件层接入时以 contextvar 注入（第 5 章），这里先留结构。
"""

import logging

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s %(message)s"
_DATEFMT = "%Y-%m-%dT%H:%M:%S%z"


def setup_logging(level: str = "info") -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format=_FORMAT,
        datefmt=_DATEFMT,
        force=True,
    )
