"""Content-hygiene regressions (#14, cluster 9)."""

from __future__ import annotations

import base64

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mailferret.content.mime import PartInfo
from mailferret.content.precut import PreCut, precut
from mailferret.content.truncate import Truncated, truncate_text_bytes
from mailferret.limits import Limits


def _part(encoding: str = "7bit") -> PartInfo:
    return PartInfo("1", "text/plain", encoding, None, 1)


LIMITS = Limits(max_part_bytes=16)


def test_input_within_the_limit_is_decoded_whole() -> None:
    assert precut(_part(), b"hello", LIMITS) == PreCut(b"hello", False, False, False)


def test_input_over_the_limit_is_cut_and_incomplete() -> None:
    got = precut(_part(), b"x" * 40, LIMITS)
    assert got == PreCut(b"x" * 16, True, True, False)


def test_a_partial_fetch_is_incomplete_but_not_cut() -> None:
    got = precut(_part(), b"abc", LIMITS, partial=True)
    assert got == PreCut(b"abc", False, True, False)


def test_the_cut_comes_before_transfer_decoding() -> None:
    encoded = base64.b64encode(b"A" * 100)
    got = precut(_part("base64"), encoded, LIMITS)
    assert got.cut and got.incomplete
    assert got.raw == b"A" * 12  # 16 encoded bytes, partial group dropped


def test_an_incomplete_quoted_printable_escape_is_dropped() -> None:
    got = precut(_part("quoted-printable"), b"a" * 15 + b"=C3=A4", LIMITS)
    assert got.cut and got.raw == b"a" * 15


@pytest.mark.parametrize("encoding", ["uuencode", "x-unknown", "base64url"])
def test_an_unknown_encoding_is_undecodable_and_keeps_the_cut_input(encoding: str) -> None:
    got = precut(_part(encoding), b"y" * 40, LIMITS)
    assert got == PreCut(b"y" * 16, True, True, True)


# --- truncate_text_bytes and lone surrogates ---------------------------------------------------

FFFD = chr(0xFFFD)
PAIR = chr(0xD83D) + chr(0xDE00)


@pytest.mark.parametrize(
    ("text", "limit", "expected", "cut"),
    [
        ("\ud800abc", 100, FFFD + "abc", False),
        ("ab\udc00cd", 100, "ab" + FFFD + "cd", False),
        ("abc\udfff", 100, "abc" + FFFD, False),
        ("\ud800abc", 6, FFFD + "abc", False),
        ("\ud800abc", 5, FFFD + "ab", True),
        ("ab\udc00cd", 4, "ab", True),
        ("ab\udc00cd", 5, "ab" + FFFD, True),
        ("ab\udc00cd", 6, "ab" + FFFD + "c", True),
        ("abc\ud800", 5, "abc", True),
        ("abc\ud800", 6, "abc" + FFFD, False),
        (PAIR, 6, FFFD + FFFD, False),
        (PAIR, 5, FFFD, True),
    ],
)
def test_a_lone_surrogate_becomes_fffd_before_the_cut(
    text: str, limit: int, expected: str, cut: bool
) -> None:
    result = truncate_text_bytes(text, limit)
    assert result == Truncated(expected, cut, True)
    assert result.text.encode("utf-8")
    assert len(result.text.encode("utf-8")) <= limit


def test_text_without_surrogates_is_not_flagged_stripped() -> None:
    assert truncate_text_bytes("abc", 10) == Truncated("abc", False, False)
    assert truncate_text_bytes("abcdef", 3) == Truncated("abc", True, False)
    assert truncate_text_bytes("a�b", 10).stripped is False


@given(st.text(max_size=60), st.integers(0, 200))
def test_truncate_text_bytes_is_strict_utf8_prefix_of_the_cleaned_text(
    text: str, limit: int
) -> None:
    cleaned = "".join(FFFD if "\ud800" <= c <= "\udfff" else c for c in text)
    result = truncate_text_bytes(text, limit)
    encoded = result.text.encode("utf-8")
    assert len(encoded) <= limit
    assert cleaned.startswith(result.text)
    assert result.truncated == (len(cleaned.encode("utf-8")) > limit)
    assert result.stripped == (cleaned != text)
