"""Package layering (A§1, A§2): the import graph over every module in `src/mailferret`.

Covers function-local and `TYPE_CHECKING` imports and resolves relative ones. The `smtp/`
interface-only rules live in `tests/interfaces/test_write_smtp_isolation.py`; here it is only a
node with no edges.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import pytest

SRC: Final = Path(__file__).resolve().parents[2] / "src"
PKG: Final = SRC / "mailferret"

# Nodes: top-level packages, plus `limits`, `logging` and the root `__init__`/`__main__` modules.
# `__init__` is the version import (`from mailferret import __version__`).
SHARED: Final = frozenset({"limits", "logging"})
LEAVES: Final = frozenset({"limits", "logging", "subproc", "__init__", "smtp"})

# Each node -> nodes it may import, besides SHARED (which every non-leaf may import).
ALLOWED: Final[dict[str, frozenset[str]]] = {
    "__init__": frozenset(),
    "__main__": frozenset({"cli"}),
    "limits": frozenset(),
    "logging": frozenset(),
    "subproc": frozenset(),
    "write": frozenset({"approval", "imap", "query"}),
    "smtp": frozenset(),
    "aliases": frozenset({"content"}),
    "approval": frozenset(),
    "auth": frozenset({"credentials", "imap"}),
    "cli": frozenset(
        {
            "__init__",
            "approval",
            "auth",
            "config",
            "content",
            "credentials",
            "imap",
            "providers",
            "registration",
            "server",
            "subproc",
        }
    ),
    # config.schema takes the env allowlist from credentials.recipe.
    "config": frozenset({"credentials", "providers"}),
    "content": frozenset({"subproc"}),
    "credentials": frozenset({"subproc"}),
    "imap": frozenset(),
    "providers": frozenset({"config", "credentials"}),
    "query": frozenset({"aliases", "content", "imap"}),
    "registration": frozenset({"__init__"}),
    "server": frozenset(
        {
            "__init__",
            "aliases",
            "approval",
            "auth",
            "config",
            "content",
            "credentials",
            "imap",
            "providers",
            "query",
            "write",
        }
    ),
}

# config/store.py imports providers inside a function: providers imports config.schema.
LAZY_ONLY: Final = frozenset({("config", "providers")})

# Third-party or stdlib module prefix -> nodes that may import it.
EXTERNAL_OWNERS: Final[dict[str, frozenset[str]]] = {
    "socket": frozenset({"imap"}),
    "ssl": frozenset({"imap"}),
    "imaplib": frozenset({"imap"}),
    "imapclient": frozenset({"imap"}),
    "smtplib": frozenset(),
    "ftplib": frozenset(),
    "poplib": frozenset(),
    # Known exception: registration/runtime.py `pypi_has_release` makes one HTTPS request to
    # decide which launcher version `register` writes; A§1 says only IMAP uses the network.
    "http.client": frozenset({"registration"}),
    "urllib.request": frozenset(),
    "requests": frozenset(),
    "httpx": frozenset(),
    "aiohttp": frozenset(),
    "keyring": frozenset({"credentials"}),
    "secretstorage": frozenset(),
    "jeepney": frozenset(),
    "subprocess": frozenset({"subproc", "registration"}),
    "ctypes": frozenset({"subproc"}),
    "mcp": frozenset({"server"}),
    "pypdf": frozenset({"content"}),
}

PURE: Final = frozenset({"content", "aliases"})
IO_MODULES: Final = frozenset(
    {
        "ctypes",
        "getpass",
        "io",
        "multiprocessing",
        "os",
        "pathlib",
        "shutil",
        "signal",
        "socket",
        "ssl",
        "subprocess",
        "sys",
        "tempfile",
        "threading",
    }
)
# File -> I/O modules a pure package's file may still import.
PURE_EXCEPTIONS: Final[dict[str, frozenset[str]]] = {
    # Spawns the PDF worker through subproc/: environment, scratch files, interpreter path.
    "content/pdf_host.py": frozenset({"os", "pathlib", "sys", "tempfile"}),
    # Runs inside the subprocess: reads the payload from stdin and writes the result to stdout.
    "content/pdf_worker.py": frozenset({"io", "sys"}),
}
# Package -> top-level external modules (stdlib and third-party) it may import, besides the I/O
# modules PURE_EXCEPTIONS grants a file. A new import is a deliberate addition here.
PURE_IMPORTS: Final[dict[str, frozenset[str]]] = {
    "aliases": frozenset(
        {"__future__", "collections", "dataclasses", "email", "re", "typing", "unicodedata"}
    ),
    "content": frozenset(
        {
            "__future__",
            "base64",
            "binascii",
            "bisect",
            "codecs",
            "collections",
            "dataclasses",
            "enum",
            "fractions",
            "functools",
            "html",
            "itertools",
            "json",
            "lxml",
            "math",
            "pypdf",
            "re",
            "resource",
            "sysconfig",
            "types",
            "typing",
            "unicodedata",
            "urllib",
        }
    ),
}
SUBPROC_IMPORTERS_IN_PURE: Final = frozenset({"content/pdf_host.py"})

# The only module that loads a module by name; the keyring probe runs in a subprocess.
DYNAMIC_IMPORT_FILES: Final = frozenset({"credentials/keyring_probe.py"})
# Owners that load their module by name (DYNAMIC_IMPORT_FILES), so no static import shows them.
DYNAMICALLY_OWNED: Final = frozenset({("keyring", "credentials")})
CLIENT_CONFIG_NAMES: Final = ("claude_desktop_config.json", ".claude.json")


@dataclass(frozen=True)
class Import:
    file: str
    line: int
    node: str
    module: str
    target: str | None
    lazy: bool

    @property
    def where(self) -> str:
        return f"src/mailferret/{self.file}:{self.line}"


def _node_of(rel: Path) -> str:
    return rel.parts[0] if len(rel.parts) > 1 else rel.stem


def _nodes() -> set[str]:
    return {_node_of(p.relative_to(PKG)) for p in PKG.rglob("*.py")}


def _is_type_checking(test: ast.expr) -> bool:
    name = test.attr if isinstance(test, ast.Attribute) else getattr(test, "id", "")
    return name == "TYPE_CHECKING"


class _Collector(ast.NodeVisitor):
    def __init__(self, rel: Path, nodes: set[str]) -> None:
        self.rel = rel
        self.file = rel.as_posix()
        self.node = _node_of(rel)
        self.nodes = nodes
        self.package = ["mailferret", *rel.parts[:-1]]
        self.depth = 0
        self.imports: list[Import] = []

    def _add(self, line: int, module: str, target: str | None) -> None:
        self.imports.append(Import(self.file, line, self.node, module, target, lazy=self.depth > 0))

    def _function(self, node: ast.AST) -> None:
        self.depth += 1
        self.generic_visit(node)
        self.depth -= 1

    visit_FunctionDef = visit_AsyncFunctionDef = visit_Lambda = _function

    def visit_If(self, node: ast.If) -> None:
        guarded = _is_type_checking(node.test)
        self.depth += guarded
        for child in node.body:
            self.visit(child)
        self.depth -= guarded
        for child in node.orelse:
            self.visit(child)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._add(node.lineno, alias.name, "__init__" if alias.name == "mailferret" else None)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level:
            keep = len(self.package) - (node.level - 1)
            base = self.package[:keep] if keep > 0 else ["<beyond mailferret>"]
            module = ".".join([*base, *([node.module] if node.module else [])])
        else:
            module = node.module or ""
        if module != "mailferret":
            self._add(node.lineno, module, None)
            if not module.startswith("mailferret."):
                for alias in node.names:
                    self._add(node.lineno, f"{module}.{alias.name}", None)
            return
        for alias in node.names:
            target = alias.name if alias.name in self.nodes else "__init__"
            self._add(node.lineno, f"mailferret.{alias.name}", target)


def _imports_of(rel: Path, source: str, nodes: set[str]) -> list[Import]:
    collector = _Collector(rel, nodes)
    collector.visit(ast.parse(source))
    return collector.imports


def _all_imports() -> list[Import]:
    nodes = _nodes()
    found: list[Import] = []
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(PKG)
        found.extend(_imports_of(rel, path.read_text(encoding="utf-8"), nodes))
    return found


def _internal_edges() -> Iterator[tuple[Import, str]]:
    for imp in _all_imports():
        parts = imp.module.split(".")
        if parts[0] != "mailferret":
            continue
        dst = imp.target or (parts[1] if len(parts) > 1 else "__init__")
        if dst != imp.node:
            yield imp, dst


def _external(imp: Import) -> str | None:
    return None if imp.module.split(".")[0] == "mailferret" else imp.module


def _matches(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


def _fail(title: str, lines: list[str]) -> str:
    return title + ":\n" + "\n".join(sorted(set(lines)))


def test_every_package_and_top_level_module_is_in_the_table() -> None:
    nodes = _nodes()
    missing = sorted(nodes - ALLOWED.keys())
    stale = sorted(ALLOWED.keys() - nodes)
    assert not missing, f"add deliberately to ALLOWED in {Path(__file__).name}: {missing}"
    assert not stale, f"not in src/mailferret: {stale}"
    assert nodes >= SHARED
    assert nodes >= LEAVES


def test_imports_follow_the_allowed_edges() -> None:
    bad = []
    for imp, dst in _internal_edges():
        allowed = ALLOWED.get(imp.node, frozenset())
        if imp.node not in LEAVES:
            allowed = allowed | SHARED
        if dst not in allowed:
            bad.append(f"{imp.where}: {imp.node} -> {dst} ({imp.module})")
    assert not bad, _fail("edge not in ALLOWED (A§1)", bad)


def test_the_allowed_table_has_no_unused_edges() -> None:
    used = {(imp.node, dst) for imp, dst in _internal_edges()}
    unused = [
        f"{src} -> {dst}" for src, dsts in ALLOWED.items() for dst in dsts if (src, dst) not in used
    ]
    assert not unused, _fail("remove from ALLOWED", unused)


def test_leaves_import_nothing_from_mailferret() -> None:
    assert {n for n in LEAVES if ALLOWED[n]} == set()
    bad = [
        f"{imp.where}: {imp.node} -> {dst}" for imp, dst in _internal_edges() if imp.node in LEAVES
    ]
    assert not bad, _fail("a shared leaf imports another module", bad)


def test_shared_leaves_are_implicit_in_the_table() -> None:
    assert SHARED.isdisjoint(set().union(*ALLOWED.values()))


def test_lazy_only_edges_are_function_local_and_the_rest_is_acyclic() -> None:
    lazy_only_bad = [
        f"{imp.where}: {imp.node} -> {dst} must be function-local"
        for imp, dst in _internal_edges()
        if (imp.node, dst) in LAZY_ONLY and not imp.lazy
    ]
    assert not lazy_only_bad, _fail("module-level import closes a cycle", lazy_only_bad)

    graph: dict[str, set[str]] = {}
    for imp, dst in _internal_edges():
        if not imp.lazy:
            graph.setdefault(imp.node, set()).add(dst)
    state: dict[str, int] = {}

    def visit(node: str, path: list[str]) -> list[str] | None:
        state[node] = 1
        for nxt in sorted(graph.get(node, ())):
            if state.get(nxt) == 1:
                return [*path[path.index(nxt) :], nxt] if nxt in path else [node, nxt]
            if nxt not in state and (cycle := visit(nxt, [*path, nxt])):
                return cycle
        state[node] = 2
        return None

    for start in sorted(graph):
        if start not in state:
            cycle = visit(start, [start])
            assert cycle is None, f"import-time package cycle: {' -> '.join(cycle or [])}"


def _owner_violations(imports: list[Import]) -> list[str]:
    bad = []
    for imp in imports:
        module = _external(imp)
        if module is None:
            continue
        for prefix, owners in EXTERNAL_OWNERS.items():
            if _matches(module, prefix) and imp.node not in owners:
                bad.append(f"{imp.where}: {imp.node} imports {module}, owned by {sorted(owners)}")
    return bad


def test_external_modules_are_imported_only_by_their_owners() -> None:
    bad = _owner_violations(_all_imports())
    assert not bad, _fail("module outside its owner (A§1)", bad)


def test_every_external_owner_entry_is_used() -> None:
    used = {
        (prefix, imp.node)
        for imp in _all_imports()
        if (module := _external(imp)) is not None
        for prefix in EXTERNAL_OWNERS
        if _matches(module, prefix)
    }
    stale = [
        f"{prefix}: {node}"
        for prefix, owners in EXTERNAL_OWNERS.items()
        for node in sorted(owners)
        if (prefix, node) not in used and (prefix, node) not in DYNAMICALLY_OWNED
    ]
    assert not stale, _fail("owner entry without an import", stale)


def test_the_dynamic_owner_exemption_covers_only_the_loaders_and_no_static_import() -> None:
    loaders = {rel: (PKG / rel).read_text(encoding="utf-8") for rel in DYNAMIC_IMPORT_FILES}
    unowned = [
        rel
        for rel in sorted(loaders)
        if not any(
            rel.startswith(f"{node}/") and f'load("{prefix}")' in loaders[rel]
            for prefix, node in DYNAMICALLY_OWNED
        )
    ]
    assert not unowned, _fail("dynamic import file outside every exemption", unowned)
    unloaded = [
        f"{prefix}: {node}"
        for prefix, node in sorted(DYNAMICALLY_OWNED)
        if node not in EXTERNAL_OWNERS.get(prefix, frozenset())
        or not any(
            rel.startswith(f"{node}/") and f'load("{prefix}")' in text
            for rel, text in loaders.items()
        )
    ]
    assert not unloaded, _fail("exemption without an owner entry or a loader", unloaded)
    static = [
        imp.where
        for imp in _all_imports()
        for prefix, node in DYNAMICALLY_OWNED
        if (module := _external(imp)) is not None and _matches(module, prefix) and imp.node == node
    ]
    assert not static, _fail("static import of a dynamically owned module", static)


@pytest.mark.parametrize(
    "source",
    ["from urllib import request", "from http import client as c", "import urllib.request"],
)
def test_the_owner_ban_sees_every_import_form(source: str) -> None:
    assert _owner_violations(_imports_of(Path("query/x.py"), source, _nodes()))


def test_content_and_aliases_are_pure() -> None:
    bad = []
    for imp in _all_imports():
        module = _external(imp)
        if module is None or imp.node not in PURE:
            continue
        top = module.split(".")[0]
        if top in IO_MODULES and top not in PURE_EXCEPTIONS.get(imp.file, frozenset()):
            bad.append(f"{imp.where}: {imp.node} imports {module}")
    assert not bad, _fail("I/O import in a pure package", bad)


def test_pure_exceptions_are_all_used() -> None:
    used = {
        (imp.file, (_external(imp) or "").split(".")[0])
        for imp in _all_imports()
        if imp.node in PURE
    }
    unused = [
        f"{file}: {name}"
        for file, names in PURE_EXCEPTIONS.items()
        for name in names
        if (file, name) not in used
    ]
    assert not unused, _fail("remove from PURE_EXCEPTIONS", unused)


def _import_violations(imports: list[Import]) -> list[str]:
    bad = []
    for imp in imports:
        module = _external(imp)
        if module is None or imp.node not in PURE:
            continue
        top = module.split(".")[0]
        granted = PURE_IMPORTS[imp.node] | PURE_EXCEPTIONS.get(imp.file, frozenset())
        if top not in granted:
            bad.append(f"{imp.where}: {imp.node} imports {module}")
    return bad


def test_pure_packages_import_only_their_listed_modules() -> None:
    assert set(PURE_IMPORTS) == PURE
    bad = _import_violations(_all_imports())
    assert not bad, _fail("import outside PURE_IMPORTS", bad)


def test_every_pure_import_entry_is_used() -> None:
    used = {
        (imp.node, (_external(imp) or "").split(".")[0])
        for imp in _all_imports()
        if imp.node in PURE
    }
    stale = [
        f"{node}: {name}"
        for node, names in PURE_IMPORTS.items()
        for name in sorted(names)
        if (node, name) not in used
    ]
    assert not stale, _fail("remove from PURE_IMPORTS", stale)


@pytest.mark.parametrize(
    ("file", "source"),
    [
        ("content/x.py", "import random"),
        ("content/x.py", "def f():\n    import secrets"),
        ("content/x.py", "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import csv"),
        ("aliases/x.py", "from fractions import Fraction"),
        ("aliases/x.py", "import json"),
        ("content/x.py", "from ... import y"),
        ("aliases/x.py", "from .... import y"),
    ],
)
def test_the_import_allowlist_sees_every_import_form(file: str, source: str) -> None:
    assert _import_violations(_imports_of(Path(file), source, _nodes()))


def test_content_spawns_only_from_pdf_host() -> None:
    bad = [
        f"{imp.where}: {imp.module}"
        for imp, dst in _internal_edges()
        if imp.node in PURE and dst == "subproc" and imp.file not in SUBPROC_IMPORTERS_IN_PURE
    ]
    assert not bad, _fail("subproc import in a pure module", bad)
    assert {imp.node for imp, dst in _internal_edges() if dst == "subproc"} <= {
        "cli",
        "content",
        "credentials",
    }


FILE_CALLS: Final = frozenset({"open", "read_text", "read_bytes", "write_text", "write_bytes"})


def _file_calls(tree: ast.AST) -> list[tuple[int, str]]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in FILE_CALLS:
                found.append((node.lineno, name))
    return found


def _file_call_violations(rel: Path, source: str) -> list[str]:
    if _node_of(rel) not in PURE:
        return []
    return [
        f"src/mailferret/{rel.as_posix()}:{line}: {name}()"
        for line, name in _file_calls(ast.parse(source))
    ]


def test_pure_packages_do_not_open_files() -> None:
    bad = []
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(PKG)
        bad.extend(_file_call_violations(rel, path.read_text(encoding="utf-8")))
    assert not bad, _fail("file I/O in a pure package", bad)


@pytest.mark.parametrize("name", sorted(PURE_EXCEPTIONS))
def test_a_pure_exception_does_not_exempt_file_calls(name: str) -> None:
    assert _file_call_violations(Path(name), "open(path)")


# Names `from importlib... import` may bring in outside the probe; `import importlib` never.
IMPORTLIB_NAMES: Final[dict[str, frozenset[str]]] = {
    "importlib": frozenset({"resources"}),
    "importlib.metadata": frozenset({"version"}),
}
DYNAMIC_NAMES: Final = frozenset({"import_module", "__import__"})


def _dynamic_import_uses(tree: ast.AST) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(
                (node.lineno, f"import {a.name}")
                for a in node.names
                if a.name.split(".")[0] in {"builtins", "importlib"}
            )
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "builtins" or module.split(".")[0] == "importlib":
                allowed = IMPORTLIB_NAMES.get(module, frozenset())
                found.extend(
                    (node.lineno, f"from {module} import {a.name}")
                    for a in node.names
                    if a.name not in allowed
                )
            found.extend(
                (node.lineno, f"from {module} import {a.name}")
                for a in node.names
                if a.name in DYNAMIC_NAMES
            )
        elif isinstance(node, ast.Attribute | ast.Name):
            name = node.attr if isinstance(node, ast.Attribute) else node.id
            if name in DYNAMIC_NAMES:
                found.append((node.lineno, name))
    return found


def test_modules_are_not_loaded_by_name_outside_the_probe() -> None:
    bad = []
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(PKG).as_posix()
        if rel in DYNAMIC_IMPORT_FILES:
            continue
        for line, what in _dynamic_import_uses(ast.parse(path.read_text(encoding="utf-8"))):
            bad.append(f"src/mailferret/{rel}:{line}: {what}")
    assert not bad, _fail("dynamic import hides an edge", bad)


@pytest.mark.parametrize(
    "source",
    [
        "from importlib import import_module as im",
        "import importlib as x\nx.import_module('socket')",
        "from builtins import __import__ as imp",
        "import builtins",
        "from importlib.util import spec_from_file_location",
        "from importlib.metadata import import_module as im\nim('ftplib')",
        "from importlib.resources import import_module",
        "from importlib.metadata import entry_points",
        "from importlib import util",
        "from os import __import__ as imp",
        "import importlib.metadata\nimportlib.util.find_spec('x')",
        "__import__('socket')",
    ],
)
def test_the_dynamic_import_ban_sees_aliased_forms(source: str) -> None:
    assert _dynamic_import_uses(ast.parse(source))


@pytest.mark.parametrize(
    "source",
    ["from importlib import resources", "from importlib.metadata import version"],
)
def test_the_dynamic_import_ban_allows_package_data_and_metadata(source: str) -> None:
    assert not _dynamic_import_uses(ast.parse(source))


def test_client_config_files_are_named_only_by_registration() -> None:
    bad = []
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(PKG)
        if _node_of(rel) == "registration":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and any(name in node.value for name in CLIENT_CONFIG_NAMES)
            ):
                bad.append(f"src/mailferret/{rel.as_posix()}:{node.lineno}: {node.value!r}")
    assert not bad, _fail("client config file named outside registration/", bad)


TOUCHED_BY_LIMITS: Final = (
    "registration/runtime.py",
    "cli/auth.py",
    "credentials/bindings.py",
    "credentials/probe.py",
    "content/charset.py",
    "content/mime.py",
    "content/pdf_host.py",
)


def test_limits_is_importable_by_every_non_leaf_node() -> None:
    assert "limits" in SHARED
    assert SHARED.isdisjoint(LEAVES - SHARED)
    non_leaves = set(ALLOWED) - LEAVES
    assert non_leaves
    for node in non_leaves:
        assert "limits" not in ALLOWED[node], f"{node}: shared nodes are implicit in ALLOWED"
        assert "limits" in (ALLOWED[node] | SHARED)
    edges = {(imp.node, dst) for imp, dst in _internal_edges() if dst == "limits"}
    assert {node for node, _ in edges} <= non_leaves


@pytest.mark.parametrize("path", TOUCHED_BY_LIMITS)
def test_modules_with_moved_caps_import_from_limits(path: str) -> None:
    tree = ast.parse((PKG / path).read_text(encoding="utf-8"))
    assert any(
        isinstance(node, ast.ImportFrom) and node.module == "mailferret.limits"
        for node in ast.walk(tree)
    )
