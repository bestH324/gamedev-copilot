"""评审测试共用的 patch 构造：都基于 Demo 的 Skill.cs，保证可复现。"""

from core.demo_project import DEMO_SKILL_BUGGY, DEMO_SKILL_FIXED, DEMO_SKILL_PATH
from core.patch import make_unified_diff


def skill_patch(after: str) -> str:
    return make_unified_diff(DEMO_SKILL_PATH, DEMO_SKILL_BUGGY, after)


FIXED_PATCH = skill_patch(DEMO_SKILL_FIXED)

MAGIC_AFTER = DEMO_SKILL_FIXED.replace(
    "CoolDown = Mathf.Max(0, next);",
    "CoolDown = Mathf.Max(0, next) - 3;",
)
MAGIC_PATCH = skill_patch(MAGIC_AFTER)

EMPTY_AFTER = DEMO_SKILL_FIXED.replace(
    "public float RemainingSeconds => CoolDown * 0.1f;",
    "public float RemainingSeconds => CoolDown * 0.1f;\n\n"
    "        public void Reset()\n"
    "        {\n"
    "        }",
)
EMPTY_PATCH = skill_patch(EMPTY_AFTER)

NAMING_AFTER = DEMO_SKILL_FIXED.replace(
    "public float RemainingSeconds => CoolDown * 0.1f;",
    "public float RemainingSeconds => CoolDown * 0.1f;\n\n"
    "        public int bonus()\n"
    "        {\n"
    "            return 1;\n"
    "        }",
)
NAMING_PATCH = skill_patch(NAMING_AFTER)


def added_asset_patch(path: str = "Assets/Art/icon.png") -> str:
    """新增资源但不加 `.meta`：用于 G2 的 M1 校验。"""
    return (
        f"diff --git a/{path} b/{path}\n"
        "new file mode 100644\n"
        "index 0000000..1111111\n"
        "--- /dev/null\n"
        f"+++ b/{path}\n"
        "@@ -0,0 +1 @@\n"
        "+not-a-real-png\n"
    )
