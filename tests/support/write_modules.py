"""Load the write modules for one test and unload them again.

``serve`` refuses to run while they are loaded, and serve tests share the process.
``mailferret.imap.write_*``, ``mailferret.write`` and ``server.write_tools`` go as one unit:
unloading only one leaves
two ``WriteScope`` classes, and ``connect_write`` checks the exact type.
"""

from __future__ import annotations

import contextlib
import importlib
import sys
from collections.abc import Iterator
from types import ModuleType, SimpleNamespace

_IMAP_PREFIX = "mailferret.imap.write"
_PACKAGE = "mailferret.write"
_TOOLS = "mailferret.server.write_tools"
_MODULES = (
    "api",
    "names",
    "folders",
    "engine",
    "move",
    "trash",
    "create_folder",
    "delete_folder",
    "rename_folder",
)


def _unload() -> None:
    for name in [n for n in sys.modules if n.startswith((_IMAP_PREFIX, _PACKAGE, _TOOLS))]:
        del sys.modules[name]
    imap = sys.modules.get("mailferret.imap")
    if imap is not None:
        for attribute in [a for a in vars(imap) if a.startswith("write_")]:
            delattr(imap, attribute)
    root = sys.modules.get("mailferret")
    if root is not None and "write" in vars(root):
        delattr(root, "write")
    server = sys.modules.get("mailferret.server")
    if server is not None and "write_tools" in vars(server):
        delattr(server, "write_tools")


@contextlib.contextmanager
def write_modules() -> Iterator[tuple[ModuleType, ModuleType]]:
    """``(write_grammar, write_session)``, freshly imported."""
    _unload()
    try:
        session = importlib.import_module(f"{_IMAP_PREFIX}_session")
        yield sys.modules[f"{_IMAP_PREFIX}_grammar"], session
    finally:
        _unload()


@contextlib.contextmanager
def write_package() -> Iterator[SimpleNamespace]:
    """Every module of ``mailferret.write`` by name, plus ``grammar`` and ``session``."""
    with write_modules() as (grammar, session):
        loaded = {name: importlib.import_module(f"{_PACKAGE}.{name}") for name in _MODULES}
        yield SimpleNamespace(grammar=grammar, session=session, **loaded)
