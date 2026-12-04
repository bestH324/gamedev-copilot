"""G6 PR 描述生成（第 9.6 章）。

Demo 不连 GitHub / GitLab，PR 落到 `./data/artifacts/{task_id}/PR.md`，
用第 9.6.1 章的九段式（精简版）：

1 变更概述 / 2 改动清单 / 3 关键实现 / 4 视觉证据 / 5 性能证据 /
6 测试说明 / 7 风险与回滚 / 8 热更标记 / 9 追溯。

**没有证据就写"不适用"并说明原因**，不编造截图或性能数字——否则 PR 里的
证据会变成不可信的装饰（第 9.6.2 章）。Trace-ID 在标题下与第 ⑨ 段各出现一次，
与 commit footer、事件 facts 三处一致。
"""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from core.branch import BranchPlan
from core.codegen import GenerationResult
from core.commit import CommitResult
from core.commit_message import CommitDraft
from core.gate import GateResult
from core.review import ReviewReport
from shared.enums import GateVerdict, ReviewVerdict

_STATUS_LABEL = {"added": "新增", "modified": "修改", "deleted": "删除"}


class PrSection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index: int = Field(ge=1, le=9)
    title: str
    content: str


class PullRequest(BaseModel):
    """G6 产物：九段式描述 + 可复制的回滚命令 + 幂等键（task_id + head_sha）。"""

    model_config = ConfigDict(extra="forbid")

    pr_id: str
    task_id: UUID
    task_no: str
    trace_id: str
    title: str
    branch: str
    base_branch: str
    base_sha: str
    head_sha: str
    sections: list[PrSection] = Field(default_factory=list)
    markdown: str
    rollback_command: str
    review_verdict: ReviewVerdict
    gate_verdict: GateVerdict
    idempotency_key: str
    created_at: datetime


def _summary_section(*, title: str, requirement: str, task_no: str, task_id: UUID) -> str:
    return "\n".join(
        [
            f"- 一句话：{title}",
            f"- 需求：{requirement}",
            f"- 任务：`{task_no}`（`task://{task_id}`）",
        ]
    )


def _files_section(commit: CommitResult) -> str:
    rows = [
        "| 文件 | 变更 | 行数 |",
        "|---|---|---|",
    ]
    for item in commit.files:
        label = _STATUS_LABEL.get(item.status, item.status)
        rows.append(f"| `{item.path}` | {label} | +{item.additions} / -{item.deletions} |")
    rows.append("")
    rows.append(
        f"合计 {len(commit.files)} 个文件，+{commit.additions} / -{commit.deletions}。"
    )
    return "\n".join(rows)


def _implementation_section(
    *,
    draft: CommitDraft,
    review: ReviewReport,
    gate: GateResult,
    generation: GenerationResult | None,
) -> str:
    lines: list[str] = []
    if generation is not None:
        contract = generation.symbol_contract
        lines.append(f"- 目标符号：`{contract.symbol}`（{contract.kind}）")
        lines.append(f"- 签名：`{contract.signature}`")
        lines.append(f"- 生成摘要：{generation.summary}")
        assumptions = "；".join(generation.assumptions) if generation.assumptions else "无"
        lines.append(f"- 假设：{assumptions}")
    else:
        lines.append("- 生成摘要：Demo 未保留 `generation.json`，以补丁为准")
    lines.append(
        f"- 评审：{review.verdict.value}（severe {review.stats.severe} / "
        f"warning {review.stats.warning}）；门禁：{gate.verdict.value}"
    )
    lines.append(f"- scope 依据：{_scope_evidence(draft)}")
    return "\n".join(lines)


def _scope_evidence(draft: CommitDraft) -> str:
    if not draft.scope_candidates:
        return "无（补丁为空或路径无法归类）"
    return "；".join(
        f"{item.scope}（{item.signal}，权重 {item.weight}）"
        for item in draft.scope_candidates[:3]
    )


def _testing_section(*, commit: CommitResult, review: ReviewReport, gate: GateResult) -> str:
    static = gate.checks.get("incremental_static")
    static_status = static.status.value if static is not None else "unknown"
    static_issues = static.details.get("issues", 0) if static is not None else 0
    total_issues = review.stats.severe + review.stats.warning + review.stats.suggestion
    rows = [
        "| 检查 | 结论 |",
        "|---|---|",
        "| 补丁可应用 | 通过（N2 生成时 `git apply --check`） |",
        f"| 增量静态检查 | {static_status}（新增行 {commit.additions}，问题 {static_issues}） |",
        (
            f"| 评审规则 | 命中 {total_issues} 个问题"
            f"（severe {review.stats.severe} / warning {review.stats.warning}） |"
        ),
        "| 编译 / 单测 | 未执行（H3 / H4 skipped，Demo 未接编译器与单测子集） |",
    ]
    return "\n".join(rows)


