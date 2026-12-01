"""``fetch_literal``: the bytes of a fetch item, found by an upper-case key."""

from __future__ import annotations

from typing import Any

import pytest

from mailferret.query.fetch import fetch_literal


def test_the_item_is_found_whatever_the_case_of_its_name() -> None:
    assert fetch_literal({b"body[header]": b"abc"}, b"BODY[HEADER]") == b"abc"
    assert fetch_literal({b"BODY[HEADER]": b"abc"}, b"BODY[HEADER]") == b"abc"


def test_the_key_is_compared_as_given_so_a_lower_case_key_matches_nothing() -> None:
    assert fetch_literal({b"BODY[HEADER]": b"abc"}, b"body[header]") is None


def test_an_absent_item_is_none() -> None:
    assert fetch_literal({b"UID": 1}, b"BODY[HEADER]") is None
    assert fetch_literal({}, b"BODY[HEADER]") is None


@pytest.mark.parametrize("value", [None, "abc", 3, ["abc"], bytearray(b"abc")])
def test_a_value_that_is_not_bytes_is_none(value: Any) -> None:
    assert fetch_literal({b"BODY[HEADER]": value}, b"BODY[HEADER]") is None


def test_a_name_that_is_not_bytes_is_skipped() -> None:
    fields: dict[Any, Any] = {"BODY[HEADER]": b"abc", 7: b"abc"}
    assert fetch_literal(fields, b"BODY[HEADER]") is None


def test_a_later_match_is_found_past_non_matching_entries() -> None:
    fields: dict[bytes, Any] = {b"UID": 1, b"BODY[HEADER]": None, b"Body[Header]": b"ok"}
    assert fetch_literal(fields, b"BODY[HEADER]") == b"ok"
