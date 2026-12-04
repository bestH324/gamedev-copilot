"""GDC 命令行入口（第 16.2 章第四步起）。

`gdc task run <task_id>`：按 N1 → N2 → N6 顺序执行代码链路，产物落
`./data/artifacts/{task_id}/`，事件由执行器写进 `task_events`。
第六步新增 `gdc index build`：tree-sitter 索引 demo 目标仓库，
`task run` 的 N1 会用它做两路召回（不可用时回退写死上下文）。
第八步新增 `gdc commit run`：G1 分支 → G3 消息 → G4 提交 → G6 PR，
提交只写 `data/demo-repo.git`，不碰真实仓库。
"""

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select

from chain.codegen import ChainRun, run_codegen_chain
from chain.commit import CommitRun, run_commit_chain
from chain.executor import NodeExecutionError
from chain.review import ReviewRun, review_patch_offline, run_review_chain
from core.artifacts import LocalArtifactStore
from core.attribution import AttributionReport, attribute
from core.commit import CommitOptions, workspace_from_settings
from core.db import dispose_engine, get_session_factory
from core.demo_project import ensure_demo_repo
from core.errors import (
    CommitBlockedError,
    CommitHookError,
    CommitInputError,
    GoldenSetError,
    ReviewInputError,
    TaskNotFound,
)
from core.gate import GateResult
from core.golden import GoldenRun, load_golden_set, run_golden_set
from core.indexer import DbCodeIndexer
from core.metric_store import MetricStore
from core.metrics import (
    MetricsSnapshot,
    build_metric_values,
    build_snapshot,
    format_value,
    parse_window,
)
from core.model_client import ModelNotConfigured, create_model_client
from core.models import Project
from core.retrieval import Retriever
from core.review import ReviewReport
from core.statestore import StateStore
from shared.console import configure_stdio
from shared.enums import CommitType, GateVerdict, MetricId, MetricStatus
from shared.logging import setup_logging
from shared.settings import Settings, get_settings

PATCH_NAME = "patch.diff"
CONTEXT_NAME = "context.json"
REPORT_NAME = "review.json"
GATE_NAME = "gate.json"
PR_NAME = "PR.md"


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

    review = subparsers.add_parser("review", help="评审与门禁操作")
    review_subparsers = review.add_subparsers(dest="review_command", required=True)
    review_run = review_subparsers.add_parser("run", help="跑 R1/R2/R6 与 G2 门禁")
    review_run.add_argument("task_id", type=_uuid_arg, help="任务 UUID")
    review_check = review_subparsers.add_parser(
        "check", help="离线检查一个 patch（不写事件/产物）"
    )
    review_check.add_argument("--patch", type=Path, required=True, help="统一 diff 文件")
    review_check.add_argument(
        "--warning-threshold",
        type=int,
        default=None,
        help="warning 超过该值给 conditional（默认取配置）",
    )

    commit = subparsers.add_parser("commit", help="提交与 PR 操作")
    commit_subparsers = commit.add_subparsers(dest="commit_command", required=True)
    commit_run = commit_subparsers.add_parser(
        "run", help="G1 分支 → G3 消息 → G4 提交 → G6 PR"
    )
    commit_run.add_argument("task_id", type=_uuid_arg, help="任务 UUID")
    commit_run.add_argument(
        "--patch",
        type=Path,
        default=None,
        help="用指定 diff 代替 N6 产物（需先对同一补丁跑过评审）",
    )
    commit_run.add_argument(
        "--type",
        dest="commit_type",
        choices=[item.value for item in CommitType],
        default=None,
        help="覆盖提交类型（默认按需求关键词推断）",
    )
    commit_run.add_argument(
        "--version",
        default=None,
        help="覆盖分支 version 段（默认取 GDC_COMMIT_DEFAULT_VERSION）",
    )

    metrics = subparsers.add_parser("metrics", help="指标与归因（第十步）")
    metrics_subparsers = metrics.add_subparsers(dest="metrics_command", required=True)
    metrics_show = metrics_subparsers.add_parser("show", help="看四个核心指标与上周基线")
    _add_window_args(metrics_show)
    metrics_record = metrics_subparsers.add_parser(
        "record", help="把窗口指标写入 metric_records"
    )
    _add_window_args(metrics_record)
    metrics_attr = metrics_subparsers.add_parser(
        "attribute", help="对异常指标做四层归因"
    )
    metrics_attr.add_argument(
        "metric_id",
        choices=[item.value for item in MetricId],
        help="指标 ID（例如 task.success_rate）",
    )
    _add_window_args(metrics_attr)

    golden = subparsers.add_parser("golden", help="Golden Set 回归")
    golden_subparsers = golden.add_subparsers(dest="golden_command", required=True)
    golden_run = golden_subparsers.add_parser("run", help="跑 5 个 Golden 用例")
    golden_run.add_argument(
        "--set",
        type=Path,
        default=None,
        help="Golden Set 清单路径（默认 examples/golden/golden_set.json）",
    )
    return parser


