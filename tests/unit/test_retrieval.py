"""检索与预算测试：Query 改写、两路召回、RRF、P0–P3 裁剪。"""

from pathlib import Path
from uuid import uuid4

from core.code_parser import iter_repo_files, parse_file
from core.codegen import ContextFragment
from core.demo_project import DEMO_FILES
from core.indexer import IndexedSymbol, IndexStats, compute_index_ver
from core.retrieval import (
    Retriever,
    build_query,
    estimate_tokens,
    fit_budget,
)


class FakeIndexer:
    """不连库的索引器：每次从临时仓库现解析，接口与 DbCodeIndexer 一致。"""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._symbols: list[IndexedSymbol] = []
        for path, lang in iter_repo_files(root):
            parsed = parse_file(root, path, lang)
            for symbol in parsed.symbols:
                self._symbols.append(
                    IndexedSymbol(
                        symbol_id=uuid4(),
                        file_id=uuid4(),
                        path=parsed.path,
                        lang=parsed.lang,
                        fqn=symbol.fqn,
                        kind=symbol.kind,
                        signature=symbol.signature,
                        docstring=symbol.docstring,
                        modifiers=symbol.modifiers,
                        start_line=symbol.start_line,
                        end_line=symbol.end_line,
                    )
                )

    async def ensure_indexed(self, project_id, root, *, force=False) -> IndexStats:
        files = [(path.relative_to(self.root).as_posix(), "") for path, _ in iter_repo_files(root)]
        return IndexStats(
            project_id=project_id,
            root=str(root),
            files=len(files),
            symbols=len(self._symbols),
            index_ver=compute_index_ver(files),
            changed=False,
            duration_ms=0,
        )

    async def load_symbols(self, project_id) -> list[IndexedSymbol]:
        return list(self._symbols)

    async def index_ver(self, project_id) -> str | None:
        return "iv_test"


def _repo(tmp_path: Path) -> Path:
    for relative, content in DEMO_FILES.items():
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    return tmp_path


def _fragment(frag_id: str, priority: str, tokens: int, score: float = 0.5) -> ContextFragment:
    return ContextFragment(
        frag_id=frag_id,
        priority=priority,  # type: ignore[arg-type]
        kind="code_reference",
        source=f"repo://{frag_id}",
        content="x" * (tokens * 3),
        tokens_est=tokens,
        score=score,
    )


def test_build_query_maps_chinese_terms_and_caps_expansion() -> None:
    bundle = build_query("修复技能冷却负值导致的空引用")

    assert bundle.intent_kind == "bug_fix"
    assert "skill" in bundle.symbol_queries
    assert "cooldown" in bundle.symbol_queries
    assert len(bundle.symbol_queries) <= 8
    assert len(bundle.tokens) <= 32
    assert bundle.filters["lang"] == ["csharp"]


def test_build_query_keeps_explicit_identifiers_first() -> None:
    bundle = build_query("Fix Battle.Skill.CoolDown when cooldown is negative")

    assert bundle.symbol_queries[0] == "Battle.Skill.CoolDown"
    assert "CoolDown" in bundle.symbol_queries
    assert "cooldown" in bundle.tokens


async def test_retrieve_recalls_target_symbol_via_two_routes(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    retriever = Retriever(FakeIndexer(root), root, budget_tokens=140)

    result = await retriever.retrieve(
        project_id=uuid4(),
        requirement="技能冷却为负时读取剩余时间会空引用",
    )

    assert result.target is not None
    assert result.target.symbol == "Battle.Skill.CoolDown"
    assert result.target.container == "Battle.Skill"
    assert result.stats["routes"]["R1"] > 0
    assert result.stats["routes"]["R5"] > 0

    symbols = {fragment.symbol for fragment in result.fragments}
    assert "Battle.Skill" in symbols
    assert "Battle.Skill.CoolDown" in symbols
    assert all(fragment.frag_id for fragment in result.fragments)
    assert all(fragment.score > 0 for fragment in result.fragments)
    assert any(fragment.sources == ["R1", "R5"] for fragment in result.fragments)


async def test_build_context_applies_budget_and_keeps_p0(tmp_path: Path) -> None:
    root = _repo(tmp_path)
    retriever = Retriever(FakeIndexer(root), root, budget_tokens=120)

    bundle = await retriever.build_context(
        task_id=uuid4(),
        project_id=uuid4(),
        title="修复技能冷却负值导致的空引用",
        requirement="技能冷却为负时读取剩余时间会空引用",
        budget_tokens=120,
    )

    assert bundle.used_tokens <= 120
    assert bundle.truncated is True
    assert [fragment.priority for fragment in bundle.fragments].count("P0") >= 2
    assert bundle.dropped
    assert all(item["reason"] in {"budget", "top_k"} for item in bundle.dropped)
    assert bundle.instruction.refs == [fragment.frag_id for fragment in bundle.fragments]
    assert bundle.retrieval["enabled"] is True


def test_fit_budget_drops_p2_p3_before_p0() -> None:
    fragments = [
        _fragment("p0", "P0", 10),
        _fragment("p1", "P1", 20),
        _fragment("p2", "P2", 30),
        _fragment("p3", "P3", 5),
    ]

    result = fit_budget(fragments, 40)

    assert [item.frag_id for item in result.fragments] == ["p0", "p1", "p3"]
    assert result.used_tokens == 35
    assert {item["frag_id"] for item in result.dropped} == {"p2"}


def test_fit_budget_cites_p1_instead_of_hard_delete() -> None:
    fragments = [
        _fragment("p0", "P0", 10),
        _fragment("p1", "P1", 0),
    ]
    fragments[1].content = "y" * 300
    fragments[1].tokens_est = 100

    result = fit_budget(fragments, 50)

    assert [item.frag_id for item in result.fragments] == ["p0", "p1"]
    assert result.fragments[1].trimmed is True
    assert "引用化" in result.fragments[1].content
    assert result.degraded[0]["action"] == "cite_only"
    assert result.dropped == []


def test_fit_budget_keeps_p0_when_over_budget() -> None:
    result = fit_budget([_fragment("p0", "P0", 20)], 5)

    assert result.fragments[0].frag_id == "p0"
    assert result.used_tokens == 20
    assert result.degraded[0]["action"] == "p0_overflow"
    assert result.truncated is True


def test_estimate_tokens_is_stable() -> None:
    assert estimate_tokens("") == 1
    assert estimate_tokens("abc") == 1
    assert estimate_tokens("a" * 30) == 10
