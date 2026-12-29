"""T-28: only the write modules, ``write/`` and ``server/write_tools/`` import ``imap/write_*``
(A§2.5.1)."""

from __future__ import annotations

import subprocess
import sys

import pytest

from tests.interfaces.test_write_smtp_isolation import (
    PKG,
    SRC,
    _module_of,
    imported_modules,
)

PREFIX = "mailferret.imap.write"
IMPORTERS = {"mailferret.imap.write_grammar", "mailferret.imap.write_session"}
IMPORTER_PACKAGES = ("mailferret.write", "mailferret.server.write_tools")
_PACKAGE_PREFIXES = tuple(f"{p}." for p in IMPORTER_PACKAGES)


def _hits(source: str, module: str, is_package: bool = False) -> set[str]:
    found = imported_modules(source, module, is_package)
    return {name for name in found if name.startswith(PREFIX)}


def test_no_other_module_imports_the_write_session_or_grammar() -> None:
    offenders: dict[str, set[str]] = {}
    for path in PKG.rglob("*.py"):
        module, is_package = _module_of(path)
        if module in IMPORTERS or f"{module}.".startswith(
            tuple(f"{p}." for p in IMPORTER_PACKAGES)
        ):
            continue
        if hits := _hits(path.read_text(encoding="utf-8"), module, is_package):
            offenders[str(path.relative_to(SRC))] = hits
    assert not offenders


@pytest.mark.parametrize(
    "source",
    [
        "import mailferret.imap.write_session",
        "from mailferret.imap import write_grammar",
        "from . import write_session",
        "def f():\n    from .write_grammar import WriteScope",
    ],
)
def test_the_scan_sees_every_import_form(source: str) -> None:
    assert _hits(source, "mailferret.imap.session")


def test_the_read_side_and_the_server_load_no_write_module() -> None:
    code = (
        "import sys\n"
        "import mailferret.imap, mailferret.server.serve, mailferret.cli\n"
        "import mailferret.cli.setup, mailferret.cli.doctor, mailferret.cli.approve\n"
        "import mailferret.server.app, mailferret.server.runtime\n"
        f"prefixes = ({PREFIX!r}, 'mailferret.smtp', *{IMPORTER_PACKAGES!r})\n"
        "sys.exit(any(name.startswith(prefixes) for name in sys.modules))\n"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0  # noqa: S603
