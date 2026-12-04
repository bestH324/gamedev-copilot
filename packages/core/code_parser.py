"""C# 代码解析（第 16.2 章第六步）：tree-sitter 把仓库折成文件 + 符号。

只做一种目标语言（C#），但把"文件 → 符号"的边界定清楚：
`parse_file()` 不碰数据库、不读配置，索引器与检索器都复用它。

符号口径对齐第 15.2.3 章 `code_symbols`：
- `fqn`：`命名空间.类型.成员`，嵌套类型用点号继续拼；
- `kind`：class / struct / interface / enum / record / method / constructor /
  property / field / event / enum_member；
- `start_line` / `end_line` 为 1-based 闭区间，检索时按行回读正文。

tree-sitter 语法包有 ABI 15，必须配 tree-sitter >= 0.25；版本在 pyproject 锁死，
升级按第 2.8 章 O3 流程走。
"""

import hashlib
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import tree_sitter_c_sharp as _csharp
from tree_sitter import Language, Node, Parser

# 扩展名 → 语言名；Demo 只开 C#，以后加语言在这里加一项
LANG_BY_SUFFIX: dict[str, str] = {".cs": "csharp"}

# 目标仓库里不参与索引的目录（构建产物、引擎缓存、第三方包）
EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".svn",
        ".hg",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        "bin",
        "obj",
        "Library",
        "Temp",
        "Logs",
        "Build",
        "Builds",
        "UserSettings",
        "Packages",
    }
)

_TYPE_KINDS: dict[str, str] = {
    "class_declaration": "class",
    "struct_declaration": "struct",
    "interface_declaration": "interface",
    "enum_declaration": "enum",
    "record_declaration": "record",
    "record_struct_declaration": "record",
}

_MEMBER_KINDS: dict[str, str] = {
    "method_declaration": "method",
    "constructor_declaration": "constructor",
    "destructor_declaration": "destructor",
    "operator_declaration": "operator",
    "property_declaration": "property",
    "indexer_declaration": "indexer",
    "event_declaration": "event",
}

# 方法返回类型不是 field，而是 name 之前的类型节点
_RETURN_TYPE_NODES: frozenset[str] = frozenset(
    {
        "predefined_type",
        "identifier",
        "qualified_name",
        "generic_name",
        "nullable_type",
        "array_type",
        "tuple_type",
        "ref_type",
        "pointer_type",
    }
)

_LANGUAGE = Language(_csharp.language())


class ParseError(Exception):
    """解析器不可用或文件无法按目标语言解析。"""


@dataclass(frozen=True)
class ParsedSymbol:
    fqn: str
    kind: str
    signature: str
    docstring: str | None
    modifiers: tuple[str, ...]
    start_line: int
    end_line: int


@dataclass(frozen=True)
class ParsedFile:
    path: str
    lang: str
    sha: str
    size_bytes: int
    symbols: tuple[ParsedSymbol, ...] = ()
    # 语法树带 ERROR 节点：仍然落文件与能认出的符号，但标记出来
    has_errors: bool = False


@dataclass
class _Collector:
    source: bytes
    symbols: list[ParsedSymbol] = field(default_factory=list)


def language_for(path: Path | str) -> str | None:
    return LANG_BY_SUFFIX.get(Path(path).suffix.lower())


def iter_repo_files(
    root: Path,
    *,
    max_file_bytes: int = 512_000,
) -> Iterator[tuple[Path, str]]:
    """按确定性顺序遍历目标仓库里可索引的源码文件。"""
    root = root.resolve()
    if not root.is_dir():
        return

    for current, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            name for name in dirnames if name not in EXCLUDED_DIRS and not name.startswith(".")
        )
        for filename in sorted(filenames):
            path = Path(current) / filename
            lang = language_for(path)
            if lang is None:
                continue
            try:
                if not path.is_file() or path.stat().st_size > max_file_bytes:
                    continue
            except OSError:
                continue
            yield path, lang


def parse_file(root: Path, path: Path, lang: str | None = None) -> ParsedFile:
    """解析单个文件；路径统一成 posix 相对路径。"""
    root = root.resolve()
    path = path.resolve()
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ParseError(f"读取失败：{path}（{exc}）") from exc

    relative = path.relative_to(root).as_posix()
    return parse_source(
        data,
        path=relative,
        lang=lang or language_for(path) or "csharp",
    )


