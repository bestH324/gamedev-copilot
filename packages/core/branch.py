"""G1 分支命名与规划（第 9.1 章）。

命名规则是**可执行正则**，不是自然语言（第 9.1.1 章）：

```
{type}/{version}/{task_id}-{slug}
例：feat/0.1.0/TASK-8C1D2A44-skill-cooldown
```

Demo 的 `task_id` 用任务号 `TASK-{8 位}`（ADR-90：落库主键是 uuid，任务号只
出现在 idempotency_key / trace_id / 分支名里）。版本段来自配置的 Demo 版本，
真实系统取 `projects.current_version`。
"""

import re
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field

from shared.enums import CommitType

_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
# 设计文档第 9.1.1 章写 `[A-Z]+-\d+`；Demo 的任务号由 uuid 派生（TASK-8C1D2A44），
# 因此放宽为字母数字，形状仍是"大写前缀-短码"，不放开小写与特殊字符。
_TASK_NO_RE = re.compile(r"^TASK-[0-9A-Z]{4,12}$")
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_BRANCH_RE = re.compile(
    r"^(?P<type>[a-z]+)/(?P<version>\d+\.\d+\.\d+)/"
    r"(?P<task>TASK-[0-9A-Z]{4,12})-(?P<slug>[a-z0-9]+(?:-[a-z0-9]+)*)\Z"
)
_MAX_SLUG_LEN = 40

# 顺序即优先级：先判断"修复"，避免"修复后实现"被误判成 feat
_TYPE_KEYWORDS: tuple[tuple[CommitType, tuple[str, ...]], ...] = (
    (
        CommitType.FIX,
        ("修复", "修正", "解决", "缺陷", "报错", "崩溃", "空引用", "失效", "fix", "bug", "broken"),
    ),
    (CommitType.PERF, ("优化", "性能", "耗时", "卡顿", "perf", "optimi")),
    (CommitType.REFACTOR, ("重构", "拆分", "重命名", "refactor")),
    (CommitType.TEST, ("测试", "用例", "test")),
    (CommitType.DOCS, ("文档", "注释", "docs", "comment")),
    (CommitType.FEAT, ("新增", "添加", "实现", "支持", "feature", "add", "implement")),
    (CommitType.CHORE, ("构建", "依赖", "脚本", "配置", "升级", "chore", "build", "ci")),
)
_DEFAULT_TYPE = CommitType.FIX


class BranchPlan(BaseModel):
    """G1 的结论：分支名、命名依据、基线 sha，以及是否合规。

    `patch_hash` 把分支与"当时评审的补丁"绑定：补丁变了就重跑 G1/G3/G4。
    """

    model_config = ConfigDict(extra="forbid")

    branch: str
    task_type: CommitType
    version: str
    task_no: str
    slug: str
    base_branch: str = "main"
    base_sha: str = ""
    trace_id: str
    patch_hash: str
    valid: bool
    errors: list[str] = Field(default_factory=list)
    created: bool = True
    created_at: datetime


def infer_commit_type(title: str, requirement: str) -> CommitType:
    """按关键词推断提交类型；都命中不了时给 Demo 默认值 fix。"""
    text = f"{title}\n{requirement}".lower()
    for commit_type, keywords in _TYPE_KEYWORDS:
        if any(keyword in text for keyword in keywords):
            return commit_type
    return _DEFAULT_TYPE


def trim_slug(raw: str, *, max_len: int = _MAX_SLUG_LEN) -> str:
    """把任意文本压成小写连字符 slug，并在词边界截断到 ≤40 字符。"""
    words = [word for word in re.split(r"[^0-9a-z]+", raw.lower()) if word]
    result = ""
    for word in words:
        candidate = f"{result}-{word}" if result else word
        if len(candidate) > max_len:
            if not result:
                result = word[:max_len]
            break
        result = candidate
    return result


def slug_from_text(title: str) -> str:
    """英文标题直接取词；中文标题取不到词时返回空串，交给下一个来源。"""
    words = re.findall(r"[A-Za-z][A-Za-z0-9]*", title)
    return trim_slug("-".join(words))


def slug_from_symbol(symbol: str | None) -> str:
    """`Battle.Skill.CoolDown` → `skill-cooldown`：取末两段，比整串短且可读。"""
    if not symbol:
        return ""
    segments = [part for part in re.split(r"[.:/\\\s]+", symbol) if part]
    tail = segments[-2:] if len(segments) >= 2 else segments
    return trim_slug("-".join(tail))


def make_slug(title: str, symbol: str | None, task_no: str) -> str:
    for candidate in (slug_from_text(title), slug_from_symbol(symbol)):
        if candidate:
            return candidate
    return trim_slug(f"task-{task_no.split('-')[-1]}")


def validate_branch_name(name: str) -> list[str]:
    """整串 + 分段一起校验；返回人可读的问题列表，空列表表示合规。"""
    problems: list[str] = []
    match = _BRANCH_RE.match(name)
    if match is None:
        problems.append("分支名不符合 {type}/{version}/{task_id}-{slug}")
        return problems

    if match.group("type") not in {item.value for item in CommitType}:
        problems.append(f"type 不在枚举内：{match.group('type')}")
    if not _VERSION_RE.match(match.group("version")):
        problems.append(f"version 不是 x.y.z：{match.group('version')}")
    if not _TASK_NO_RE.match(match.group("task")):
        problems.append(f"task_id 形状不合法：{match.group('task')}")
    slug = match.group("slug")
    if not _SLUG_RE.match(slug):
        problems.append(f"slug 只能是小写字母数字连字符：{slug}")
    if len(slug) > _MAX_SLUG_LEN:
        problems.append(f"slug 超过 {_MAX_SLUG_LEN} 字符：{len(slug)}")
    return problems


def build_branch_plan(
    *,
    task_type: CommitType,
    version: str,
    task_no: str,
    title: str,
    symbol: str | None,
    trace_id: str,
    patch_hash: str,
    base_branch: str = "main",
    base_sha: str = "",
    created: bool = True,
) -> BranchPlan:
    """生成分支名并校验；不合规时 `valid=False`，由 G1 决定是否阻断。"""
    slug = make_slug(title, symbol, task_no)
    branch = f"{task_type.value}/{version}/{task_no}-{slug}"
    problems = validate_branch_name(branch)
    if not _VERSION_RE.match(version):
        problems.append(f"version 不是 x.y.z：{version}")
    if not _TASK_NO_RE.match(task_no):
        problems.append(f"task_id 形状不合法：{task_no}")
    errors = list(dict.fromkeys(problems))
    return BranchPlan(
        branch=branch,
        task_type=task_type,
        version=version,
        task_no=task_no,
        slug=slug,
        base_branch=base_branch,
        base_sha=base_sha,
        trace_id=trace_id,
        patch_hash=patch_hash,
        valid=not errors,
        errors=errors,
        created=created,
        created_at=datetime.now(UTC),
    )
