"""统一 diff 工具（T 层）：生成、规整、解析、试应用。

节点只产出"一个补丁"这一种形态，下游评审/提交都按同一份文本处理。
解析不依赖 git；试应用用 `git apply --check` 在临时目录做，不碰真实仓库
（第 16.3 章"不碰真实仓库"）。
"""

import difflib
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from core.errors import PatchApplyError
from core.git_repo import GitError, run_git

PatchStatus = Literal["added", "modified", "deleted"]


class PatchError(Exception):
    """补丁不合法或应用不上；由节点捕获后按失败处理。"""


@dataclass(frozen=True)
class PatchFile:
    path: str
    status: PatchStatus
    additions: int
    deletions: int


@dataclass(frozen=True)
class PatchStats:
    files: tuple[PatchFile, ...]
    additions: int
    deletions: int

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(item.path for item in self.files)


@dataclass(frozen=True)
class ApplyOutcome:
    """补丁应用到工作区的结果；`already_applied` 用于界面显示"已应用"。"""

    applied: bool
    already_applied: bool
    files: tuple[str, ...]


def apply_patch_to_worktree(repo: Path, patch_text: str) -> ApplyOutcome:
    """把补丁应用到目标仓库工作区（Demo 只对 data/demo-repo 用，第 16.3 章）。

    顺序：先试正向 `--check`，再试反向 `--check`。

    - 正向通过且工作区干净 → 真正 apply，返回 `applied=True`；
    - 反向通过 → 补丁已经应用过，返回 `already_applied=True`（重复点不报错）；
    - 两者都不通过且工作区脏 → 提示先还原；否则报"补丁应用不上"。

    这里**不带** `core.autocrlf=false`：提交链路写裸仓库对象时需要固定 LF，
    而应用到工作区必须尊重目标仓库自己的换行配置（Demo 仓库工作区是 CRLF）。
    """
    repo = repo.resolve()
    if not (repo / ".git").exists():
        raise PatchApplyError(f"{repo} 不是 git 仓库，无法应用补丁")

    try:
        stats = summarize_diff(patch_text)
        with tempfile.TemporaryDirectory(prefix="gdc-apply-") as raw:
            patch_path = Path(raw) / "patch.diff"
            patch_path.write_text(patch_text, encoding="utf-8", newline="")
            check = run_git(
                ["apply", "--check", "--whitespace=nowarn", str(patch_path)],
                cwd=repo,
                check=False,
            )
            if check.returncode != 0:
                reverse = run_git(
                    [
                        "apply",
                        "--reverse",
                        "--check",
                        "--whitespace=nowarn",
                        str(patch_path),
                    ],
                    cwd=repo,
                    check=False,
                )
                if reverse.returncode == 0:
                    return ApplyOutcome(
                        applied=False,
                        already_applied=True,
                        files=stats.paths,
                    )
                detail = check.stderr.strip() or check.stdout.strip() or "未知错误"
                if _worktree_dirty(repo):
                    raise PatchApplyError(
                        "目标仓库工作区有未提交改动，且补丁与当前内容不匹配，先还原再应用"
                    )
                raise PatchApplyError(f"补丁应用不上：{detail}")

            if _worktree_dirty(repo):
                raise PatchApplyError("目标仓库工作区有未提交改动，先还原再应用补丁")

            applied = run_git(
                ["apply", "--whitespace=nowarn", str(patch_path)],
                cwd=repo,
                check=False,
            )
            if applied.returncode != 0:
                detail = applied.stderr.strip() or applied.stdout.strip() or "未知错误"
                raise PatchApplyError(f"应用补丁失败：{detail}")
    except GitError as exc:
        raise PatchApplyError(str(exc)) from exc

    return ApplyOutcome(applied=True, already_applied=False, files=stats.paths)


def _worktree_dirty(repo: Path) -> bool:
    try:
        status = run_git(["status", "--porcelain"], cwd=repo, check=False)
    except GitError as exc:
        raise PatchApplyError(str(exc)) from exc
    if status.returncode != 0:
        raise PatchApplyError(f"读取工作区状态失败：{status.stderr.strip()}")
    return bool(status.stdout.strip())