def _add_window_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--window", default="7d", help="窗口：7d / 24h（默认 7d）")
    parser.add_argument(
        "--project-id",
        type=_uuid_arg,
        default=None,
        help="项目 UUID（默认全部项目；record 用 key=demo 的项目）",
    )


def main(argv: Sequence[str] | None = None) -> int:
    configure_stdio()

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

    if args.command == "review" and args.review_command == "run":
        return asyncio.run(_run_review(args.task_id, settings))

    if args.command == "review" and args.review_command == "check":
        return _review_check(args, settings)

    if args.command == "commit" and args.commit_command == "run":
        return asyncio.run(_run_commit(args, settings))

    if args.command == "metrics" and args.metrics_command == "show":
        return asyncio.run(_run_metrics_show(args))

    if args.command == "metrics" and args.metrics_command == "record":
        return asyncio.run(_run_metrics_record(args))

    if args.command == "metrics" and args.metrics_command == "attribute":
        return asyncio.run(_run_metrics_attribute(args))

    if args.command == "golden" and args.golden_command == "run":
        return _run_golden(args)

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


async def _run_review(task_id: UUID, settings: Settings) -> int:
    store = StateStore()
    artifacts = LocalArtifactStore(settings.artifacts_dir)
    try:
        result = await run_review_chain(
            task_id,
            store=store,
            artifacts=artifacts,
            warning_threshold=settings.review_warning_threshold,
        )
    except TaskNotFound as exc:
        print(f"任务不存在：{exc}", file=sys.stderr)
        return 2
    except ReviewInputError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        await dispose_engine()

    _print_review(result, settings)
    if result.gate is not None and result.gate.verdict is GateVerdict.BLOCK:
        return 1
    return 0


def _review_check(args: argparse.Namespace, settings: Settings) -> int:
    path: Path = args.patch
    if not path.exists():
        print(f"补丁不存在：{path}", file=sys.stderr)
        return 2
    try:
        patch = path.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"读取补丁失败：{exc}", file=sys.stderr)
        return 2

    threshold = (
        args.warning_threshold
        if args.warning_threshold is not None
        else settings.review_warning_threshold
    )
    try:
        scope, _, report, gate = review_patch_offline(
            patch,
            task_id=UUID(int=0),
            trace_id="GDC-LOCAL",
            warning_threshold=threshold,
        )
    except Exception as exc:  # noqa: BLE001 - CLI 统一打印可读错误
        print(f"评审失败：{exc}", file=sys.stderr)
        return 2

    print(f"patch   {path.resolve()}")
    print(f"范围    {len(scope.files)} 个文件，可评审 {scope.reviewed} 个")
    _print_review_body(report, gate)
    return 1 if gate.verdict is GateVerdict.BLOCK else 0


