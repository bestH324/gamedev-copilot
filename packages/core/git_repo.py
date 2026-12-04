"""本地 Git 操作（G1 / G4，第 9.1 / 9.4 章）。

Demo 只在 `data/` 下操作：

- `source_repo`：`data/demo-repo`，目标仓库工作区（只读，用来取基线）；
- `bare_repo`：`data/demo-repo.git`，提交写进这里，分支与 PR 都在这里可查；
- 提交时用 `GIT_INDEX_FILE` 指向临时索引，**工作区一行不动**（第 9.4.1 章）：
  `read-tree` → `git apply --cached` → `write-tree` → `commit-tree` → `update-ref`。

所有 git 调用都用显式环境变量，不继承调用方的 `GIT_*`，避免把用户的
暂存区/工作区/身份带进来；`core.autocrlf=false` 保证补丁按 LF 落库。
"""

import os
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

_GIT_TIMEOUT_S = 60
GIT_CONFIG_ARGS = ("-c", "core.autocrlf=false", "-c", "core.quotepath=false")


class GitError(Exception):
    """git 命令失败；调用方决定翻译成什么领域错误。"""

    def __init__(self, args: Sequence[str], returncode: int, stderr: str) -> None:
        command = "git " + " ".join(args)
        detail = stderr.strip() or "未知错误"
        super().__init__(f"`{command}` 失败（exit {returncode}）：{detail}")
        self.args_list = list(args)
        self.returncode = returncode
        self.stderr = stderr


def _clean_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """去掉调用方的全部 GIT_*，再叠加本次需要的最小集合。"""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "LC_ALL": "C",
            "LANG": "C",
        }
    )
    if extra:
        env.update(extra)
    return env