def make_unified_diff(path: str, before: str, after: str) -> str:
    """由前后内容生成统一 diff；MockModel 用它保证补丁一定可应用。"""
    body = "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=3,
        )
    )
    if not body:
        raise PatchError(f"{path} 前后内容相同，生成不出补丁")
    return f"diff --git a/{path} b/{path}\n{body}"


def normalize_diff(text: str) -> str:
    """去掉模型常见的 Markdown 围栏，统一换行与结尾。"""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff").strip("\n")
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip("\n")
    if "--- " not in cleaned or "+++ " not in cleaned:
        raise PatchError("补丁缺少 ---/+++ 文件头")
    if "@@" not in cleaned:
        raise PatchError("补丁缺少 @@ hunk 头")
    return f"{cleaned}\n"


def parse_patch_path(raw: str) -> str | None:
    """解析 `a/foo.cs` / `b/foo.cs` / `/dev/null`，并挡住越界路径。

    R1 解析 diff 也用它，保证评审看到的路径与补丁试应用时是同一套规则。
    """
    value = raw.strip().split("\t", 1)[0].strip()
    if value == "/dev/null":
        return None
    if value.startswith("a/") or value.startswith("b/"):
        value = value[2:]
    if not value:
        raise PatchError("补丁里的文件路径为空")
    if value.startswith("/") or value.startswith("\\"):
        raise PatchError(f"补丁路径必须是相对路径：{value}")
    parts = value.replace("\\", "/").split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise PatchError(f"补丁路径越界：{value}")
    return value


def summarize_diff(text: str) -> PatchStats:
    """解析文件、增删行与变更类型；解析失败视为补丁不合法。"""
    normalized = normalize_diff(text)
    lines = normalized.splitlines()
    files: list[PatchFile] = []
    index = 0

    while index < len(lines):
        line = lines[index]
        if not line.startswith("--- "):
            index += 1
            continue
        if index + 1 >= len(lines) or not lines[index + 1].startswith("+++ "):
            raise PatchError("--- 文件头后缺少 +++ 文件头")

        old_path = parse_patch_path(line[4:])
        new_path = parse_patch_path(lines[index + 1][4:])
        if old_path is None and new_path is None:
            raise PatchError("补丁不能同时把文件标记为 /dev/null")
        path = new_path or old_path
        assert path is not None
        status: PatchStatus = (
            "added" if old_path is None else "deleted" if new_path is None else "modified"
        )

        index += 2
        additions = 0
        deletions = 0
        hunks = 0
        while index < len(lines):
            body = lines[index]
            if body.startswith("--- ") or body.startswith("diff --git "):
                break
            if body.startswith("@@"):
                hunks += 1
            elif body.startswith("+") and not body.startswith("+++"):
                additions += 1
            elif body.startswith("-") and not body.startswith("---"):
                deletions += 1
            index += 1

        if hunks == 0:
            raise PatchError(f"{path} 没有任何 hunk")
        files.append(
            PatchFile(path=path, status=status, additions=additions, deletions=deletions)
        )

    if not files:
        raise PatchError("补丁里没有文件变更")

    return PatchStats(
        files=tuple(files),
        additions=sum(item.additions for item in files),
        deletions=sum(item.deletions for item in files),
    )


def _run_git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )
    except FileNotFoundError as exc:
        raise PatchError("未找到 git，无法校验补丁") from exc
    except subprocess.TimeoutExpired as exc:
        raise PatchError("git apply --check 超时") from exc


def check_patch_applies(text: str, pre_images: Mapping[str, str]) -> PatchStats:
    """在临时目录还原前置文件并试应用，失败抛 PatchError。"""
    stats = summarize_diff(text)
    with tempfile.TemporaryDirectory(prefix="gdc-patch-") as raw:
        root = Path(raw)
        for relative, content in pre_images.items():
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8", newline="\n")

        patch_path = root / "patch.diff"
        patch_path.write_text(text, encoding="utf-8", newline="\n")

        init = _run_git(["init", "-q"], root)
        if init.returncode != 0:
            raise PatchError(f"临时目录 git init 失败：{init.stderr.strip()}")
        check = _run_git(["apply", "--check", "--whitespace=nowarn", "patch.diff"], root)
        if check.returncode != 0:
            detail = check.stderr.strip() or check.stdout.strip() or "未知错误"
            raise PatchError(f"补丁应用不上：{detail}")

    return stats
