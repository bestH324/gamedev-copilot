"""G3 规范化提交内容生成（第 9.3 章）。

提交消息结构：

```
<type>(<scope>): <subject>      ← subject ≤ 50 字符
                                ← 空行
<body>                          ← 背景 / 改动 / 质量
                                ← 空行
<footer>                        ← Refs / Trace-ID / BREAKING CHANGE
```

scope 用三路信号识别（第 9.3.2 章）：路径（高）→ 依赖（中）→ 变更内容（低），
冲突时以路径为准，其余作为候选一起记录，便于回答"scope 为什么是 battle"。
Trace-ID 由任务创建时确定，G3 只注入不生成，保证 commit / 事件 / PR 三处一致。
"""

import re
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from core.codegen import GenerationResult
from core.gate import GateResult
from core.review import ReviewReport, ReviewScope
from shared.enums import CommitType

_MAX_SUBJECT_LEN = 50
_MAX_BODY_TEXT = 600
_MAX_SYMBOL_LEN = 120
_SAVE_SUFFIXES = (".sav", ".save")
_TRAILING_PUNCT = "。．.!！?？;；,，、 "

_HEADER_RE = re.compile(
    r"^(?P<type>[a-z]+)\((?P<scope>[a-z0-9][a-z0-9-]*)\): (?P<subject>.+)$"
)
_FOOTER_RE = re.compile(r"^(?:Refs|Trace-ID|BREAKING CHANGE):")
_COMMIT_TYPES = {item.value for item in CommitType}

Signal = Literal["path", "dependency", "content"]

_SIGNAL_WEIGHT: dict[Signal, int] = {"path": 3, "dependency": 2, "content": 1}


class ScopeCandidate(BaseModel):
    """一路 scope 信号：谁、来自哪、权重多少（第 9.3.2 章）。"""

    model_config = ConfigDict(extra="forbid")

    scope: str
    signal: Signal
    weight: int
    evidence: str


class CommitDraft(BaseModel):
    """G3 产物：可提交的消息 + 生成依据 + 校验结论。"""

    model_config = ConfigDict(extra="forbid")

    type: CommitType
    scope: str
    subject: str
    body: str
    footer: str
    message: str
    trace_id: str
    patch_hash: str
    scope_candidates: list[ScopeCandidate] = Field(default_factory=list)
    breaking: str | None = None
    valid: bool
    errors: list[str] = Field(default_factory=list)


def module_from_path(path: str) -> str:
    """从补丁路径取模块：`Assets/Scripts/Battle/Skill.cs` → `battle`。

    优先取 `Scripts/<Module>/`；取不到时退到倒数第二段目录，最后退到文件名。
    """
    parts = [part for part in path.replace("\\", "/").split("/") if part]
    lowered = [part.lower() for part in parts]
    if "scripts" in lowered:
        index = lowered.index("scripts")
        module = parts[index + 1] if index + 2 < len(parts) else ""
    elif len(parts) >= 2:
        module = parts[-2]
    else:
        module = parts[-1].rsplit(".", 1)[0] if parts else ""
    if not module:
        module = parts[-1].rsplit(".", 1)[0] if parts else ""
    return _slug(module)


def _slug(text: str) -> str:
    return re.sub(r"[^0-9a-z]+", "-", text.lower()).strip("-")


def infer_scope_candidates(
    scope: ReviewScope,
    *,
    symbol: str | None,
    depends_on: list[str] | None = None,
) -> list[ScopeCandidate]:
    """三路信号 → 候选；排序权重 path > dependency > content。"""
    candidates: list[ScopeCandidate] = []

    by_module: dict[str, list[str]] = {}
    for changed in scope.files:
        module = module_from_path(changed.path)
        if module:
            by_module.setdefault(module, []).append(changed.path)
    for module, paths in sorted(by_module.items(), key=lambda item: (-len(item[1]), item[0])):
        candidates.append(
            ScopeCandidate(
                scope=module,
                signal="path",
                weight=_SIGNAL_WEIGHT["path"],
                evidence=f"{len(paths)} 个文件：{paths[0]}",
            )
        )

    for dependency in depends_on or []:
        head = dependency.split(".")[0]
        module = _slug(head)
        if not module:
            continue
        candidates.append(
            ScopeCandidate(
                scope=module,
                signal="dependency",
                weight=_SIGNAL_WEIGHT["dependency"],
                evidence=f"依赖 {dependency}",
            )
        )

    if symbol:
        segments = [part for part in re.split(r"[.:]", symbol) if part]
        if len(segments) >= 2:
            content_scope = _slug(segments[-2])
            if content_scope:
                candidates.append(
                    ScopeCandidate(
                        scope=content_scope,
                        signal="content",
                        weight=_SIGNAL_WEIGHT["content"],
                        evidence=f"目标符号 {symbol}",
                    )
                )

    # 权重降序、同权重保持插入顺序：路径信号内部已按文件数排过
    candidates.sort(key=lambda item: item.weight, reverse=True)
    return candidates


