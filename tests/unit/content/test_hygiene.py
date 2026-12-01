"""Content-hygiene regressions (#14, cluster 9)."""

from __future__ import annotations

import base64

import pytest

from mailferret.content.mime import PartInfo
from mailferret.content.precut import PreCut, precut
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