def _print_review(result: ReviewRun, settings: Settings) -> None:
    print(f"任务    {result.task_id}")
    print(f"TraceID {result.trace_id}")

    if result.skipped:
        print("评审与门禁已完成，跳过执行（review_hash 一致）")
    else:
        for record in result.nodes:
            mark = {
                "blocked": "✗",
                "warning": "⚠",
                "failed": "✗",
            }.get(record.status, "✓")
            print(
                f"{mark} {record.node_id} {record.title}  "
                f"{record.duration_ms}ms  attempt={record.attempts}"
            )
            print(f"    {record.summary}")

    if result.report is not None:
        _print_review_body(result.report, result.gate)

    report_path = settings.artifacts_dir / str(result.task_id) / REPORT_NAME
    if report_path.exists():
        print(f"报告    {report_path.resolve()}")
    gate_path = settings.artifacts_dir / str(result.task_id) / GATE_NAME
    if gate_path.exists():
        print(f"门禁    {gate_path.resolve()}")


def _print_review_body(report: ReviewReport, gate: GateResult | None) -> None:
    print(
        f"评审    {report.verdict.value}  "
        f"severe={report.stats.severe} warning={report.stats.warning} "
        f"suggestion={report.stats.suggestion}"
    )
    print(f"hash    {report.review_hash}")
    for issue in report.issues:
        print(
            f"  {issue.id} [{issue.severity.value}] "
            f"{issue.file}:{issue.line} {issue.rule_id}"
        )
        print(f"      {issue.message}")

    if gate is None:
        return
    print(
        f"门禁    {gate.verdict.value}  "
        f"review_hash={gate.review_hash} current_hash={gate.current_hash}"
    )
    for name, check in gate.checks.items():
        details = json.dumps(check.details, ensure_ascii=False)
        print(f"  {name:<20} {check.status.value:<6} {details}")
    for blocking in gate.blocking_issues:
        print(f"  阻断  [{blocking.check}] {blocking.message}")
        if blocking.file:
            print(f"        {blocking.file}:{blocking.line or 0}")


async def _run_commit(args: argparse.Namespace, settings: Settings) -> int:
    patch_text: str | None = None
    if args.patch is not None:
        path: Path = args.patch
        if not path.exists():
            print(f"补丁不存在：{path}", file=sys.stderr)
            return 2
        try:
            patch_text = path.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"读取补丁失败：{exc}", file=sys.stderr)
            return 2

    options = CommitOptions(
        version=args.version,
        commit_type=CommitType(args.commit_type) if args.commit_type else None,
    )
    store = StateStore()
    artifacts = LocalArtifactStore(settings.artifacts_dir)
    try:
        result = await run_commit_chain(
            args.task_id,
            store=store,
            artifacts=artifacts,
            workspace=workspace_from_settings(),
            options=options,
            patch_text=patch_text,
        )
    except TaskNotFound as exc:
        print(f"任务不存在：{exc}", file=sys.stderr)
        return 2
    except CommitBlockedError as exc:
        print(str(exc), file=sys.stderr)
        for message in exc.blocking:
            print(f"  阻断  {message}", file=sys.stderr)
        print("门禁未放行：修复评审问题后重新执行 gdc review run", file=sys.stderr)
        return 1
    except CommitInputError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except NodeExecutionError as exc:
        print(str(exc), file=sys.stderr)
        if isinstance(exc.cause, CommitHookError):
            for hook in exc.cause.failed:
                print(f"  钩子  {hook} 未通过", file=sys.stderr)
            print("本次提交已回滚：分支未前进，工作区未改动", file=sys.stderr)
        else:
            print("任务状态 FAILED；修复后重新执行 gdc commit run <task_id>", file=sys.stderr)
        return 1
    finally:
        await dispose_engine()

    _print_commit(result, settings)
    return 0


