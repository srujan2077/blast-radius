"""Tree-sitter AST ingestor extracting Function, Class, CALLS, and IMPORTS graph data."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pathspec import PathSpec

try:
    import tree_sitter_python as tspython
    import tree_sitter_typescript as tstypescript
    from tree_sitter import Language, Node, Parser
except ImportError:  # pragma: no cover - optional in non-AST test environments
    tspython = None  # type: ignore[assignment]
    tstypescript = None  # type: ignore[assignment]
    Language = None  # type: ignore[misc,assignment]
    Node = Any  # type: ignore[misc,assignment]
    Parser = None  # type: ignore[misc,assignment]

from stis.graph import queries
from stis.graph.client import Neo4jClient

logger = logging.getLogger(__name__)

_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "dist",
        "build",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
    }
)


def _load_gitignore_spec(repo_path: Path) -> PathSpec | None:
    """Load `.gitignore` patterns from the repository root if present."""
    gitignore_path = repo_path / ".gitignore"
    if not gitignore_path.is_file():
        return None
    try:
        lines = gitignore_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return PathSpec.from_lines("gitignore", lines)
    except Exception as exc:
        logger.warning("Failed to parse .gitignore at %s: %s", gitignore_path, exc)
        return None

PYTHON_QUERY_SCM = """
(function_definition name: (identifier) @function.name) @function.def
(class_definition name: (identifier) @class.name) @class.def
(call function: (_) @call.target) @call.expr
(import_statement) @import.stmt
(import_from_statement) @import.from
"""

TYPESCRIPT_QUERY_SCM = """
(function_declaration name: (identifier) @function.name) @function.def
(method_definition name: (property_identifier) @method.name) @method.def
(class_declaration name: (type_identifier) @class.name) @class.def
(call_expression function: (_) @call.target) @call.expr
(import_statement) @import.stmt
"""


@dataclass
class _SymbolDef:
    """Extracted function or class metadata from a parsed file."""

    symbol_id: str
    name: str
    file_path: str
    start_line: int
    end_line: int
    kind: str


@dataclass
class _CallSite:
    """Extracted call site inside a parsed file."""

    caller_func_id: str
    caller_file: str
    callee_name: str
    line: int


@dataclass
class _ParsedFile:
    """Intermediate AST extraction result for one source file."""

    file_path: str
    language: str
    functions: list[_SymbolDef] = field(default_factory=list)
    classes: list[_SymbolDef] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)
    calls: list[_CallSite] = field(default_factory=list)


def _build_parser(language: Any) -> Any:
    """Construct a Tree-sitter Parser compatible with 0.21 and 0.22+ APIs."""
    try:
        return Parser(language)
    except TypeError:
        parser = Parser()
        if hasattr(parser, "set_language"):
            parser.set_language(language)
        else:
            parser.language = language
        return parser


def _node_text(node: Node, source: bytes) -> str:
    """Decode UTF-8 source slice for a Tree-sitter AST node."""
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _extract_callee_name(func_node: Node | None, source: bytes) -> str:
    """Extract the final identifier name from a call target AST node."""
    if func_node is None:
        return ""
    if func_node.type in ("identifier", "property_identifier"):
        return _node_text(func_node, source)
    if func_node.type in ("attribute", "member_expression"):
        attr = func_node.child_by_field_name("attribute") or func_node.child_by_field_name(
            "property"
        )
        if attr is not None:
            return _node_text(attr, source)
    raw = _node_text(func_node, source).strip()
    return raw.split(".")[-1] if "." in raw else raw


class ASTIngestor:
    """Walks Python and TypeScript/TSX files to build AST nodes and dependency edges."""

    def __init__(self, repo_path: str | Path, neo4j_client: Neo4jClient) -> None:
        """Initialize the AST ingestor.

        Args:
            repo_path: Root path of the repository to scan.
            neo4j_client: Active Neo4jClient instance.
        """
        self.repo_path = Path(repo_path)
        self.client = neo4j_client
        self._parsers: dict[str, Any] = {}
        self._init_parsers()

    def _init_parsers(self) -> None:
        """Initialize Tree-sitter parsers for Python, TypeScript, and TSX."""
        if Parser is None or Language is None or tspython is None or tstypescript is None:
            logger.warning(
                "Tree-sitter packages not available; AST parsing will be skipped."
            )
            return
        try:
            self._parsers[".py"] = ("python", _build_parser(Language(tspython.language())))
            self._parsers[".ts"] = (
                "typescript",
                _build_parser(Language(tstypescript.language_typescript())),
            )
            self._parsers[".tsx"] = (
                "tsx",
                _build_parser(Language(tstypescript.language_tsx())),
            )
        except Exception as exc:
            logger.warning("Failed to initialize Tree-sitter languages: %s", exc)
            self._parsers = {}

    def _parse_python(self, file_path: str, source: bytes, root: Node) -> _ParsedFile:
        """Traverse a Python AST to collect functions, classes, imports, and calls."""
        parsed = _ParsedFile(file_path=file_path, language="python")
        module_caller_id = f"{file_path}:<module>:1"

        def walk(node: Node, current_func_id: str) -> None:
            active_func_id = current_func_id
            if node.type == "function_definition":
                name_node = node.child_by_field_name("name")
                if name_node is not None:
                    name = _node_text(name_node, source)
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    sym_id = f"{file_path}:{name}:{start_line}"
                    parsed.functions.append(
                        _SymbolDef(
                            symbol_id=sym_id,
                            name=name,
                            file_path=file_path,
                            start_line=start_line,
                            end_line=end_line,
                            kind="function",
                        )
                    )
                    active_func_id = sym_id
            elif node.type == "class_definition":
                name_node = node.child_by_field_name("name")
                if name_node is not None:
                    name = _node_text(name_node, source)
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    parsed.classes.append(
                        _SymbolDef(
                            symbol_id=f"{file_path}:{name}:{start_line}",
                            name=name,
                            file_path=file_path,
                            start_line=start_line,
                            end_line=end_line,
                            kind="class",
                        )
                    )
            elif node.type == "import_statement":
                for child in node.named_children:
                    mod = _node_text(child, source).split(" as ")[0].strip()
                    if mod:
                        parsed.imports.append(mod)
            elif node.type == "import_from_statement":
                mod_node = node.child_by_field_name("module_name")
                if mod_node is not None:
                    mod = _node_text(mod_node, source).strip()
                    if mod:
                        parsed.imports.append(mod)
                        for child in node.named_children:
                            if child != mod_node and child.type in (
                                "dotted_name",
                                "aliased_import",
                            ):
                                sym = _node_text(child, source).split(" as ")[0].strip()
                                if sym and sym != "*":
                                    parsed.imports.append(f"{mod}.{sym}")
            elif node.type == "call":
                callee = _extract_callee_name(node.child_by_field_name("function"), source)
                if callee:
                    parsed.calls.append(
                        _CallSite(
                            caller_func_id=active_func_id,
                            caller_file=file_path,
                            callee_name=callee,
                            line=node.start_point[0] + 1,
                        )
                    )

            for child in node.children:
                walk(child, active_func_id)

        walk(root, module_caller_id)
        return parsed

    def _parse_typescript(
        self,
        file_path: str,
        language: str,
        source: bytes,
        root: Node,
    ) -> _ParsedFile:
        """Traverse a TypeScript/TSX AST to collect symbols, imports, and calls."""
        parsed = _ParsedFile(file_path=file_path, language=language)
        module_caller_id = f"{file_path}:<module>:1"

        def walk(node: Node, current_func_id: str) -> None:
            active_func_id = current_func_id
            if node.type in ("function_declaration", "method_definition"):
                name_node = node.child_by_field_name("name")
                if name_node is not None:
                    name = _node_text(name_node, source)
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    sym_id = f"{file_path}:{name}:{start_line}"
                    parsed.functions.append(
                        _SymbolDef(
                            symbol_id=sym_id,
                            name=name,
                            file_path=file_path,
                            start_line=start_line,
                            end_line=end_line,
                            kind="function",
                        )
                    )
                    active_func_id = sym_id
            elif node.type == "variable_declarator":
                name_node = node.child_by_field_name("name")
                val_node = node.child_by_field_name("value")
                if name_node is not None and val_node is not None and val_node.type == "arrow_function":
                    name = _node_text(name_node, source)
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    sym_id = f"{file_path}:{name}:{start_line}"
                    parsed.functions.append(
                        _SymbolDef(
                            symbol_id=sym_id,
                            name=name,
                            file_path=file_path,
                            start_line=start_line,
                            end_line=end_line,
                            kind="function",
                        )
                    )
                    active_func_id = sym_id
            elif node.type == "class_declaration":
                name_node = node.child_by_field_name("name")
                if name_node is not None:
                    name = _node_text(name_node, source)
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    parsed.classes.append(
                        _SymbolDef(
                            symbol_id=f"{file_path}:{name}:{start_line}",
                            name=name,
                            file_path=file_path,
                            start_line=start_line,
                            end_line=end_line,
                            kind="class",
                        )
                    )
            elif node.type == "import_statement":
                src_node = node.child_by_field_name("source")
                if src_node is not None:
                    raw = _node_text(src_node, source).strip("'\"")
                    if raw:
                        parsed.imports.append(raw)
            elif node.type == "call_expression":
                callee = _extract_callee_name(node.child_by_field_name("function"), source)
                if callee:
                    parsed.calls.append(
                        _CallSite(
                            caller_func_id=active_func_id,
                            caller_file=file_path,
                            callee_name=callee,
                            line=node.start_point[0] + 1,
                        )
                    )

            for child in node.children:
                walk(child, active_func_id)

        walk(root, module_caller_id)
        return parsed

    @staticmethod
    def _resolve_import_path(
        source_file: str,
        module_spec: str,
        known_files: set[str],
    ) -> str | None:
        """Resolve a Python dotted import or TypeScript relative import to a repo file."""
        if not module_spec:
            return None
        source_dir = Path(source_file).parent

        if module_spec.startswith("."):
            if "/" in module_spec:
                rel = (source_dir / module_spec).as_posix()
                candidates = [
                    rel,
                    f"{rel}.ts",
                    f"{rel}.tsx",
                    f"{rel}.py",
                    f"{rel}/index.ts",
                    f"{rel}/index.tsx",
                    f"{rel}/__init__.py",
                ]
            else:
                stripped = module_spec.lstrip(".")
                rel_part = stripped.replace(".", "/")
                candidates = [
                    (source_dir / f"{rel_part}.py").as_posix(),
                    (source_dir / rel_part / "__init__.py").as_posix(),
                ]
        else:
            as_path = module_spec.replace(".", "/")
            candidates = [
                f"{as_path}.py",
                f"{as_path}/__init__.py",
                f"{module_spec}.ts",
                f"{module_spec}.tsx",
                f"{module_spec}/index.ts",
            ]

        for cand in candidates:
            norm = os.path.normpath(cand).replace("\\", "/").lstrip("./")
            if norm in known_files:
                return norm
        return None

    def ingest_all(self) -> dict[str, int]:
        """Walk the repository, parse Python/TS/TSX files, and store AST graph edges.

        Returns:
            Dictionary with counts of files, functions, classes, imports, and calls.
        """
        stats: dict[str, int] = {
            "files": 0,
            "functions": 0,
            "classes": 0,
            "imports": 0,
            "calls": 0,
        }
        if not self._parsers:
            return stats

        gitignore_spec = _load_gitignore_spec(self.repo_path)
        parsed_files: list[_ParsedFile] = []
        for root_dir, dir_names, file_names in os.walk(self.repo_path):
            root_path = Path(root_dir)
            filtered_dirs: list[str] = []
            for dir_name in dir_names:
                if dir_name in _SKIP_DIRS:
                    continue
                if gitignore_spec is not None:
                    rel_dir = (root_path / dir_name).relative_to(self.repo_path).as_posix()
                    if gitignore_spec.match_file(f"{rel_dir}/"):
                        continue
                filtered_dirs.append(dir_name)
            dir_names[:] = filtered_dirs

            for file_name in sorted(file_names):
                full_path = root_path / file_name
                rel_path = full_path.relative_to(self.repo_path).as_posix()
                if gitignore_spec is not None and gitignore_spec.match_file(rel_path):
                    continue
                suffix = full_path.suffix.lower()
                if suffix not in self._parsers:
                    continue
                lang, parser = self._parsers[suffix]
                try:
                    source = full_path.read_bytes()
                    tree = parser.parse(source)
                    if suffix == ".py":
                        parsed = self._parse_python(rel_path, source, tree.root_node)
                    else:
                        parsed = self._parse_typescript(rel_path, lang, source, tree.root_node)
                    parsed_files.append(parsed)
                except Exception as exc:
                    logger.warning("Failed to parse AST for %s: %s", rel_path, exc)

        known_files = {pf.file_path for pf in parsed_files}
        func_by_name: dict[str, list[_SymbolDef]] = {}
        for pf in parsed_files:
            try:
                q_f, p_f = queries.upsert_file(pf.file_path, pf.language, "")
                self.client.run_query(q_f, p_f)
                stats["files"] += 1
            except Exception as exc:
                logger.warning("Failed to upsert AST file %s: %s", pf.file_path, exc)

            for fn in pf.functions:
                func_by_name.setdefault(fn.name, []).append(fn)
                try:
                    q_fn, p_fn = queries.upsert_function(
                        fn.name, fn.file_path, fn.start_line, fn.end_line
                    )
                    self.client.run_query(q_fn, p_fn)
                    stats["functions"] += 1
                except Exception as exc:
                    logger.warning("Failed to upsert Function %s: %s", fn.symbol_id, exc)

            for cls in pf.classes:
                try:
                    q_cls, p_cls = queries.upsert_class(
                        cls.name, cls.file_path, cls.start_line, cls.end_line
                    )
                    self.client.run_query(q_cls, p_cls)
                    stats["classes"] += 1
                except Exception as exc:
                    logger.warning("Failed to upsert Class %s: %s", cls.symbol_id, exc)

        for pf in parsed_files:
            imported_targets: set[str] = set()
            for mod in pf.imports:
                resolved = self._resolve_import_path(pf.file_path, mod, known_files)
                if resolved and resolved != pf.file_path:
                    imported_targets.add(resolved)
                    try:
                        q_imp, p_imp = queries.link_imports(
                            pf.file_path, resolved, module=mod
                        )
                        self.client.run_query(q_imp, p_imp)
                        stats["imports"] += 1
                    except Exception as exc:
                        logger.warning(
                            "Failed to link IMPORTS %s -> %s: %s",
                            pf.file_path,
                            resolved,
                            exc,
                        )

            caller_ids = {fn.symbol_id for fn in pf.functions}
            for call in pf.calls:
                if call.caller_func_id not in caller_ids:
                    continue
                candidates = func_by_name.get(call.callee_name, [])
                if not candidates:
                    continue
                preferred = [
                    c for c in candidates if c.file_path in imported_targets
                ] or candidates
                target = preferred[0]
                if target.symbol_id == call.caller_func_id:
                    continue
                try:
                    q_call, p_call = queries.link_calls(
                        caller_func_id=call.caller_func_id,
                        callee_func_id=target.symbol_id,
                        caller_file=call.caller_file,
                        callee_file=target.file_path,
                        line=call.line,
                    )
                    self.client.run_query(q_call, p_call)
                    stats["calls"] += 1
                except Exception as exc:
                    logger.warning(
                        "Failed to link CALLS %s -> %s: %s",
                        call.caller_func_id,
                        target.symbol_id,
                        exc,
                    )

        return stats