def _risk_section(*, commit: CommitResult, draft: CommitDraft) -> str:
    if draft.breaking:
        risk = f"含破坏性变更：{draft.breaking}"
    else:
        risk = "纯代码改动，无数据/存档格式变更；Demo 未接热更，需要重新打包"
    return "\n".join(
        [
            f"- 风险：{risk}",
            f"- 回滚：`git revert {commit.commit_sha}`",
            "- 回滚后验证：重新执行 `gdc review run` / `gdc commit run`（Demo 无 CI）",
            f"- 幂等键：`{commit.trace_id}:{commit.commit_sha}`",
        ]
    )


def _trace_section(
    *,
    task_id: UUID,
    task_no: str,
    trace_id: str,
    plan: BranchPlan,
    commit: CommitResult,
    review: ReviewReport,
    gate: GateResult,
) -> str:
    return "\n".join(
        [
            f"- Trace-ID：`{trace_id}`",
            f"- 任务：`task://{task_id}`（`{task_no}`）",
            (
                f"- 分支 / 基线：`{plan.branch}` ← `{plan.base_branch}`"
                f"（`{plan.base_sha[:7]}`）"
            ),
            f"- 提交：`{commit.commit_sha}`",
            f"- 评审报告：`{review.report_id}`（hash `{review.review_hash}`）",
            f"- 门禁：`{gate.gate_id}`（{gate.verdict.value}）",
            "- 证据文件：`review.json` / `gate.json` / `commit.json`",
        ]
    )


def build_pull_request(
    *,
    task_id: UUID,
    task_no: str,
    trace_id: str,
    title: str,
    requirement: str,
    plan: BranchPlan,
    commit: CommitResult,
    draft: CommitDraft,
    review: ReviewReport,
    gate: GateResult,
    generation: GenerationResult | None = None,
) -> PullRequest:
    """拼九段描述；标题与 PR 头都带 Trace-ID，方便 `git log` 与 PR 双向查。"""
    header_title = f"{draft.type.value}({draft.scope}): {draft.subject}"
    sections = [
        PrSection(
            index=1,
            title="变更概述",
            content=_summary_section(
                title=title, requirement=requirement, task_no=task_no, task_id=task_id
            ),
        ),
        PrSection(index=2, title="改动清单", content=_files_section(commit)),
        PrSection(
            index=3,
            title="关键实现",
            content=_implementation_section(
                draft=draft, review=review, gate=gate, generation=generation
            ),
        ),
        PrSection(
            index=4,
            title="视觉证据",
            content="不适用：本次变更不含 UI / Prefab / 动画资源，Demo 不产出截图。",
        ),
        PrSection(
            index=5,
            title="性能证据",
            content="不适用：本次变更不涉及热路径 / 大量对象，Demo 未接 Profiler。",
        ),
        PrSection(
            index=6,
            title="测试说明",
            content=_testing_section(commit=commit, review=review, gate=gate),
        ),
        PrSection(
            index=7,
            title="风险与回滚",
            content=_risk_section(commit=commit, draft=draft),
        ),
        PrSection(
            index=8,
            title="热更标记",
            content=(
                "不可热更：本次为 C# 代码改动，需要重新打包；"
                "Demo 不接热更流程，热更边界以真实项目规范为准。"
            ),
        ),
        PrSection(
            index=9,
            title="追溯",
            content=_trace_section(
                task_id=task_id,
                task_no=task_no,
                trace_id=trace_id,
                plan=plan,
                commit=commit,
                review=review,
                gate=gate,
            ),
        ),
    ]

    lines = [
        f"# {header_title}",
        "",
        f"> Trace-ID: `{trace_id}`",
        ">",
        (
            f"> 任务 `{task_no}` · 分支 `{plan.branch}` → `{plan.base_branch}`"
            f" · 提交 `{commit.commit_sha[:7]}`"
        ),
        "",
    ]
    for section in sections:
        lines.append(f"## {section.index}. {section.title}")
        lines.append("")
        lines.append(section.content)
        lines.append("")
    markdown = "\n".join(lines).rstrip() + "\n"

    return PullRequest(
        pr_id=f"pr_{uuid4().hex[:12]}",
        task_id=task_id,
        task_no=task_no,
        trace_id=trace_id,
        title=header_title,
        branch=plan.branch,
        base_branch=plan.base_branch,
        base_sha=plan.base_sha,
        head_sha=commit.commit_sha,
        sections=sections,
        markdown=markdown,
        rollback_command=f"git revert {commit.commit_sha}",
        review_verdict=review.verdict,
        gate_verdict=gate.verdict,
        idempotency_key=f"{task_id}:{commit.commit_sha}",
        created_at=datetime.now(UTC),
    )