def _print_commit(result: CommitRun, settings: Settings) -> None:
    print(f"任务    {result.task_id}")
    print(f"TraceID {result.trace_id}")

    if result.skipped:
        print("提交与 PR 已完成，跳过执行（补丁 hash 与提交一致）")
    else:
        for record in result.nodes:
            mark = {
                "blocked": "✗",
                "warning": "⚠",
                "failed": "✗",
            }.get(record.status, "✓")
            print(
                f"{mark} {record.node_id} {record.title}  "
                f"{record.duration_ms}ms  attempt={record.attempts}"
            )
            print(f"    {record.summary}")

    print(f"状态    {result.state.value}")
    if result.branch is not None:
        print(f"分支    {result.branch}")
    if result.commit is not None:
        commit = result.commit
        print(f"提交    {commit.commit_sha}（base {commit.base_sha[:7]}）")
        first_line = commit.message.splitlines()[0] if commit.message else ""
        print(f"消息    {first_line}")
        passed = sum(1 for item in commit.hooks if item.status.value == "pass")
        skipped = sum(1 for item in commit.hooks if item.status.value == "skipped")
        failed = sum(1 for item in commit.hooks if item.status.value == "failed")
        print(
            f"钩子    pass {passed} / skipped {skipped} / failed {failed}"
            f"（H1–H9，失败不产生提交）"
        )
    if result.pr is not None:
        print(f"PR      {result.pr.pr_id}  {result.pr.title}")
        print(f"回滚    {result.pr.rollback_command}")

    pr_path = settings.artifacts_dir / str(result.task_id) / PR_NAME
    if pr_path.exists():
        print(f"PR 文件 {pr_path.resolve()}")
    if result.commit is not None:
        workspace = workspace_from_settings()
        print(
            f"验证    git --git-dir={workspace.bare_repo.as_posix()}"
            f" log --all --grep={result.trace_id}"
        )


async def _demo_project_id() -> UUID:
    async with get_session_factory()() as session:
        project_id = await session.scalar(
            select(Project.id).where(Project.key == "demo")
        )
    if project_id is None:
        raise RuntimeError("找不到 key=demo 的项目，请先执行 python scripts/seed.py")
    return project_id


def _window_or_error(raw: str) -> tuple[datetime, datetime] | None:
    try:
        return parse_window(raw)
    except ValueError as exc:
        print(f"窗口不合法：{exc}", file=sys.stderr)
        return None


async def _metrics_snapshot(
    args: argparse.Namespace,
) -> tuple[MetricsSnapshot, Any, Any] | None:
    bounds = _window_or_error(args.window)
    if bounds is None:
        return None
    start, end = bounds
    store = MetricStore()
    try:
        window = await store.compute_window(
            start, end, project_id=args.project_id
        )
        baseline = await store.baseline(start, end, project_id=args.project_id)
    finally:
        await dispose_engine()
    values = build_metric_values(window, baseline)
    snapshot = build_snapshot(window, baseline, window_label=args.window)
    return snapshot, window, values


async def _run_metrics_show(args: argparse.Namespace) -> int:
    result = await _metrics_snapshot(args)
    if result is None:
        return 2
    snapshot, window, values = result
    print(f"窗口    {snapshot.window_label}  {snapshot.window_start} → {snapshot.window_end}")
    print(f"项目    {snapshot.project_id or '全部'}")
    success = sum(1 for item in window.traces if item.success)
    print(f"基线    {snapshot.baseline_source}（样本来自上一窗口或 metric_records）")
    print(f"任务    {snapshot.task_count} 条（成功 {success} 条）")
    print()
    print(f"{'指标':<24}{'当前':>10}{'上周':>10}{'变化':>10}  状态")
    for item in values:
        change = "—" if item.change is None else f"{item.change * 100:+.1f}%"
        print(
            f"{item.label:<24}"
            f"{format_value(item.value, item.unit):>10}"
            f"{format_value(item.baseline, item.unit):>10}"
            f"{change:>10}  {item.status.value}"
        )
    if snapshot.anomalies:
        print()
        print("异常    " + "、".join(item.label for item in snapshot.anomalies))
        print("        用 gdc metrics attribute <metric_id> 看四层归因")
    return 0


