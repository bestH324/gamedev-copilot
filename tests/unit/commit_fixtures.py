"""第八步测试共用构造：真实评审/门禁结论、生成结果、临时 Git 仓库。

任务号与 Trace-ID 与 `support.py` 的测试任务一致（同一份固定值），
这里独立声明，避免集成测试按包路径导入时依赖 `support` 的顶层导入方式。
"""

from pathlib import Path
from uuid import UUID

from core.branch import BranchPlan, build_branch_plan
from core.codegen import GenerationResult, SymbolContract
from core.commit import CommitWorkspace
from core.demo_project import DEMO_SKILL_PATH, ensure_demo_repo
from core.gate import GateResult, evaluate_gate
from core.git_repo import ensure_bare_repo, ensure_branch
from core.review import (
    ReviewReport,
    ReviewScope,
    build_report,
    build_scope,
    compute_review_hash,
)
from core.review_rules import RuleResult, run_rules
from shared.enums import CommitType

TASK_ID = UUID("8c1d2a44-5e6f-4a0b-9d21-c3b7e8f0a412")
TRACE_ID = "GDC-TASK-8C1D2A44-a1b2c3d"
TASK_NO = "TASK-8C1D2A44"


def review_inputs(
    patch: str,
    *,
    warning_threshold: int = 5,
) -> tuple[ReviewScope, RuleResult, ReviewReport, GateResult]:
    """不写事件/产物，直接算出与链路一致的 scope / 规则 / 报告 / 门禁。"""
    scope = build_scope(patch)
    rules = run_rules(scope)
    report = build_report(
        scope,
        rules,
        task_id=TASK_ID,
        trace_id=TRACE_ID,
        warning_threshold=warning_threshold,
    )
    gate = evaluate_gate(report, patch, scope=scope, rules=rules)
    return scope, rules, report, gate


def demo_generation() -> GenerationResult:
    return GenerationResult(
        summary="将 Skill.CoolDown 钳制到非负，避免负冷却导致剩余时间为负",
        patch="placeholder",
        symbol_contract=SymbolContract(
            symbol="Battle.Skill.CoolDown",
            kind="property",
            signature="public int CoolDown { get; private set; }",
            depends_on=["UnityEngine.Mathf"],
        ),
        refs_used=["C1", "C2"],
        assumptions=["配置表允许 coolDown 为负值，已在钳制层兜底"],
    )


def make_plan(
    *,
    workspace: CommitWorkspace,
    patch_hash: str,
    title: str = "修复技能冷却负值导致的空引用",
    task_type: CommitType = CommitType.FIX,
    version: str = "0.1.0",
) -> BranchPlan:
    """准备裸仓库 + 分支，返回可提交的 BranchPlan。"""
    base_sha = ensure_bare_repo(
        workspace.source_repo, workspace.bare_repo, workspace.base_branch
    )
    plan = build_branch_plan(
        task_type=task_type,
        version=version,
        task_no=TASK_NO,
        title=title,
        symbol="Battle.Skill.CoolDown",
        trace_id=TRACE_ID,
        patch_hash=patch_hash,
        base_branch=workspace.base_branch,
        base_sha=base_sha,
    )
    created = ensure_branch(workspace.bare_repo, plan.branch, base_sha)
    return plan.model_copy(update={"created": created})


def make_workspace(tmp_path: Path) -> CommitWorkspace:
    """临时源仓库（真实 demo 内容）+ 裸仓库，测试结束自动销毁。"""
    source = tmp_path / "src"
    ensure_demo_repo(source)
    return CommitWorkspace(
        source_repo=source,
        bare_repo=tmp_path / "src.git",
        base_branch="main",
        default_version="0.1.0",
    )


__all__ = [
    "DEMO_SKILL_PATH",
    "TASK_NO",
    "compute_review_hash",
    "demo_generation",
    "make_plan",
    "make_workspace",
    "review_inputs",
]