def parse_source(source: bytes, *, path: str, lang: str = "csharp") -> ParsedFile:
    if lang != "csharp":
        raise ParseError(f"不支持的解析语言：{lang}")
    try:
        tree = Parser(_LANGUAGE).parse(source)
    except Exception as exc:  # noqa: BLE001 - 语法库异常统一转解析错误
        raise ParseError(f"{path} 解析失败：{exc}") from exc

    collector = _Collector(source=source)
    _walk(collector, tree.root_node, namespaces=(), containers=())

    # 同一文件里重载方法可能产生相同 fqn；保留行号区分，避免检索时互相覆盖
    unique: list[ParsedSymbol] = []
    seen: set[tuple[str, int]] = set()
    for symbol in collector.symbols:
        key = (symbol.fqn, symbol.start_line)
        if key in seen:
            continue
        seen.add(key)
        unique.append(symbol)

    return ParsedFile(
        path=path,
        lang=lang,
        sha=hashlib.sha256(source).hexdigest(),
        size_bytes=len(source),
        symbols=tuple(unique),
        has_errors=bool(tree.root_node.has_error),
    )


def _walk(
    collector: _Collector,
    node: Node,
    *,
    namespaces: tuple[str, ...],
    containers: tuple[str, ...],
) -> None:
    for child in node.named_children:
        if child.type == "namespace_declaration":
            name = _text(child.child_by_field_name("name"))
            parts = tuple(part for part in name.split(".") if part)
            body = child.child_by_field_name("body")
            _walk(
                collector,
                body if body is not None else child,
                namespaces=namespaces + parts,
                containers=containers,
            )
            continue

        if child.type in _TYPE_KINDS:
            _collect_type(collector, child, namespaces=namespaces, containers=containers)
            continue

        if child.type in _MEMBER_KINDS:
            name = _member_name(child)
            if name:
                fqn = ".".join((*namespaces, *containers, name))
                collector.symbols.append(
                    _symbol(
                        collector,
                        child,
                        fqn=fqn,
                        kind=_MEMBER_KINDS[child.type],
                        name=name,
                    )
                )
            body = child.child_by_field_name("body")
            if body is not None:
                _walk(collector, body, namespaces=namespaces, containers=containers)
            continue

        if child.type in {"field_declaration", "event_field_declaration"}:
            _collect_fields(
                collector,
                child,
                namespaces=namespaces,
                containers=containers,
                kind="event" if child.type == "event_field_declaration" else "field",
            )
            continue

        if child.type == "enum_member_declaration":
            name = _text(child.child_by_field_name("name"))
            if name:
                collector.symbols.append(
                    ParsedSymbol(
                        fqn=".".join((*namespaces, *containers, name)),
                        kind="enum_member",
                        signature=_clip(_text(child)),
                        docstring=_doc_comment(child),
                        modifiers=(),
                        start_line=child.start_point[0] + 1,
                        end_line=child.end_point[0] + 1,
                    )
                )
            continue

        _walk(collector, child, namespaces=namespaces, containers=containers)


def _collect_type(
    collector: _Collector,
    node: Node,
    *,
    namespaces: tuple[str, ...],
    containers: tuple[str, ...],
) -> None:
    name = _text(node.child_by_field_name("name"))
    body = node.child_by_field_name("body")
    if name:
        fqn = ".".join((*namespaces, *containers, name))
        collector.symbols.append(
            _symbol(
                collector,
                node,
                fqn=fqn,
                kind=_TYPE_KINDS[node.type],
                name=name,
            )
        )
        if body is not None:
            _walk(
                collector,
                body,
                namespaces=namespaces,
                containers=(*containers, name),
            )


