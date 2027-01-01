"""``write/names.py``: the rules for new names, callable without a plan (A§2.5.6, T-33)."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from mailferret.limits import MAX_CREATE_FOLDER_LEVELS, MAX_FOLDER_NAME_BYTES
from tests.support.write_boxes import Box, Harness


@pytest.fixture
def view_of(w: SimpleNamespace, box: Box, tmp_path: Any) -> Callable[..., Any]:
    def view(**policy: Any) -> Any:
        harness = Harness(w, box, tmp_path, operations={}, **policy)
        return harness.read(lambda s: w.folders.load_view(s, harness.policy))

    return view


def _code(w: SimpleNamespace, call: Callable[[], Any]) -> tuple[str, str | None]:
    with pytest.raises(w.api.WriteError) as err:
        call()
    return err.value.code, err.value.limit


@pytest.mark.parametrize(
    "level", ["", ".", "..", "~a", " a", "a ", "a*", "a%", 'a"', "a\\", "a\n", "a\u200b", "e\u0301"]
)
def test_a_bad_level(w: SimpleNamespace, level: str) -> None:
    assert w.names.bad_level(level)
    assert _code(w, lambda: w.names.check_path((level,))) == ("invalid_input", None)


def test_the_path_rules(w: SimpleNamespace) -> None:
    w.names.check_path(("x" * MAX_FOLDER_NAME_BYTES,))
    assert w.names.too_long("x" * (MAX_FOLDER_NAME_BYTES + 1))
    long = ("x" * (MAX_FOLDER_NAME_BYTES + 1),)
    assert _code(w, lambda: w.names.check_path(long)) == ("limit_exceeded", "L-41")
    deep = ("a",) * (MAX_CREATE_FOLDER_LEVELS + 1)
    assert _code(w, lambda: w.names.check_path(deep)) == ("limit_exceeded", "L-100")
    assert _code(w, lambda: w.names.check_path(("#news",))) == ("invalid_input", None)


def test_fold(w: SimpleNamespace) -> None:
    assert w.names.fold("Wo\u200bRK\ufe0f") == w.names.fold("work")


def test_full_names_apply_the_prefix(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any]
) -> None:
    box.namespaces = ([("INBOX/", "/")], None, None)
    view = view_of()
    assert w.names.full_names(view, ("a",)) == w.names.Names(("INBOX/a",), "INBOX", "/")
    assert _code(w, lambda: w.names.full_names(view, ("inbox",))) == ("refused", None)


def test_a_level_with_a_delimiter(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any]
) -> None:
    box.namespaces = ([("", "/")], None, [("Shared.", ".")])
    view = view_of()
    w.names.check_no_delimiter(view, ("a",))
    for level in ("a/b", "a.b"):
        refused = _code(w, lambda level=level: w.names.check_no_delimiter(view, (level,)))
        assert refused == ("invalid_input", None)


def test_the_prefix_folder_must_be_listed(w: SimpleNamespace, view_of: Callable[..., Any]) -> None:
    view = view_of()
    for listed in (None, "Old", "INBOX", "inbox"):
        w.names.check_prefix_listed(view, listed)
    assert _code(w, lambda: w.names.check_prefix_listed(view, "Nope")) == ("refused", None)


def test_taken_names_and_listed_below(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any]
) -> None:
    del box.folders["INBOX"]
    box.add("Gone/child")
    view = view_of()
    assert {"inbox", "old"} <= w.names.taken_names(view)
    assert w.names.listed_below(view, "GONE", "/")
    assert not w.names.listed_below(view, "Old", "/")


def test_listed_below_with_an_uppercase_delimiter(
    w: SimpleNamespace, box: Box, view_of: Callable[..., Any]
) -> None:
    box.add("GoneXchild").delimiter = "X"
    assert w.names.listed_below(view_of(), "GONE", "X")


def test_below_trash(w: SimpleNamespace, view_of: Callable[..., Any]) -> None:
    view = view_of(trash_folder="Bin")
    assert w.names.below_trash(view, "Trash/a/b")
    assert w.names.below_trash(view, "bin/a")
    assert not w.names.below_trash(view, "Trash")
    assert not w.names.below_trash(view, "Old/a")
