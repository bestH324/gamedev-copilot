"""R2 规则校验（第 7.2 章）：命名、魔数、空实现。

Demo 只做三条可机检规则，全部只查新增行（第 9.2.2 章"只查改动"）：
- 命名：public 类型/成员/字段应使用 PascalCase；
- 魔数：新增代码里的裸数字（0/1/-1 与 const 声明除外）；
- 空实现：空方法体、只返回 null/default、NotImplementedException。

规则命中即产出 `ReviewIssue`，不在这里做排序与 verdict；那是 R6 的职责。
"""

import re

from core.review import (
    ChangedFile,
    DiffLine,
    ReviewIssue,
    ReviewScope,
    RuleResult,
    in_scope,
)
from shared.enums import FixKind, ReviewSeverity

RULES = (
    "rule.review.naming-01",
    "rule.review.magic-number-01",
    "rule.review.empty-impl-01",
)

_PUBLIC_DECL_RE = re.compile(
    r"^\s*(?:\[[^\]]*\]\s*)*public\s+"
    r"(?:[\w<>\[\],?\.]+\s+)+"
    r"([A-Za-z_]\w*)\s*(?:[;{(=]|=>)"
)
_NUMBER_RE = re.compile(r"(?<![\w.])(-?\d+(?:\.\d+)?)([fFdDmMlL]?)(?![\w.])")
_EMPTY_ONE_LINE_RE = re.compile(
    r"^\s*(?:\[[^\]]*\]\s*)*(?:public|private|protected|internal)\b[^;{}]*\)\s*"
    r"(?:\{\s*\}|=>\s*(?:null|default|false|true|0)\s*;)\s*$"
)
_NOT_IMPLEMENTED_RE = re.compile(r"\bthrow\s+new\s+NotImplementedException\b")
_METHOD_SIGNATURE_RE = re.compile(
    r"^\s*(?:\[[^\]]*\]\s*)*(?:public|private|protected|internal)\b"
    r"[^;{}]*\([^;{}]*\)\s*(?:\{|=>)?\s*$"
)
_ALLOWED_NUMBERS = {"0", "1", "-1", "0.0", "1.0"}


def _code_only(line: str) -> str:
    """去掉行尾注释和字符串字面量，避免把文案里的数字/尖括号当代码。"""
    without_strings = re.sub(r'"(?:\\.|[^"\\])*"', '""', line)
    without_strings = re.sub(r"'(?:\\.|[^'\\])*'", "''", without_strings)
    return without_strings.split("//", 1)[0]


def _naming_issue(file: ChangedFile, line: DiffLine) -> list[ReviewIssue]:
    code = _code_only(line.text)
    match = _PUBLIC_DECL_RE.match(code)
    if match is None:
        return []
    name = match.group(1)
    if name[:1].isupper():
        return []
    return [
        ReviewIssue(
            severity=ReviewSeverity.WARNING,
            file=file.path,
            line=line.line_no,
            rule_id=RULES[0],
            message=f"public 成员应使用 PascalCase：{name}",
            fix_kind=FixKind.AUTO_SAFE,
            evidence=line.text.strip()[:200],
        )
    ]


def _magic_number_issue(file: ChangedFile, line: DiffLine) -> list[ReviewIssue]:
    code = _code_only(line.text)
    if "const " in code or "const\t" in code:
        # 具名常量是魔数的正确解法，不再报
        return []
    for match in _NUMBER_RE.finditer(code):
        token = match.group(1)
        if token in _ALLOWED_NUMBERS:
            continue
        return [
            ReviewIssue(
                severity=ReviewSeverity.WARNING,
                file=file.path,
                line=line.line_no,
                rule_id=RULES[1],
                message=f"出现魔数 {token}，应提取为命名常量或配置项",
                fix_kind=FixKind.GUIDED,
                evidence=line.text.strip()[:200],
            )
        ]
    return []


def _empty_implementation_issue(
    file: ChangedFile,
    line: DiffLine,
    following: list[DiffLine],
) -> list[ReviewIssue]:
    code = _code_only(line.text)
    if _NOT_IMPLEMENTED_RE.search(code):
        return [
            ReviewIssue(
                severity=ReviewSeverity.SEVERE,
                file=file.path,
                line=line.line_no,
                rule_id=RULES[2],
                message="实现体直接抛 NotImplementedException，属于未完成实现",
                fix_kind=FixKind.MANUAL,
                evidence=line.text.strip()[:200],
            )
        ]

    if _EMPTY_ONE_LINE_RE.match(code):
        return [
            ReviewIssue(
                severity=ReviewSeverity.SEVERE,
                file=file.path,
                line=line.line_no,
                rule_id=RULES[2],
                message="方法体为空，属于未完成实现",
                fix_kind=FixKind.MANUAL,
                evidence=line.text.strip()[:200],
            )
        ]

    if not _METHOD_SIGNATURE_RE.match(code) or "class " in code:
        return []

    # 空行与纯注释不算"有实现"：public void Foo()\n{\n// TODO\n}
    tail = [
        _code_only(item.text).strip()
        for item in following
        if _code_only(item.text).strip()
    ][:2]

    # 两行空体：public void Foo()\n{\n}
    if (
        code.rstrip().endswith(")")
        and len(tail) >= 2
        and tail[0] == "{"
        and tail[1] == "}"
    ):
        return [_empty_body(file, line)]
    # 签名与左花括号同行：public void Foo() {\n}
    if code.rstrip().endswith("{") and tail and tail[0] == "}":
        return [_empty_body(file, line)]
    return []


def _empty_body(file: ChangedFile, line: DiffLine) -> ReviewIssue:
    return ReviewIssue(
        severity=ReviewSeverity.SEVERE,
        file=file.path,
        line=line.line_no,
        rule_id=RULES[2],
        message="方法体为空，属于未完成实现",
        fix_kind=FixKind.MANUAL,
        evidence=line.text.strip()[:200],
    )


def _check_file(file: ChangedFile) -> list[ReviewIssue]:
    issues: list[ReviewIssue] = []
    lines = file.added
    for index, line in enumerate(lines):
        issues.extend(_naming_issue(file, line))
        issues.extend(_magic_number_issue(file, line))
        issues.extend(_empty_implementation_issue(file, line, lines[index + 1 :]))
    return issues


def run_rules(scope: ReviewScope) -> RuleResult:
    """只对 `reviewable=True` 的文件、只对新增行执行三条规则。"""
    issues: list[ReviewIssue] = []
    for file in in_scope(scope):
        issues.extend(_check_file(file))
    severe = sum(1 for issue in issues if issue.severity is ReviewSeverity.SEVERE)
    return RuleResult(
        violations=issues,
        zero_tolerance_hits=severe,
        rules_run=list(RULES),
    )
