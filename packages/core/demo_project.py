"""Demo 目标仓库：一份最小 Unity 风格代码，供演示与检索兜底使用。

`scripts/seed.py` 用这里的常量初始化 `data/demo-repo`，保证 MockModel 的补丁
能真的 `git apply`。第六步起 N1 默认走 tree-sitter 检索；检索不可用时回退到
这里的常量上下文（`build_demo_context`），保证离线演示仍能跑完。
真实仓库永远不在 Demo 的写入范围内（第 16.3 章铁律）。
"""

import subprocess
from pathlib import Path

DEMO_SKILL_PATH = "Assets/Scripts/Battle/Skill.cs"

DEMO_SKILL_BUGGY = """using UnityEngine;

namespace Battle
{
    public class Skill
    {
        public int CoolDown { get; private set; }

        public float RemainingSeconds => CoolDown * 0.1f;

        public void UpdateCooldown(float deltaTime)
        {
            CoolDown -= Mathf.RoundToInt(deltaTime);
        }
    }
}
"""

DEMO_SKILL_FIXED = """using UnityEngine;

namespace Battle
{
    public class Skill
    {
        public int CoolDown { get; private set; }

        public float RemainingSeconds => CoolDown * 0.1f;

        public void UpdateCooldown(float deltaTime)
        {
            var next = CoolDown - Mathf.RoundToInt(deltaTime);
            CoolDown = Mathf.Max(0, next);
        }
    }
}
"""

DEMO_README = """# Demo 目标仓库

这是 GDC Demo 的本地目标仓库，只用来接收 `patch.diff` 演示，
不是真实业务代码，也不会被 push 到远端。
"""

DEMO_FILES: dict[str, str] = {
    DEMO_SKILL_PATH: DEMO_SKILL_BUGGY,
    "README.md": DEMO_README,
}


class DemoRepoError(Exception):
    """Demo 目标仓库初始化失败。"""


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except FileNotFoundError as exc:
        raise DemoRepoError("未找到 git，无法初始化 demo 目标仓库") from exc
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip()
        raise DemoRepoError(f"git {' '.join(args)} 失败：{detail}")
    return result


def _has_head(root: Path) -> bool:
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    return result.returncode == 0


def ensure_demo_repo(root: Path) -> Path:
    """幂等初始化：只补缺失文件，不覆盖用户已经改过的工作区。"""
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    if not (root / ".git").exists():
        _git(["init", "-q", "-b", "main"], root)

    for relative, content in DEMO_FILES.items():
        target = root / relative
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8", newline="\n")

    # 首次初始化才提交；已有提交的仓库不替用户改 commit
    if not _has_head(root):
        _git(["add", "--all"], root)
        _git(
            [
                "-c",
                "user.name=GDC Demo",
                "-c",
                "user.email=demo@gdc.local",
                "commit",
                "-q",
                "-m",
                "chore: seed demo target repo",
            ],
            root,
        )
    return root
