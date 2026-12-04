"""检索与上下文装配（第 16.2 章第六步 / 第 10.5、10.3 章）。

Demo 只开两路召回，但把第 10 章的接口口径保留下来：
- 查询改写：`QueryBundle`（原文 / 意图 / 词项 / 符号查询 / 过滤）；
- R1 符号精确 + R5 关键词，两路各排各的，再用 RRF 融合（禁止分数直接相加）；
- 融合后按 P0–P3 装预算，装不下按 P3 → P2 → P1（引用化）裁剪，P0 永不裁；
- 每次装配都记录"用了哪几段、裁了哪几段、为什么"，写进 context.json 与 N1 事件。

真实向量路 R2、结构路 R3、模板路 R4 与重排模型不在 Demo 范围（第 16.1 章）。
"""

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from time import perf_counter
from typing import Any, Literal
from uuid import UUID

from core.codegen import ContextBundle, ContextFragment, StructuredInstruction
from core.indexer import IndexedSymbol, Indexer

# RRF 常量与权重（第 10.5.5 章）；Demo 只有 R1/R5 两路
RRF_K = 60
ROUTE_WEIGHTS: dict[str, float] = {"R1": 1.0, "R5": 0.6}
ROUTES: tuple[str, ...] = ("R1", "R5")

_PRIORITY_RANK: dict[str, int] = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
_TYPE_KINDS = frozenset({"class", "struct", "interface", "enum", "record"})

# 中文需求 → 检索词。真实实现来自 `term_map:project`（第 10.5.3 章）；
# Demo 用内置表兜底，保证"技能冷却负值"能落到 Skill.CoolDown。
DEFAULT_GLOSSARY: dict[str, tuple[str, ...]] = {
    "冷却时间": ("cooldown", "cool down"),
    "冷却": ("cooldown", "cool down"),
    "技能": ("skill",),
    "剩余时间": ("remaining", "remaining seconds"),
    "剩余": ("remaining",),
    "负值": ("negative",),
    "空引用": ("null reference", "nullreferenceexception", "null"),
    "修复": ("fix", "repair"),
    "异常": ("exception", "error"),
    "报错": ("error", "exception"),
    "崩溃": ("crash", "exception"),
    "战斗": ("battle",),
    "角色": ("character", "actor"),
    "武器": ("weapon",),
    "伤害": ("damage",),
    "生命": ("health", "hp"),
    "配置": ("config", "configuration"),
    "新增": ("add", "create"),
    "实现": ("implement",),
}

_ASCII_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
_CAMEL_PART = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|\b)|[A-Z]?[a-z]+|\d+")
_STOPWORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "for",
        "with",
        "when",
        "which",
        "this",
        "that",
        "from",
        "is",
        "are",
        "be",
        "bug",
        "fix",
        "add",
        "create",
        "implement",
        "repair",
    }
)
_BUG_HINTS = ("修复", "错误", "异常", "空引用", "崩溃", "bug", "fix", "error", "exception")
_FEATURE_HINTS = ("新增", "实现", "添加", "feature", "add", "implement")


def estimate_tokens(text: str) -> int:
    """粗略 token 估算：与既有 N1/N2 口径一致（3 字符 ≈ 1 token）。"""
    return max(1, len(text) // 3)


def _short_hash(value: str, size: int = 10) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:size]


def _identifier_parts(value: str) -> list[str]:
    parts = [item.lower() for item in _CAMEL_PART.findall(value)]
    return [item for item in parts if item]


def _variants(value: str) -> list[str]:
    """`CoolDown` → cool / down / cooldown；中文别名里的空格也压平。"""
    cleaned = value.strip()
    result: list[str] = []
    candidates = (
        cleaned.lower(),
        cleaned.lower().replace(" ", ""),
        cleaned.lower().replace("_", ""),
    )
    for item in candidates:
        if item and item not in result:
            result.append(item)
    compact = "".join(_identifier_parts(cleaned))
    if compact and compact not in result:
        result.append(compact)
    for part in _identifier_parts(cleaned):
        if part not in result:
            result.append(part)
    return result


@dataclass(frozen=True)
class QueryBundle:
    raw: str
    intent_kind: str
    tokens: tuple[str, ...]
    symbol_queries: tuple[str, ...]
    filters: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "raw": self.raw,
            "intent": {"kind": self.intent_kind},
            "tokens": list(self.tokens),
            "symbol_queries": list(self.symbol_queries),
            "filters": self.filters,
        }


