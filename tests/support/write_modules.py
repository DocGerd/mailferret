"""Load ``imap/write_*`` for one test and unload them again.

``serve`` refuses to run while they are loaded, and serve tests share the process.
"""

from __future__ import annotations

import contextlib
import importlib
import sys
from collections.abc import Iterator
from types import ModuleType

_PREFIX = "mailferret.imap.write"


def _unload() -> None:
    package = sys.modules.get("mailferret.imap")
    for name in [name for name in sys.modules if name.startswith(_PREFIX)]:
        del sys.modules[name]
    if package is not None:
        for attribute in [a for a in vars(package) if a.startswith("write_")]:
            delattr(package, attribute)


@contextlib.contextmanager
def write_modules() -> Iterator[tuple[ModuleType, ModuleType]]:
    """``(write_grammar, write_session)``, freshly imported."""
    _unload()
    try:
        session = importlib.import_module(f"{_PREFIX}_session")
        yield sys.modules[f"{_PREFIX}_grammar"], session
    finally:
        _unload()