def run_git(
    args: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    timeout: int = _GIT_TIMEOUT_S,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            env=_clean_env(env),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise GitError(args, 127, "未找到 git，请先安装 Git 并加入 PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise GitError(args, 124, f"命令超过 {timeout}s 未返回") from exc
    if check and result.returncode != 0:
        raise GitError(args, result.returncode, result.stderr or result.stdout)
    return result


def _is_bare_repo(path: Path) -> bool:
    return (path / "HEAD").is_file() and (path / "objects").is_dir()


def rev_parse(bare: Path, rev: str) -> str | None:
    """解析裸仓库里的 ref；不存在返回 None（不当作错误）。"""
    bare = bare.resolve()
    result = run_git(
        ["--git-dir", str(bare), "rev-parse", "--verify", f"{rev}^{{commit}}"],
        cwd=bare.parent,
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def ensure_bare_repo(source: Path, bare: Path, base_branch: str = "main") -> str:
    """幂等准备裸仓库，把源仓库 HEAD 同步到 `base_branch`，返回基线 sha。

    裸仓库不存在就初始化；存在就重新 fetch。源仓库没有提交时直接报错，
    因为"基线 sha"是分支与回滚的锚点，不能缺（第 9.1.2 章）。
    """
    source = source.resolve()
    bare = bare.resolve()
    if not (source / ".git").exists():
        raise GitError(
            ["rev-parse", "HEAD"],
            128,
            f"目标仓库 {source} 不是 git 仓库，请先执行 python scripts/seed.py",
        )
    head = run_git(["rev-parse", "--verify", "HEAD"], cwd=source, check=False)
    if head.returncode != 0:
        raise GitError(
            ["rev-parse", "HEAD"],
            head.returncode,
            f"目标仓库 {source} 还没有任何提交",
        )

    if not _is_bare_repo(bare):
        bare.mkdir(parents=True, exist_ok=True)
        run_git(
            ["init", "--bare", "--quiet", f"--initial-branch={base_branch}", str(bare)],
            cwd=bare.parent,
        )
    # fetch 而不是 push：源仓库只读，裸仓库是提交的落点（第 16.3 章）
    run_git(
        [
            "--git-dir",
            str(bare),
            "fetch",
            "--quiet",
            "--no-tags",
            "--force",
            str(source),
            f"HEAD:refs/heads/{base_branch}",
        ],
        cwd=bare.parent,
    )
    base_sha = rev_parse(bare, f"refs/heads/{base_branch}")
    if base_sha is None:
        raise GitError(
            ["rev-parse", f"refs/heads/{base_branch}"],
            128,
            "同步基线失败，裸仓库里没有基线分支",
        )
    return base_sha


def ensure_branch(bare: Path, branch: str, base_sha: str) -> bool:
    """建分支；返回是否新建。已存在时不改写，交给 G4 用 update-ref 前进。"""
    bare = bare.resolve()
    existing = rev_parse(bare, f"refs/heads/{branch}")
    if existing is not None:
        return False
    run_git(
        ["--git-dir", str(bare), "update-ref", f"refs/heads/{branch}", base_sha],
        cwd=bare.parent,
    )
    return True


def branch_sha(bare: Path, branch: str) -> str | None:
    return rev_parse(bare, f"refs/heads/{branch}")


def check_ref_format(cwd: Path, branch: str) -> bool:
    """git 自己的 ref 合法性校验；返回 True 表示可用。"""
    result = run_git(
        ["check-ref-format", "--branch", branch], cwd=cwd.resolve(), check=False
    )
    return result.returncode == 0


def log_subjects(
    bare: Path,
    *,
    grep: str | None = None,
    limit: int = 20,
) -> list[str]:
    """读裸仓库全部引用上的提交首行，供 CLI 自检 Trace-ID 是否落库。"""
    bare = bare.resolve()
    args = ["--git-dir", str(bare), "log", "--all", f"-n{limit}", "--format=%h %s"]
    if grep:
        args.append(f"--grep={grep}")
    result = run_git(args, cwd=bare.parent, check=False)
    if result.returncode != 0:
        return []
    return [line for line in result.stdout.splitlines() if line.strip()]


@dataclass(frozen=True)
class PreparedCommit:
    commit_sha: str
    tree_sha: str


def create_commit_in_bare_repo(
    *,
    bare: Path,
    branch: str,
    base_sha: str,
    patch_text: str,
    message: str,
    author_name: str,
    author_email: str,
) -> PreparedCommit:
    """用临时索引在裸仓库里造一个提交，不碰任何工作区。

    步骤与理由（第 9.4.1 章）：
    1. 临时索引 `read-tree base_sha`：以基线为唯一输入；
    2. `git apply --cached`：只把补丁写进索引，不落工作区；
    3. `write-tree` 得到内容树，`commit-tree` 造提交对象；
    4. `update-ref` 带旧值校验，避免并发覆盖别人的分支。

    失败时临时目录整体丢弃，裸仓库里不会留下"半提交"。
    """
    bare = bare.resolve()
    with tempfile.TemporaryDirectory(prefix="gdc-index-") as raw:
        work = Path(raw)
        index_path = work / "index"
        patch_path = work / "patch.diff"
        message_path = work / "COMMIT_MSG"
        patch_path.write_text(patch_text, encoding="utf-8", newline="")
        message_path.write_text(message, encoding="utf-8", newline="\n")

        env = {
            "GIT_DIR": str(bare),
            "GIT_INDEX_FILE": str(index_path),
            "GIT_AUTHOR_NAME": author_name,
            "GIT_AUTHOR_EMAIL": author_email,
            "GIT_COMMITTER_NAME": author_name,
            "GIT_COMMITTER_EMAIL": author_email,
        }
        index_args = [*GIT_CONFIG_ARGS, "read-tree", base_sha]
        run_git(index_args, cwd=work, env=env)

        apply_args = [
            *GIT_CONFIG_ARGS,
            "apply",
            "--cached",
            "--whitespace=nowarn",
            str(patch_path),
        ]
        try:
            run_git(apply_args, cwd=work, env=env)
        except GitError as exc:
            raise GitError(
                apply_args, exc.returncode, f"补丁应用不到基线 {base_sha[:7]}：{exc.stderr}"
            ) from exc

        tree_sha = run_git([*GIT_CONFIG_ARGS, "write-tree"], cwd=work, env=env).stdout.strip()
        commit_sha = run_git(
            [
                *GIT_CONFIG_ARGS,
                "commit-tree",
                tree_sha,
                "-p",
                base_sha,
                "-F",
                str(message_path),
            ],
            cwd=work,
            env=env,
        ).stdout.strip()

    # 提交对象已写入裸仓库；这一步失败留下的是不可达对象，不影响任何分支
    current = branch_sha(bare, branch) or base_sha
    run_git(
        [
            "--git-dir",
            str(bare),
            "update-ref",
            f"refs/heads/{branch}",
            commit_sha,
            current,
        ],
        cwd=bare.parent,
    )
    return PreparedCommit(commit_sha=commit_sha, tree_sha=tree_sha)