def detect_breaking(scope: ReviewScope) -> str | None:
    """Demo 只认存档文件变更：改存档必须显式写 BREAKING CHANGE（第 9.3.3 章）。"""
    changed = [
        item.path for item in scope.files if item.path.lower().endswith(_SAVE_SUFFIXES)
    ]
    if not changed:
        return None
    return f"存档格式变更（{', '.join(changed)}），旧存档需要迁移"


def make_subject(title: str, *, fallback: str, max_len: int = _MAX_SUBJECT_LEN) -> str:
    """subject ≤ 50 字符；去掉标题尾部的句读，超长按字符截断。"""
    text = re.sub(r"\s+", " ", title).strip().strip(_TRAILING_PUNCT)
    if not text:
        text = fallback
        return text[:max_len].rstrip()
    return text[:max_len].rstrip()


def _clip(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def format_message(
    *,
    commit_type: CommitType,
    scope: str,
    subject: str,
    body: str,
    footer: str,
) -> str:
    return f"{commit_type.value}({scope}): {subject}\n\n{body}\n\n{footer}\n"


def validate_message(message: str, *, trace_id: str | None = None) -> list[str]:
    """消息规范校验（H5 复用同一把尺子）；返回问题列表。"""
    problems: list[str] = []
    lines = message.splitlines()
    header = lines[0] if lines else ""
    match = _HEADER_RE.match(header)
    if match is None:
        problems.append("首行必须是 <type>(<scope>): <subject>")
    else:
        if match.group("type") not in _COMMIT_TYPES:
            problems.append(f"type 不在枚举内：{match.group('type')}")
        subject = match.group("subject")
        if not subject.strip():
            problems.append("subject 不能为空")
        elif len(subject) > _MAX_SUBJECT_LEN:
            problems.append(f"subject 超过 {_MAX_SUBJECT_LEN} 字符：{len(subject)}")

    if len(lines) > 1 and lines[1].strip():
        problems.append("首行与 body 之间必须空一行")

    footer_start = next(
        (
            position
            for position, line in enumerate(lines)
            if _FOOTER_RE.match(line)
        ),
        None,
    )
    if footer_start is not None and footer_start > 0 and lines[footer_start - 1].strip():
        problems.append("footer 前必须空一行")

    if trace_id is not None:
        expected = f"Trace-ID: {trace_id}"
        if not any(line.strip() == expected for line in lines):
            problems.append(f"footer 缺少 `{expected}`")

    return problems


def build_commit_draft(
    *,
    task_id: UUID,
    task_no: str,
    trace_id: str,
    title: str,
    requirement: str,
    commit_type: CommitType,
    scope: ReviewScope,
    review: ReviewReport,
    gate: GateResult,
    patch_hash: str,
    generation: GenerationResult | None = None,
    external_ref: str | None = None,
) -> CommitDraft:
    """把任务、评审、门禁与生成结果拼成一条确定性提交消息。"""
    symbol = generation.symbol_contract.symbol if generation else None
    depends_on = (
        list(generation.symbol_contract.depends_on) if generation else []
    )
    candidates = infer_scope_candidates(
        scope, symbol=symbol, depends_on=depends_on
    )
    scope_name = candidates[0].scope if candidates else "core"
    subject = make_subject(title, fallback=task_no)

    stats = review.stats
    symbol_note = f"涉及 {_clip(symbol, _MAX_SYMBOL_LEN)}" if symbol else "涉及代码"
    body_lines = [
        f"背景：{_clip(requirement, _MAX_BODY_TEXT)}",
        f"改动：{len(scope.files)} 个文件（{change_summary(scope)}），{symbol_note}",
        (
            f"质量：评审 {review.verdict.value}（severe {stats.severe} / "
            f"warning {stats.warning}）；门禁 {gate.verdict.value}"
        ),
    ]
    if generation and generation.assumptions:
        body_lines.append(f"假设：{_clip('；'.join(generation.assumptions), 300)}")
    body = "\n".join(body_lines)

    breaking = detect_breaking(scope)
    footer_lines = [f"Refs: {external_ref or f'task://{task_id}'}"]
    footer_lines.append(f"Trace-ID: {trace_id}")
    if breaking:
        footer_lines.append(f"BREAKING CHANGE: {breaking}")
    footer = "\n".join(footer_lines)

    message = format_message(
        commit_type=commit_type,
        scope=scope_name,
        subject=subject,
        body=body,
        footer=footer,
    )
    problems = validate_message(message, trace_id=trace_id)
    return CommitDraft(
        type=commit_type,
        scope=scope_name,
        subject=subject,
        body=body,
        footer=footer,
        message=message,
        trace_id=trace_id,
        patch_hash=patch_hash,
        scope_candidates=candidates,
        breaking=breaking,
        valid=not problems,
        errors=problems,
    )


def change_summary(scope: ReviewScope) -> str:
    """`+2/-1`：明细来自补丁解析，不再调用模型或工具。"""
    additions = sum(item.additions for item in scope.files)
    deletions = sum(item.deletions for item in scope.files)
    return f"+{additions}/-{deletions}"