def build_query(
    requirement: str,
    *,
    glossary: dict[str, tuple[str, ...]] | None = None,
) -> QueryBundle:
    """结构化 QueryBundle：中文术语映射 + 标识符扩展 + 膨胀控制。"""
    raw = requirement.strip()
    terms = glossary or DEFAULT_GLOSSARY
    # 先按出现位置、再按词长排序：需求里最先提到的实体是更强的目标信号
    present_terms = sorted(
        (term for term in terms if term in raw),
        key=lambda term: (raw.find(term), -len(term)),
    )

    explicit = [item for item in _ASCII_IDENTIFIER.findall(raw) if len(item) >= 2]

    tokens: list[str] = []
    for item in explicit:
        for variant in _variants(item):
            if variant not in tokens:
                tokens.append(variant)

    for term in present_terms:
        for alias in terms[term]:
            for variant in _variants(alias):
                if variant not in tokens:
                    tokens.append(variant)

    symbol_queries: list[str] = []
    for item in explicit:
        if item.lower() in _STOPWORDS:
            continue
        if item not in symbol_queries:
            symbol_queries.append(item)
        tail = item.rsplit(".", 1)[-1]
        if tail not in symbol_queries:
            symbol_queries.append(tail)
    for term in present_terms:
        for alias in terms[term]:
            compact = alias.replace(" ", "").replace("_", "")
            if compact and compact.lower() not in _STOPWORDS and compact not in symbol_queries:
                symbol_queries.append(compact)

    # 膨胀控制：符号查询 ≤8，关键词词项 ≤32（第 10.5.3 章）
    symbol_queries = symbol_queries[:8]
    tokens = [item for item in tokens if len(item) >= 2][:32]

    lowered = raw.lower()
    if any(hint in lowered for hint in _BUG_HINTS):
        intent = "bug_fix"
    elif any(hint in lowered for hint in _FEATURE_HINTS):
        intent = "feature"
    else:
        intent = "general"

    return QueryBundle(
        raw=raw,
        intent_kind=intent,
        tokens=tuple(tokens),
        symbol_queries=tuple(symbol_queries),
        filters={"lang": ["csharp"]},
    )


@dataclass(frozen=True)
class TargetInfo:
    symbol: str
    kind: str
    file: str
    language: str
    container: str | None
    start_line: int | None
    end_line: int | None


@dataclass(frozen=True)
class RetrievalResult:
    req_id: str
    frag_set_id: str
    index_ver: str | None
    fragments: list[ContextFragment]
    dropped: list[dict[str, Any]]
    degraded: bool
    degraded_reason: str | None
    stats: dict[str, Any]
    elapsed_ms: int
    target: TargetInfo | None


@dataclass(frozen=True)
class BudgetResult:
    fragments: list[ContextFragment]
    used_tokens: int
    dropped: list[dict[str, Any]]
    degraded: list[dict[str, Any]]
    truncated: bool


