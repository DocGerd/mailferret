"""R§9: ``serve`` refuses to run once a write or SMTP module is loaded."""

from __future__ import annotations

import importlib
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mailferret.server import serve as serve_module

PREFIXES = ("mailferret.write", "mailferret.smtp", "mailferret.imap.write")


def _forbidden() -> list[str]:
    return [name for name in sys.modules if name.startswith(PREFIXES)]


@pytest.fixture(autouse=True)
def _no_forbidden_modules() -> Iterator[None]:
    saved = {name: sys.modules.pop(name) for name in _forbidden()}
    try:
        yield
    finally:
        for name in _forbidden():
            del sys.modules[name]
        sys.modules.update(saved)


@pytest.fixture
def untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object, **__: object) -> None:
        raise AssertionError("serve went past the import check")

    for name in ("build_runtime", "configure_logging", "load", "build_server"):
        monkeypatch.setattr(serve_module, name, fail)


def test_clean_process_passes() -> None:
    assert serve_module.check_read_only_imports() is None


def test_concurrent_import_cannot_break_the_scan() -> None:
    added: list[str] = []

    def tracer(frame: types.FrameType, event: str, arg: object) -> Any:
        if event == "line" and frame.f_code.co_filename == serve_module.__file__:
            name = f"_mf_concurrent_{len(added)}"
            added.append(name)
            sys.modules[name] = types.ModuleType(name)
        return tracer

    sys.settrace(tracer)
    try:
        serve_module.check_read_only_imports()
    finally:
        sys.settrace(None)
        for name in added:
            sys.modules.pop(name, None)
    assert added


@pytest.mark.parametrize(
    "name",
    [
        "mailferret.writer_x",
        "mailferret.smtp_x",
        "mailferret.write",
        "mailferret.smtp.api",
        "mailferret.imap.write_grammar",
        "mailferret.imap.write_session",
    ],
)
@pytest.mark.usefixtures("untouched")
def test_serve_refuses_before_anything_else(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    with pytest.raises(serve_module.ServeRefused, match=f"refusing to serve.*{name}"):
        serve_module.serve(Path("unused.toml"))


@pytest.mark.parametrize("name", ["mailferret.server.write_tools", "mailferret.rewrite"])
def test_only_the_module_prefixes_are_refused(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    assert serve_module.check_read_only_imports() is None


@pytest.mark.parametrize("name", ["mailferret.write", "mailferret.smtp"])
def test_dynamic_import_of_the_interface_package_is_refused(name: str) -> None:
    importlib.import_module(name)
    with pytest.raises(serve_module.ServeRefused, match=name):
        serve_module.check_read_only_imports()


@pytest.mark.parametrize("name", ["mailferret.imap.write_grammar", "mailferret.imap.write_session"])
def test_an_import_of_a_write_module_is_refused(name: str) -> None:
    package = sys.modules["mailferret.imap"]
    try:
        importlib.import_module(name)
        with pytest.raises(serve_module.ServeRefused, match=name):
            serve_module.check_read_only_imports()
    finally:
        for module in ("write_grammar", "write_session"):
            vars(package).pop(module, None)
