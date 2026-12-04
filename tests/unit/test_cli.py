"""CLI 参数解析测试：`gdc task run <uuid>` 契约。"""

from uuid import UUID

import pytest

from cli.main import build_parser

TASK_ID = UUID("8c1d2a44-5e6f-4a0b-9d21-c3b7e8f0a412")


def test_parser_accepts_task_run() -> None:
    args = build_parser().parse_args(["task", "run", str(TASK_ID)])

    assert args.command == "task"
    assert args.task_command == "run"
    assert args.task_id == TASK_ID


def test_parser_rejects_bad_uuid() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["task", "run", "not-a-uuid"])


def test_parser_requires_subcommand() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args([])