class Retriever:
    """检索入口：索引器 + 仓库根目录 + 预算。"""

    def __init__(
        self,
        indexer: Indexer,
        repo_root: Path,
        *,
        budget_tokens: int = 140,
        top_k: int = 8,
        max_snippet_chars: int = 6000,
        glossary: dict[str, tuple[str, ...]] | None = None,
    ) -> None:
        if budget_tokens < 1:
            raise ValueError("budget_tokens 至少为 1")
        if top_k < 1:
            raise ValueError("top_k 至少为 1")
        self._indexer = indexer
        self._root = Path(repo_root).resolve()
        self._budget_tokens = budget_tokens
        self._top_k = top_k
        self._max_snippet_chars = max_snippet_chars
        self._glossary = glossary

    @property
    def budget_tokens(self) -> int:
        return self._budget_tokens

    async def retrieve(
        self,
        *,
        project_id: UUID,
        requirement: str,
        task_id: UUID | None = None,
        node: str = "N1",
        query: str | None = None,
        top_k: int | None = None,
    ) -> RetrievalResult:
        started = perf_counter()
        limit = top_k or self._top_k
        bundle = build_query(query or requirement, glossary=self._glossary)
        req_id = f"rq_{_short_hash(f'{project_id}:{bundle.raw}')}"

        stats = await self._indexer.ensure_indexed(project_id, self._root)
        symbols = await self._indexer.load_symbols(project_id)
        requirement_fragment = _requirement_fragment(
            task_id=task_id or project_id,
            requirement=requirement,
        )

        if not symbols:
            return RetrievalResult(
                req_id=req_id,
                frag_set_id=f"fs_{_short_hash(req_id)}",
                index_ver=stats.index_ver,
                fragments=[requirement_fragment],
                dropped=[],
                degraded=True,
                degraded_reason="index_empty",
                stats={
                    "routes": {},
                    "symbols": 0,
                    "candidates": 0,
                    "node": node,
                    "index_changed": stats.changed,
                },
                elapsed_ms=int((perf_counter() - started) * 1000),
                target=None,
            )

        route_results = {
            "R1": _symbol_route(symbols, bundle.symbol_queries),
            "R5": _keyword_route(symbols, bundle.tokens, self._body_reader(symbols)),
        }
        candidates = _fuse(route_results)
        fragments, target, dropped = self._build_fragments(
            symbols=symbols,
            candidates=candidates,
            requirement_fragment=requirement_fragment,
            limit=limit,
            project_id=project_id,
            symbol_queries=bundle.symbol_queries,
        )

        elapsed_ms = int((perf_counter() - started) * 1000)
        degraded_reason = "parse_errors" if stats.parse_errors else None
        return RetrievalResult(
            req_id=req_id,
            frag_set_id=f"fs_{_short_hash(f'{req_id}:{stats.index_ver}')}",
            index_ver=stats.index_ver,
            fragments=fragments,
            dropped=dropped,
            degraded=degraded_reason is not None,
            degraded_reason=degraded_reason,
            stats={
                "routes": {route: len(items) for route, items in route_results.items()},
                "symbols": len(symbols),
                "candidates": len(candidates),
                "node": node,
                "index_changed": stats.changed,
                "parse_errors": list(stats.parse_errors),
            },
            elapsed_ms=elapsed_ms,
            target=target,
        )

    async def build_context(
        self,
        *,
        task_id: UUID,
        project_id: UUID,
        title: str,
        requirement: str,
        node: str = "N1",
        budget_tokens: int | None = None,
    ) -> ContextBundle:
        result = await self.retrieve(
            project_id=project_id,
            requirement=requirement,
            task_id=task_id,
            node=node,
        )
        budget = fit_budget(
            result.fragments,
            budget_tokens or self._budget_tokens,
            p1_cite_only=True,
        )
        target = result.target
        instruction = StructuredInstruction(
            goal=requirement.strip(),
            target={
                "symbol": target.symbol if target else None,
                "container": target.container if target else None,
                "file": target.file if target else None,
                "language": target.language if target else "csharp",
                "start_line": target.start_line if target else None,
                "end_line": target.end_line if target else None,
            },
            constraints=_constraints(target),
            acceptance=[
                "目标文件可编译",
                "现有 public 成员签名不变",
                "不引入新依赖与弃用 API",
            ],
            refs=[fragment.frag_id for fragment in budget.fragments],
        )
        return ContextBundle(
            task_id=task_id,
            goal=instruction.goal,
            instruction=instruction,
            fragments=budget.fragments,
            budget_tokens=budget_tokens or self._budget_tokens,
            used_tokens=budget.used_tokens,
            dropped=[*result.dropped, *budget.dropped],
            degraded=budget.degraded,
            truncated=budget.truncated,
            index_ver=result.index_ver,
            retrieval={
                "enabled": True,
                "fallback": False,
                "fallback_reason": None,
                "req_id": result.req_id,
                "frag_set_id": result.frag_set_id,
                "index_ver": result.index_ver,
                "routes": result.stats.get("routes", {}),
                "candidates": result.stats.get("candidates", 0),
                "elapsed_ms": result.elapsed_ms,
                "degraded_reason": result.degraded_reason,
                "target": target.symbol if target else None,
            },
        )

    def _body_reader(self, symbols: list[IndexedSymbol]) -> Any:
        cache: dict[str, list[str]] = {}

        def read(symbol: IndexedSymbol) -> str:
            if symbol.start_line is None or symbol.end_line is None:
                return ""
            lines = cache.get(symbol.path)
            if lines is None:
                try:
                    lines = (
                        (self._root / symbol.path)
                        .read_text(encoding="utf-8", errors="replace")
                        .splitlines()
                    )
                except OSError:
                    lines = []
                cache[symbol.path] = lines
            start = max(symbol.start_line - 1, 0)
            return "\n".join(lines[start : symbol.end_line])

        return read

    def _build_fragments(
        self,
        *,
        symbols: list[IndexedSymbol],
        candidates: list[tuple[float, tuple[str, ...], IndexedSymbol]],
        requirement_fragment: ContextFragment,
        limit: int,
        project_id: UUID,
        symbol_queries: tuple[str, ...],
    ) -> tuple[list[ContextFragment], TargetInfo | None, list[dict[str, Any]]]:
        if not candidates:
            return [requirement_fragment], None, []

        by_fqn = {symbol.fqn: symbol for symbol in symbols}
        by_id = {item[2].symbol_id: item for item in candidates}
        type_candidates = [item for item in candidates if item[2].kind in _TYPE_KINDS]
        member_candidates = [item for item in candidates if item[2].kind not in _TYPE_KINDS]
        # 目标优先取"最能代表需求"的成员：先看符号名精确度（按需求提及顺序加权），
        # 再看融合分。类只作为骨架，不抢成员的 target 位置。
        member_candidates.sort(
            key=lambda item: (
                -_target_score(item[2], symbol_queries),
                -item[0],
                _symbol_order(item[2]),
            )
        )
        target_entry = member_candidates[0] if member_candidates else candidates[0]
        target_symbol = target_entry[2]
        container_fqn = (
            target_symbol.fqn if target_symbol.kind in _TYPE_KINDS else target_symbol.container
        )
        container: IndexedSymbol | None = None
        container_entry = None
        if container_fqn and container_fqn in by_fqn:
            container_entry = by_id.get(by_fqn[container_fqn].symbol_id)
            candidate = by_fqn[container_fqn]
            if candidate.kind in _TYPE_KINDS:
                container = candidate
        if container is None and type_candidates:
            first_type = type_candidates[0]
            # 只接受与目标同文件的类型，避免把不相干的类塞进 P0
            if first_type[2].path == target_symbol.path:
                container = first_type[2]
                container_entry = first_type

        target: TargetInfo | None = _target_info(target_symbol)
        fragments: list[ContextFragment] = [requirement_fragment]
        used_fqns: set[str] = set()

        if container is not None:
            entry = container_entry or target_entry
            container_fragment = _code_fragment(
                self._root,
                container,
                project_id=project_id,
                priority="P0",
                kind="code_skeleton",
                score=entry[0],
                sources=entry[1],
                max_chars=self._max_snippet_chars,
            )
            if container_fragment.content:
                fragments.append(container_fragment)
                used_fqns.add(container.fqn)

        if target_symbol.fqn not in used_fqns:
            target_fragment = _code_fragment(
                self._root,
                target_symbol,
                project_id=project_id,
                priority="P0",
                kind="code_snippet",
                score=target_entry[0],
                sources=target_entry[1],
                max_chars=self._max_snippet_chars,
            )
            if target_fragment.content:
                fragments.append(target_fragment)
                used_fqns.add(target_symbol.fqn)
            else:
                # 文件读不到时不让 N1 拿着空上下文继续，交给上层回退
                target = None

        extras: list[ContextFragment] = []
        for score, sources, symbol in candidates:
            if symbol.fqn in used_fqns:
                continue
            priority: Literal["P0", "P1", "P2", "P3"]
            if symbol.kind in _TYPE_KINDS or score >= 0.75:
                priority = "P1"
            elif score >= 0.35:
                priority = "P2"
            else:
                priority = "P3"
            fragment = _code_fragment(
                self._root,
                symbol,
                project_id=project_id,
                priority=priority,
                kind="code_reference",
                score=score,
                sources=sources,
                max_chars=self._max_snippet_chars,
            )
            if fragment.content:
                extras.append(fragment)
                used_fqns.add(symbol.fqn)

        extras.sort(key=lambda item: (-item.score, _PRIORITY_RANK[item.priority], item.frag_id))
        fragments.extend(extras[: max(limit - 1, 0)])

        dropped: list[dict[str, Any]] = [
            _drop_record(fragment, reason="top_k") for fragment in extras[max(limit - 1, 0) :]
        ]
        return fragments, target, dropped