def _collect_fields(
    collector: _Collector,
    node: Node,
    *,
    namespaces: tuple[str, ...],
    containers: tuple[str, ...],
    kind: str,
) -> None:
    modifiers = _modifiers(node)
    for declaration in node.named_children:
        if declaration.type != "variable_declaration":
            continue
        type_name = _text(declaration.child_by_field_name("type"))
        for declarator in declaration.named_children:
            if declarator.type != "variable_declarator":
                continue
            name = _text(declarator.child_by_field_name("name"))
            if not name:
                continue
            header = " ".join(part for part in (" ".join(modifiers), type_name, name) if part)
            collector.symbols.append(
                ParsedSymbol(
                    fqn=".".join((*namespaces, *containers, name)),
                    kind=kind,
                    signature=_clip(header),
                    docstring=_doc_comment(node),
                    modifiers=modifiers,
                    start_line=node.start_point[0] + 1,
                    end_line=node.end_point[0] + 1,
                )
            )


def _symbol(
    collector: _Collector,
    node: Node,
    *,
    fqn: str,
    kind: str,
    name: str,
) -> ParsedSymbol:
    return ParsedSymbol(
        fqn=fqn,
        kind=kind,
        signature=_signature(collector.source, node, kind=kind, name=name),
        docstring=_doc_comment(node),
        modifiers=_modifiers(node),
        start_line=node.start_point[0] + 1,
        end_line=node.end_point[0] + 1,
    )


def _signature(source: bytes, node: Node, *, kind: str, name: str) -> str:
    if kind in {"method", "constructor", "destructor", "operator"}:
        return _clip(_method_signature(node, kind=kind, name=name))

    body = node.child_by_field_name("body")
    accessor = _first_child_of_type(node, "accessor_list")
    stop_candidates = [part.start_byte for part in (body, accessor) if part is not None]
    stop = min(stop_candidates) if stop_candidates else node.end_byte
    header = source[node.start_byte : stop].decode("utf-8", errors="replace")
    for marker in ("=>", ";"):
        position = header.find(marker)
        if position > 0:
            header = header[:position]
    header = " ".join(header.split())

    if kind in {"property", "indexer"} and accessor is not None:
        accessors: list[str] = []
        for child in accessor.named_children:
            if child.type == "accessor_declaration":
                accessors.append(_text(child.child_by_field_name("name")))
        suffix = " ".join(f"{item};" for item in accessors if item)
        if suffix:
            header = f"{header} {{ {suffix} }}"
    return _clip(header)


def _method_signature(node: Node, *, kind: str, name: str) -> str:
    params = node.child_by_field_name("parameters")
    params_text = _text(params)
    if kind == "constructor":
        return f"{name}{params_text}"
    if kind == "destructor":
        return f"~{name}{params_text}"
    return_type = _return_type(node)
    if return_type:
        return f"{return_type} {name}{params_text}"
    return f"{name}{params_text}"


def _return_type(node: Node) -> str:
    name_node = node.child_by_field_name("name")
    stop = name_node.start_byte if name_node is not None else node.end_byte
    for child in node.named_children:
        if child.start_byte >= stop:
            break
        if child.type in _RETURN_TYPE_NODES:
            return _text(child)
    return ""


def _modifiers(node: Node) -> tuple[str, ...]:
    return tuple(_text(child) for child in node.children if child.type == "modifier")


def _member_name(node: Node) -> str:
    return _text(node.child_by_field_name("name"))


def _first_child_of_type(node: Node, node_type: str) -> Node | None:
    for child in node.children:
        if child.type == node_type:
            return child
    return None


def _text(node: Node | None) -> str:
    if node is None:
        return ""
    return (node.text or b"").decode("utf-8", errors="replace").strip()


def _clip(text: str, limit: int = 300) -> str:
    cleaned = " ".join(text.split())
    return cleaned if len(cleaned) <= limit else f"{cleaned[: limit - 1]}…"


def _doc_comment(node: Node) -> str | None:
    """取紧邻的 `///` XML 文档注释；普通 `//` 注释不算 docstring。"""
    lines: list[str] = []
    sibling = node.prev_named_sibling
    while sibling is not None and sibling.type == "comment":
        text = (sibling.text or b"").decode("utf-8", errors="replace").strip()
        if not text.startswith("///"):
            break
        lines.append(text)
        sibling = sibling.prev_named_sibling
    if not lines:
        return None
    return "\n".join(reversed(lines))[:2000]
