"""G4 本地提交与提交前钩子（第 9.4 章）。

Demo 的钩子是 H1–H9 的**可执行子集**：

| 钩子 | Demo 行为 |
|---|---|
| H1 格式化 / H2 lint | skipped：G2 已对新增行做增量静态检查，不重复跑全量 |
| H3 编译 / H4 单测 | skipped：Demo 未接 Unity 编译与单测收集，PR 里如实标注 |
| H5 提交消息 | 用 G3 的同一把尺子校验，不合规阻断 |
| H6 Shader / H7 配置表 | 无对应文件时 pass；有则 skipped 并提示人工确认 |
| H8 大文件 | 补丁超过上限阻断 |
| H9 敏感信息 | 扫新增行，命中阻断 |

任一钩子 failed → **不产生提交**：临时索引销毁、分支不动（第 9.4.4 章）。
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from core.branch import BranchPlan
from core.commit_message import CommitDraft, validate_message
from core.errors import CommitHookError, CommitInputError
from core.git_repo import (
    PreparedCommit,
    branch_sha,
    create_commit_in_bare_repo,
)
from core.review import ChangedFile, ReviewScope
from shared.enums import CommitType, HookStatus
from shared.settings import get_settings

_SHADER_SUFFIXES = (".shader", ".hlsl", ".cginc")
_CONFIG_SUFFIXES = (".csv", ".xlsx", ".xls")
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "credential",
        re.compile(
            r"(?i)\b(?:api[_-]?key|apikey|secret|token|password|passwd)\b\s*[:=]\s*"
            r"['\"][^'\"]{8,}['\"]"
        ),
    ),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]{20,}")),
    (
        "connection_string",
        re.compile(r"(?i)\b(?:postgres|postgresql|mysql|mongodb)://[^\s:@]+:[^\s:@]+@"),
    ),
)


@dataclass(frozen=True)
class CommitWorkspace:
    """Demo 的 Git 落点：源仓库只读、裸仓库接收提交（第 16.3 章）。"""

    source_repo: Path
    bare_repo: Path
    base_branch: str = "main"
    default_version: str = "0.1.0"
    author_name: str = "GDC Demo"
    author_email: str = "demo@gdc.local"
    max_patch_bytes: int = 2_000_000


@dataclass(frozen=True)
class CommitOptions:
    """调用方可覆盖的提交参数；默认全部由规则推断。"""

    version: str | None = None
    commit_type: CommitType | None = None


def workspace_from_settings() -> CommitWorkspace:
    settings = get_settings()
    return CommitWorkspace(
        source_repo=settings.demo_repo_dir,
        bare_repo=settings.commit_bare_repo_dir,
        base_branch=settings.commit_base_branch,
        default_version=settings.commit_default_version,
        author_name=settings.commit_author_name,
        author_email=settings.commit_author_email,
        max_patch_bytes=settings.commit_max_patch_bytes,
    )


class CommitFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    status: Literal["added", "modified", "deleted"]
    additions: int
    deletions: int


class HookResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hook: str
    name: str
    status: HookStatus
    detail: str = ""


class CommitResult(BaseModel):
    """G4 产物：提交 sha + 树 sha + 钩子结论，落 `commit.json`。"""

    model_config = ConfigDict(extra="forbid")

    commit_sha: str
    tree_sha: str
    branch: str
    base_branch: str
    base_sha: str
    message: str
    trace_id: str
    patch_hash: str
    files: list[CommitFile] = Field(default_factory=list)
    additions: int = 0
    deletions: int = 0
    hooks: list[HookResult] = Field(default_factory=list)
    author_name: str
    author_email: str
    created_at: datetime


def _suffixes(scope: ReviewScope) -> set[str]:
    return {Path(item.path).suffix.lower() for item in scope.files}


def _scan_secrets(file: ChangedFile) -> list[str]:
    hits: list[str] = []
    for line in file.added:
        for name, pattern in _SECRET_PATTERNS:
            if pattern.search(line.text):
                hits.append(f"{file.path}:{line.line_no}（{name}）")
    return hits


def run_hooks(
    *,
    patch_text: str,
    message: str,
    trace_id: str,
    scope: ReviewScope,
    max_patch_bytes: int,
) -> list[HookResult]:
    """按 H1–H9 顺序返回每一项的结论；不抛异常，由调用方统一裁决。"""
    suffixes = _suffixes(scope)
    secrets: list[str] = []
    for changed in scope.files:
        secrets.extend(_scan_secrets(changed))

    message_problems = validate_message(message, trace_id=trace_id)
    patch_bytes = len(patch_text.encode("utf-8"))

    return [
        HookResult(
            hook="H1",
            name="格式化",
            status=HookStatus.SKIPPED,
            detail="Demo 不自动格式化；新增行由 G2 增量静态检查兜底",
        ),
        HookResult(
            hook="H2",
            name="lint",
            status=HookStatus.SKIPPED,
            detail="G2 只查改动行，不重复跑全量 lint",
        ),
        HookResult(
            hook="H3",
            name="增量编译",
            status=HookStatus.SKIPPED,
            detail="Demo 未接 Unity 编译，编译验证需人工执行",
        ),
        HookResult(
            hook="H4",
            name="单测",
            status=HookStatus.SKIPPED,
            detail="Demo 未收集相关单测子集，PR 中如实标注",
        ),
        HookResult(
            hook="H5",
            name="提交消息规范",
            status=HookStatus.FAILED if message_problems else HookStatus.PASS,
            detail="；".join(message_problems) if message_problems else message.splitlines()[0],
        ),
        HookResult(
            hook="H6",
            name="Shader 预编译",
            status=HookStatus.SKIPPED if suffixes & set(_SHADER_SUFFIXES) else HookStatus.PASS,
            detail=(
                "本次补丁含 shader 文件，Demo 未接 shader 编译器，需人工确认"
                if suffixes & set(_SHADER_SUFFIXES)
                else "本次补丁不含 shader"
            ),
        ),
        HookResult(
            hook="H7",
            name="配置表格式",
            status=HookStatus.SKIPPED if suffixes & set(_CONFIG_SUFFIXES) else HookStatus.PASS,
            detail=(
                "本次补丁含配置表，Demo 未接格式校验，需人工确认"
                if suffixes & set(_CONFIG_SUFFIXES)
                else "本次补丁不含配置表"
            ),
        ),
        HookResult(
            hook="H8",
            name="大文件 / LFS",
            status=HookStatus.FAILED if patch_bytes > max_patch_bytes else HookStatus.PASS,
            detail=(
                f"补丁 {patch_bytes} 字节超过上限 {max_patch_bytes}"
                if patch_bytes > max_patch_bytes
                else f"补丁 {patch_bytes} 字节，未超上限"
            ),
        ),
        HookResult(
            hook="H9",
            name="敏感信息扫描",
            status=HookStatus.FAILED if secrets else HookStatus.PASS,
            detail=(
                "命中 " + "、".join(secrets[:5])
                if secrets
                else f"扫描 {sum(len(item.added) for item in scope.files)} 条新增行，未命中"
            ),
        ),
    ]


def commit_patch(
    *,
    workspace: CommitWorkspace,
    plan: BranchPlan,
    draft: CommitDraft,
    patch_text: str,
    scope: ReviewScope,
) -> CommitResult:
    """跑钩子 → 造提交 → 校验分支确实指向新提交。"""
    if not plan.valid:
        raise CommitInputError(f"分支命名不合规：{'；'.join(plan.errors)}")

    hooks = run_hooks(
        patch_text=patch_text,
        message=draft.message,
        trace_id=plan.trace_id,
        scope=scope,
        max_patch_bytes=workspace.max_patch_bytes,
    )
    failed = [item for item in hooks if item.status is HookStatus.FAILED]
    if failed:
        detail = "；".join(f"{item.hook} {item.name}：{item.detail}" for item in failed)
        raise CommitHookError(
            f"提交前钩子未通过，已回滚本次提交：{detail}",
            failed=[item.hook for item in failed],
        )

    prepared: PreparedCommit = create_commit_in_bare_repo(
        bare=workspace.bare_repo,
        branch=plan.branch,
        base_sha=plan.base_sha,
        patch_text=patch_text,
        message=draft.message,
        author_name=workspace.author_name,
        author_email=workspace.author_email,
    )
    actual = branch_sha(workspace.bare_repo, plan.branch)
    if actual != prepared.commit_sha:
        raise ValueError(
            f"分支 {plan.branch} 未指向新提交（期望 {prepared.commit_sha}，实际 {actual}）"
        )

    files = [
        CommitFile(
            path=item.path,
            status=item.status,
            additions=item.additions,
            deletions=item.deletions,
        )
        for item in scope.files
    ]
    return CommitResult(
        commit_sha=prepared.commit_sha,
        tree_sha=prepared.tree_sha,
        branch=plan.branch,
        base_branch=plan.base_branch,
        base_sha=plan.base_sha,
        message=draft.message,
        trace_id=plan.trace_id,
        patch_hash=plan.patch_hash,
        files=files,
        additions=sum(item.additions for item in files),
        deletions=sum(item.deletions for item in files),
        hooks=hooks,
        author_name=workspace.author_name,
        author_email=workspace.author_email,
        created_at=datetime.now(UTC),
    )