def _requirement_fragment(
    *,
    task_id: UUID,
    requirement: str,
) -> ContextFragment:
    content = requirement.strip()
    return ContextFragment(
        frag_id="fr_req",
        priority="P0",
        kind="requirement",
        source=f"task://{task_id}",
        content=content,
        tokens_est=estimate_tokens(content),
        score=1.0,
        sources=["task"],
    )


def _target_info(symbol: IndexedSymbol) -> TargetInfo:
    container = symbol.container if symbol.kind not in _TYPE_KINDS else None
    return TargetInfo(
        symbol=symbol.fqn,
        kind=symbol.kind,
        file=symbol.path,
        language=symbol.lang,
        container=container,
        start_line=symbol.start_line,
        end_line=symbol.end_line,
    )


def _constraints(target: TargetInfo | None) -> list[str]:
    constraints = [
        "保持目标符号的公开签名与可见性不变",
        "只修改目标文件，不引入新依赖",
        "沿用项目既有命名与代码风格",
    ]
    if target is not None:
        constraints[1] = f"只修改 {target.file}，不引入新依赖"
    return constraints


def _symbol_route(
    symbols: list[IndexedSymbol],
    queries: tuple[str, ...],
) -> list[tuple[float, IndexedSymbol]]:
    if not queries:
        return []
    scored: list[tuple[float, IndexedSymbol]] = []
    for symbol in symbols:
        best = 0.0
        for query in queries:
            best = max(best, _match_score(query, symbol))
        if best >= 0.55:
            scored.append((best, symbol))
    scored.sort(key=lambda item: (-item[0], _symbol_order(item[1])))
    return scored


