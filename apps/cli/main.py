"""GDC 命令行入口（第 16.2 章第四步起）。

`gdc task run <task_id>`：按 N1 → N2 → N6 顺序执行代码链路，产物落
`./data/artifacts/{task_id}/`，事件由执行器写进 `task_events`。
第六步新增 `gdc index build`：tree-sitter 索引 demo 目标仓库，
`task run` 的 N1 会用它做两路召回（不可用时回退写死上下文）。
"""

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from chain.codegen import ChainRun, run_codegen_chain
from chain.executor import NodeExecutionError
from core.artifacts import LocalArtifactStore
from core.db import dispose_engine, get_session_factory
from core.demo_project import ensure_demo_repo
from core.errors import TaskNotFound
from core.indexer import DbCodeIndexer
from core.model_client import ModelNotConfigured, create_model_client
from core.models import Project
from core.retrieval import Retriever
from core.statestore import StateStore
from shared.logging import setup_logging
from shared.settings import Settings, get_settings

PATCH_NAME = "patch.diff"
CONTEXT_NAME = "context.json"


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

    index = subparsers.add_parser("index", help="代码索引操作")
    index_subparsers = index.add_subparsers(dest="index_command", required=True)
    build = index_subparsers.add_parser("build", help="tree-sitter 重建项目索引")
    build.add_argument(
        "--root",
        type=Path,
        default=None,
        help="目标仓库根目录（默认 GDC_DEMO_REPO_DIR）",
    )
    build.add_argument(
        "--project-id",
        type=_uuid_arg,
        default=None,
        help="项目 UUID（默认 key=demo 的种子项目）",
    )
    build.add_argument("--force", action="store_true", help="忽略 sha 比对，强制重建")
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

    if args.command == "index" and args.index_command == "build":
        return asyncio.run(_build_index(args, settings))

    parser.error("未知命令")  # pragma: no cover - argparse 已拦住
    return 2


def _make_retriever(settings: Settings) -> Retriever | None:
    if not settings.retrieval_enabled:
        return None
    return Retriever(
        DbCodeIndexer(max_file_bytes=settings.index_max_file_bytes),
        settings.demo_repo_dir,
        budget_tokens=settings.context_budget_tokens,
        top_k=settings.retrieval_top_k,
    )


async def _build_index(args: argparse.Namespace, settings: Settings) -> int:
    root = Path(args.root) if args.root is not None else settings.demo_repo_dir
    if args.root is None:
        # 默认目标仓库由种子初始化；自定义 --root 时不动用户目录
        ensure_demo_repo(root)
    try:
        project_id = args.project_id or await _demo_project_id()
        indexer = DbCodeIndexer(max_file_bytes=settings.index_max_file_bytes)
        stats = await indexer.ensure_indexed(project_id, root, force=args.force)
    except Exception as exc:  # noqa: BLE001 - CLI 统一打印可读错误
        print(f"索引失败：{exc}", file=sys.stderr)
        return 1
    finally:
        await dispose_engine()

    print(f"项目    {stats.project_id}")
    print(f"仓库    {stats.root}")
    print(
        f"结果    {'重建' if stats.changed else '未变化（sha 一致，跳过）'}"
        f"  文件={stats.files} 符号={stats.symbols}"
        f"  索引版本={stats.index_ver or '<空>'}"
        f"  耗时={stats.duration_ms}ms"
    )
    if stats.parse_errors:
        print(f"警告    {len(stats.parse_errors)} 个文件语法有错误，已尽力索引：")
        for path in stats.parse_errors[:10]:
            print(f"        {path}")
    return 0


async def _demo_project_id() -> UUID:
    async with get_session_factory()() as session:
        project_id = await session.scalar(
            select(Project.id).where(Project.key == "demo")
        )
    if project_id is None:
        raise RuntimeError("找不到 key=demo 的项目，请先执行 python scripts/seed.py")
    return project_id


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
            retriever=_make_retriever(settings),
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
            if record.node_id == "N1":
                print(
                    f"    预算 {record.metrics.get('tokens_est', 0)} tok"
                    f"，裁剪 {record.metrics.get('context_dropped', 0)} 段"
                    f"，检索 {record.metrics.get('retrieval_elapsed_ms', 0)}ms"
                )
            if record.metrics.get("model_fallback"):
                print("    ⚠ 模型网关不可用，N2 已回退 Mock（原因见 N2 事件 facts）")

    print(f"状态    {report.state.value}（代码链路完成；提交与 PR 在第八步）")

    context_path = settings.artifacts_dir / str(report.task_id) / CONTEXT_NAME
    if context_path.exists():
        print(f"上下文  {context_path.resolve()}")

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
