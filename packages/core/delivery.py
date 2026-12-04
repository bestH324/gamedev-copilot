"""G7 结果交付与效能沉淀（第 9.7 章精简版）。

三份产出：

- **交付报告**：分支、提交、PR、改动统计、质量证据、治理与追溯，落
  `delivery_report.json`，界面交付页直接读它；
- **效能快照**：耗时 / token / 节点数 / 重试 / 评审问题 / 门禁结论；第十步
  再换成 `metric_records` 与窗口查询，本步先随报告落一份最小集；
- **追溯 ID**：TraceID 已由 G1/G3/G4/G6 注入，这里只做汇总。

不新增数据库表：报告与快照都是节点产物（与第八步的评审/提交一致）。
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from core.branch import BranchPlan
from core.commit import CommitResult
from core.commit_message import CommitDraft
from core.gate import GateResult
from core.pr import PullRequest
from core.review import ReviewReport


class DeliveryReport(BaseModel):
    """标准化交付报告（第 9.7.2 章）：字段按 Demo 需要裁剪。"""

    model_config = ConfigDict(extra="forbid")

    report_id: str
    task_id: UUID
    trace_id: str
    summary: str
    patch_hash: str
    branch: str
    base_sha: str
    commit_sha: str
    pr_id: str
    pr_ref: str | None = None
    changes: dict[str, Any] = Field(default_factory=dict)
    quality: dict[str, Any] = Field(default_factory=dict)
    governance: dict[str, Any] = Field(default_factory=dict)
    traceability: dict[str, Any] = Field(default_factory=dict)
    rollback: dict[str, Any] = Field(default_factory=dict)
    efficiency: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


def build_delivery_report(
    *,
    task_id: UUID,
    title: str,
    requirement: str,
    plan: BranchPlan,
    draft: CommitDraft,
    commit: CommitResult,
    pr: PullRequest,
    review: ReviewReport,
    gate: GateResult,
    efficiency: dict[str, Any],
) -> DeliveryReport:
    """把已有产物汇总成一份可审计报告；不查库、不重新计算评审。"""
    files = [
        {
            "path": item.path,
            "status": item.status,
            "additions": item.additions,
            "deletions": item.deletions,
        }
        for item in commit.files
    ]
    modules = sorted(
        {
            Path(item.path).parent.as_posix()
            for item in commit.files
            if Path(item.path).parent.as_posix() not in {"", "."}
        }
    )
    hooks_pass = sum(1 for item in commit.hooks if item.status.value == "pass")
    hooks_skip = sum(1 for item in commit.hooks if item.status.value == "skipped")
    hooks_fail = sum(1 for item in commit.hooks if item.status.value == "failed")

    summary = (
        f"{title}，{len(files)} 个文件（+{commit.additions}/-{commit.deletions}），"
        f"PR {pr.pr_id} 待评审"
    )
    return DeliveryReport(
        report_id=f"dr_{uuid4().hex[:12]}",
        task_id=task_id,
        trace_id=plan.trace_id,
        summary=summary,
        patch_hash=plan.patch_hash,
        branch=plan.branch,
        base_sha=commit.base_sha,
        commit_sha=commit.commit_sha,
        pr_id=pr.pr_id,
        pr_ref=f"art://pkg/{task_id}/PR.md",
        changes={
            "files": files,
            "count": len(files),
            "additions": commit.additions,
            "deletions": commit.deletions,
            "modules": modules,
        },
        quality={
            "review": {
                "verdict": review.verdict.value,
                "severe": review.stats.severe,
                "warning": review.stats.warning,
                "suggestion": review.stats.suggestion,
            },
            "gate": {
                "verdict": gate.verdict.value,
                "checks": {name: check.status.value for name, check in gate.checks.items()},
                "blocking": len(gate.blocking_issues),
            },
            "hooks": {
                "passed": hooks_pass,
                "skipped": hooks_skip,
                "failed": hooks_fail,
            },
        },
        governance={
            "naming_compliant": plan.valid,
            "message_compliant": draft.valid,
            "scope": draft.scope,
            "scope_candidates": len(draft.scope_candidates),
            "human_interventions": [],
        },
        traceability={
            "trace_id": plan.trace_id,
            "task_no": plan.task_no,
            "requirement": requirement.splitlines()[0][:200],
            "chains": ["chain.codegen", "chain.review", "chain.commit"],
            "commit_sha": commit.commit_sha,
            "branch": plan.branch,
            "base_sha": commit.base_sha,
        },
        rollback={
            "method": "git_revert",
            "command": pr.rollback_command,
            "verify_after": ["编译通过", "相关单测通过"],
        },
        efficiency=efficiency,
        created_at=datetime.now(UTC),
    )


__all__ = ["DeliveryReport", "build_delivery_report"]