def _match_score(query: str, symbol: IndexedSymbol) -> float:
    name = symbol.name.lower()
    fqn = symbol.fqn.lower()
    queries = _variants(query)
    name_parts = set(_identifier_parts(symbol.name))
    fqn_parts = set(_identifier_parts(symbol.fqn))
    best = 0.0
    for item in queries:
        score = 0.0
        if item in (name, fqn):
            score = 1.0
        elif fqn.endswith(f".{item}"):
            score = 0.97
        elif name.startswith(item):
            score = 0.9
        elif item in name:
            score = 0.85
        elif item in fqn:
            score = 0.8
        elif item and set(_identifier_parts(item)) <= name_parts:
            score = 0.88
        elif item and set(_identifier_parts(item)) <= fqn_parts:
            score = 0.72
        best = max(best, score)
    return best


def _target_score(symbol: IndexedSymbol, queries: tuple[str, ...]) -> float:
    """目标符号打分：查询越靠前（需求越早提到）权重越高。"""
    best = 0.0
    for index, query in enumerate(queries):
        weight = max(0.6, 1.0 - index * 0.08)
        best = max(best, _match_score(query, symbol) * weight)
    return round(best, 4)


def _keyword_route(
    symbols: list[IndexedSymbol],
    tokens: tuple[str, ...],
    read_body: Any,
) -> list[tuple[float, IndexedSymbol]]:
    if not tokens:
        return []
    scored: list[tuple[float, IndexedSymbol]] = []
    for symbol in symbols:
        fields = " ".join(
            part
            for part in (
                symbol.fqn,
                symbol.signature or "",
                symbol.docstring or "",
                " ".join(symbol.modifiers),
            )
            if part
        ).lower()
        body = read_body(symbol).lower()
        matched = 0
        hits = 0
        for token in tokens:
            field_hits = fields.count(token)
            body_hits = body.count(token)
            if field_hits or body_hits:
                matched += 1
            hits += field_hits * 2 + body_hits
        if matched == 0:
            continue
        coverage = matched / len(tokens)
        tf = hits / (hits + 3)
        score = 0.65 * coverage + 0.35 * tf
        if score > 0:
            scored.append((round(score, 4), symbol))
    scored.sort(key=lambda item: (-item[0], _symbol_order(item[1])))
    return scored


def _fuse(
    routes: dict[str, list[tuple[float, IndexedSymbol]]],
) -> list[tuple[float, tuple[str, ...], IndexedSymbol]]:
    """RRF：score = Σ w_route × 1/(k + rank)，再按总权重归一化到 0–1。"""
    merged: dict[Any, dict[str, Any]] = {}
    for route in ROUTES:
        items = routes.get(route, [])
        weight = ROUTE_WEIGHTS[route]
        for rank, (_, symbol) in enumerate(items, start=1):
            entry = merged.setdefault(
                symbol.symbol_id,
                {"symbol": symbol, "score": 0.0, "sources": []},
            )
            entry["score"] += weight / (RRF_K + rank)
            entry["sources"].append(route)

    total_weight = sum(ROUTE_WEIGHTS.values())
    fused = [
        (
            round(entry["score"] * RRF_K / total_weight, 4),
            tuple(entry["sources"]),
            entry["symbol"],
        )
        for entry in merged.values()
    ]
    fused.sort(key=lambda item: (-item[0], _symbol_order(item[2])))
    return fused