async def _run_metrics_record(args: argparse.Namespace) -> int:
    bounds = _window_or_error(args.window)
    if bounds is None:
        return 2
    start, end = bounds
    store = MetricStore()
    try:
        project_id = args.project_id or await _demo_project_id()
        records = await store.record_window(start, end, project_id=project_id)
    finally:
        await dispose_engine()
    print(f"项目    {project_id}")
    print(f"窗口    {start} → {end}")
    if not records:
        print("结果    窗口内没有样本，未写入 metric_records")
        return 0
    print(f"写入    {len(records)} 行 metric_records")
    order = {metric: position for position, metric in enumerate(MetricId)}
    for item in sorted(records, key=lambda row: order[row.metric_id]):
        print(
            f"  {item.metric_id.value:<40}"
            f"{format_value(item.value, item.unit):>10}  样本 {item.sample_size}"
        )
    return 0


async def _run_metrics_attribute(args: argparse.Namespace) -> int:
    result = await _metrics_snapshot(args)
    if result is None:
        return 2
    snapshot, window, values = result
    metric_id = MetricId(args.metric_id)
    metric = next(item for item in values if item.metric_id is metric_id)
    report = attribute(metric, window)
    _print_attribution(report)
    return 0 if report.status is MetricStatus.ANOMALY else 1


def _print_attribution(report: AttributionReport) -> None:
    print(f"指标    {report.metric_label}（{report.metric_id.value}）")
    print(f"异常    {report.anomaly_id}  状态 {report.status.value}")
    print(f"窗口    {report.window_start} → {report.window_end}")
    print(f"结论    {report.conclusion}")
    print()
    for layer in report.layers:
        print(f"[{layer.layer}] {layer.name}（置信度 {layer.confidence:.2f}）")
        print(f"  问题  {layer.question}")
        print(f"  结论  {layer.conclusion}")
        for evidence in layer.evidence[:3]:
            print(f"  证据  {evidence}")
        print()
    if report.root_causes:
        print("根因候选")
        for candidate in report.root_causes:
            print(
                f"  {candidate.code.value} {candidate.title}"
                f"（{candidate.confidence:.2f}）：{candidate.rationale}"
            )
            print(
                f"      动作 {candidate.action.type} → {candidate.action.target}；"
                f"验证：{candidate.action.verify}"
            )
    else:
        print("根因候选  无（未触发异常阈值）")


def _run_golden(args: argparse.Namespace) -> int:
    try:
        golden_set = load_golden_set(args.set) if args.set else load_golden_set()
        run: GoldenRun = run_golden_set(golden_set, set_path=args.set)
    except GoldenSetError as exc:
        print(f"Golden Set 错误：{exc}", file=sys.stderr)
        return 2
    print(f"版本    {run.version}")
    print(f"用例    {run.total} 个，用时 {run.duration_ms}ms")
    for result in run.results:
        mark = "✓" if result.passed else "✗"
        print(f"{mark} {result.case_id} {result.title}  {result.duration_ms}ms")
        if result.actual is not None:
            print(
                f"    verdict={result.actual.verdict.value}"
                f" severe={result.actual.severe} warning={result.actual.warning}"
                f" gate={result.actual.gate.value}"
            )
        for failure in result.failures:
            print(f"    {failure}")
    print(f"结果    {run.passed}/{run.total} 通过")
    return 0 if run.all_passed else 1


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
            mark = {"blocked": "✗", "warning": "⚠", "failed": "✗"}.get(record.status, "✓")
            print(
                f"{mark} {record.node_id} {record.title}  "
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

    print(f"状态    {report.state.value}（代码链路完成；提交与 PR 用 gdc commit run）")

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
