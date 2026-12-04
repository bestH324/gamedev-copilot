"""GDC 命令行入口（第 16.2 章第四步）。

第四步只开一个命令：`gdc task run <task_id>`。
它按 N1 → N2 → N6 顺序执行代码链路，产物落 `./data/artifacts/{task_id}/`，
事件由执行器写进 `task_events`；界面在第九步接。
"""

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from uuid import UUID

from chain.codegen import ChainRun, run_codegen_chain
from chain.executor import NodeExecutionError
from core.artifacts import LocalArtifactStore
from core.db import dispose_engine
from core.errors import TaskNotFound
from core.model_client import ModelNotConfigured, create_model_client
from core.statestore import StateStore
from shared.logging import setup_logging
from shared.settings import Settings, get_settings

PATCH_NAME = "patch.diff"


def _uuid_arg(raw: str) -> UUID:
    try:
        return UUID(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"不是合法 UUID：{raw}") from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gdc",
        description="GameDev Copilot 本地 Demo 命令行",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    task = subparsers.add_parser("task", help="任务操作")
    task_subparsers = task.add_subparsers(dest="task_command", required=True)

    run = task_subparsers.add_parser("run", help="顺序执行 N1/N2/N6 代码链路")
    run.add_argument("task_id", type=_uuid_arg, help="任务 UUID")
    return parser


def _configure_stdio() -> None:
    """Windows 管道/重定向默认用 GBK，会把 ✓ 打崩；统一按 UTF-8 输出。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue


def main(argv: Sequence[str] | None = None) -> int:
    _configure_stdio()

    # Windows 默认 ProactorEventLoop 不支持 psycopg 异步，入口处统一换掉
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

    parser = build_parser()
    args = parser.parse_args(argv)

    settings = get_settings()
    setup_logging(settings.log_level)

    if args.command == "task" and args.task_command == "run":
        return asyncio.run(_run_task(args.task_id, settings))

    parser.error("未知命令")  # pragma: no cover - argparse 已拦住
    return 2


async def _run_task(task_id: UUID, settings: Settings) -> int:
    store = StateStore()
    artifacts = LocalArtifactStore(settings.artifacts_dir)
    try:
        model = create_model_client(settings)
        report = await run_codegen_chain(
            task_id,
            store=store,
            model=model,
            artifacts=artifacts,
        )
    except TaskNotFound as exc:
        print(f"任务不存在：{exc}", file=sys.stderr)
        return 2
    except ModelNotConfigured as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except NodeExecutionError as exc:
        print(str(exc), file=sys.stderr)
        print("任务状态 FAILED；修复后重新执行 gdc task run <task_id>", file=sys.stderr)
        return 1
    finally:
        await dispose_engine()

    _print_report(report, settings)
    return 0


def _print_report(report: ChainRun, settings: Settings) -> None:
    print(f"任务    {report.task_id}")
    print(f"TraceID {report.trace_id}")

    if report.skipped:
        print("N1/N2/N6 已全部完成，跳过执行（事件幂等保护）")
    else:
        for record in report.nodes:
            token_note = ""
            if "tokens_in" in record.metrics:
                token_note = (
                    f"  tokens={record.metrics['tokens_in']}"
                    f"/{record.metrics['tokens_out']}"
                )
            print(
                f"✓ {record.node_id} {record.title}  "
                f"{record.duration_ms}ms  attempt={record.attempts}{token_note}"
            )
            print(f"    {record.summary}")
            if record.metrics.get("model_fallback"):
                print("    ⚠ 模型网关不可用，N2 已回退 Mock（原因见 N2 事件 facts）")

    print(f"状态    {report.state.value}（代码链路完成；提交与 PR 在第八步）")

    patch_path = settings.artifacts_dir / str(report.task_id) / PATCH_NAME
    if patch_path.exists():
        resolved = patch_path.resolve()
        print(f"patch   {resolved}")
        relative = os.path.relpath(resolved, settings.demo_repo_dir.resolve())
        target = f"{settings.demo_repo_dir.as_posix()}"
        print(f"验证    cd {target} && git apply --check {relative}")
    elif report.patch_ref is not None:
        print(f"patch   引用 {report.patch_ref}，但本地文件不存在")


if __name__ == "__main__":
    raise SystemExit(main())