def _symbol_order(symbol: IndexedSymbol) -> tuple[Any, ...]:
    kind_rank = 0 if symbol.kind in _TYPE_KINDS else 1
    return (
        kind_rank,
        symbol.path,
        symbol.start_line if symbol.start_line is not None else 10**9,
        symbol.fqn,
    )


def _code_fragment(
    root: Path,
    symbol: IndexedSymbol,
    *,
    project_id: UUID,
    priority: Literal["P0", "P1", "P2", "P3"],
    kind: str,
    score: float,
    sources: tuple[str, ...],
    max_chars: int,
) -> ContextFragment:
    content = _read_symbol_text(root, symbol)
    trimmed = False
    if len(content) > max_chars:
        content = f"{content[:max_chars]}\n…（片段超长，已截断）"
        trimmed = True
    frag_id = f"fr_{_short_hash(f'{project_id}:{symbol.path}:{symbol.fqn}:{symbol.start_line}', 8)}"
    source = f"repo://{symbol.path}"
    if symbol.start_line is not None and symbol.end_line is not None:
        source = f"{source}#L{symbol.start_line}-L{symbol.end_line}"
    return ContextFragment(
        frag_id=frag_id,
        priority=priority,
        kind=kind,
        source=source,
        content=content,
        tokens_est=estimate_tokens(content),
        score=score,
        sources=list(sources),
        symbol=symbol.fqn,
        path=symbol.path,
        start_line=symbol.start_line,
        end_line=symbol.end_line,
        trimmed=trimmed,
    )


def _read_symbol_text(root: Path, symbol: IndexedSymbol) -> str:
    if symbol.start_line is None or symbol.end_line is None:
        return ""
    try:
        lines = (root / symbol.path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    start = max(symbol.start_line - 1, 0)
    return "\n".join(lines[start : symbol.end_line])


def fit_budget(
    fragments: list[ContextFragment],
    budget_tokens: int,
    *,
    p1_cite_only: bool = True,
) -> BudgetResult:
    """按 P0–P3 装预算：P0 永不裁，P1 只引用化，P2/P3 可丢。"""
    if budget_tokens < 1:
        raise ValueError("budget_tokens 至少为 1")

    p0 = [item for item in fragments if item.priority == "P0"]
    rest = sorted(
        (item for item in fragments if item.priority != "P0"),
        key=lambda item: (
            _PRIORITY_RANK[item.priority],
            -item.score,
            item.frag_id,
        ),
    )

    kept: list[ContextFragment] = []
    dropped: list[dict[str, Any]] = []
    degraded: list[dict[str, Any]] = []
    used = 0

    p0_tokens = sum(item.tokens_est for item in p0)
    if p0_tokens > budget_tokens:
        degraded.append(
            {
                "action": "p0_overflow",
                "budget_tokens": budget_tokens,
                "p0_tokens": p0_tokens,
                "frag_ids": [item.frag_id for item in p0],
            }
        )
    kept.extend(p0)
    used += p0_tokens

    for fragment in rest:
        if used + fragment.tokens_est <= budget_tokens:
            kept.append(fragment)
            used += fragment.tokens_est
            continue

        if fragment.priority == "P1" and p1_cite_only:
            citation = fragment.model_copy(
                update={
                    "content": (
                        f"[引用化] {fragment.symbol or fragment.frag_id} 见 "
                        f"{fragment.source}（预算不足，原文已裁剪）"
                    ),
                    "trimmed": True,
                }
            )
            citation.tokens_est = estimate_tokens(citation.content)
            if used + citation.tokens_est <= budget_tokens:
                kept.append(citation)
                used += citation.tokens_est
                degraded.append(
                    {
                        "frag_id": fragment.frag_id,
                        "priority": fragment.priority,
                        "action": "cite_only",
                        "original_tokens": fragment.tokens_est,
                        "tokens_est": citation.tokens_est,
                    }
                )
                continue

        dropped.append(_drop_record(fragment, reason="budget"))

    return BudgetResult(
        fragments=kept,
        used_tokens=used,
        dropped=dropped,
        degraded=degraded,
        truncated=bool(dropped or degraded),
    )


def _drop_record(fragment: ContextFragment, *, reason: str) -> dict[str, Any]:
    return {
        "frag_id": fragment.frag_id,
        "priority": fragment.priority,
        "kind": fragment.kind,
        "source": fragment.source,
        "symbol": fragment.symbol,
        "score": fragment.score,
        "tokens_est": fragment.tokens_est,
        "reason": reason,
    }
