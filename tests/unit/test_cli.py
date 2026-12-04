"""CLI 参数解析测试：`gdc task run <uuid>` / `gdc review ...` 契约。"""

from pathlib import Path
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


def test_parser_accepts_review_run() -> None:
    args = build_parser().parse_args(["review", "run", str(TASK_ID)])

    assert args.command == "review"
    assert args.review_command == "run"
    assert args.task_id == TASK_ID


def test_parser_accepts_review_check(tmp_path: Path) -> None:
    patch = tmp_path / "patch.diff"
    patch.write_text("diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n")

    args = build_parser().parse_args(["review", "check", "--patch", str(patch)])

    assert args.command == "review"
    assert args.review_command == "check"
    assert args.patch == patch


def test_parser_accepts_commit_run(tmp_path: Path) -> None:
    patch = tmp_path / "patch.diff"
    patch.write_text("diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n")

    args = build_parser().parse_args(
        [
            "commit",
            "run",
            str(TASK_ID),
            "--patch",
            str(patch),
            "--type",
            "feat",
            "--version",
            "1.2.3",
        ]
    )

    assert args.command == "commit"
    assert args.commit_command == "run"
    assert args.task_id == TASK_ID
    assert args.patch == patch
    assert args.commit_type == "feat"
    assert args.version == "1.2.3"


def test_parser_rejects_unknown_commit_type() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["commit", "run", str(TASK_ID), "--type", "wip"])


def test_parser_accepts_metrics_commands() -> None:
    parser = build_parser()

    show = parser.parse_args(["metrics", "show", "--window", "24h"])
    assert show.command == "metrics"
    assert show.metrics_command == "show"
    assert show.window == "24h"

    attribute = parser.parse_args(
        ["metrics", "attribute", "task.success_rate", "--project-id", str(TASK_ID)]
    )
    assert attribute.metric_id == "task.success_rate"
    assert attribute.project_id == TASK_ID


def test_parser_rejects_unknown_metric_id() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["metrics", "attribute", "unknown.metric"])


def test_parser_accepts_golden_run(tmp_path: Path) -> None:
    args = build_parser().parse_args(["golden", "run", "--set", str(tmp_path / "gs.json")])

    assert args.command == "golden"
    assert args.golden_command == "run"
    assert args.set == tmp_path / "gs.json"


def test_golden_run_command_passes(capsys: pytest.CaptureFixture[str]) -> None:
    from cli.main import main

    assert main(["golden", "run"]) == 0
    output = capsys.readouterr().out
    assert "5/5 通过" in output
    assert "gs-05" in output

