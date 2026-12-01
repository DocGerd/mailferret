"""Content-hygiene regressions (#14, cluster 9)."""

from __future__ import annotations

import base64
from collections.abc import Iterator

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mailferret.content.headers import (
    MAX_PARAMETER_PAIRS,
    Parameters,
    decode_parameters,
    parse_header_parameters,
)
from mailferret.content.mime import PartInfo, parse_bodystructure, select_body, walk_message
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


# ``st.text`` drops surrogates from any alphabet, so the text is joined from a list.
_WITH_SURROGATES = st.lists(
    st.one_of(
        st.characters(codec="utf-8"),
        st.sampled_from([chr(0xD800), chr(0xDBFF), chr(0xDC00), chr(0xDFFF)]),
    ),
    max_size=60,
).map("".join)


@given(_WITH_SURROGATES, st.integers(0, 200))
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


# --- parameter pair cap ------------------------------------------------------------------------


def _consumed(pairs: list[tuple[str, str]]) -> tuple[Parameters, int]:
    taken = 0

    def feed() -> Iterator[tuple[str, str]]:
        nonlocal taken
        for pair in pairs:
            taken += 1
            yield pair

    return decode_parameters(feed()), taken


def test_a_header_with_many_parameters_keeps_only_the_first_pairs() -> None:
    header = "attachment; " + "; ".join(f"p{i}=v" for i in range(10_000))
    parsed = parse_header_parameters(header)
    assert parsed.truncated
    assert len(parsed.parameters.values) == MAX_PARAMETER_PAIRS
    assert "p0" in parsed.parameters.values and "p64" not in parsed.parameters.values


def test_many_pairs_of_any_name_stop_the_scan_without_reading_the_rest() -> None:
    pairs = [(f"x*bad*name{i}", "v") for i in range(10_000)]
    result, taken = _consumed(pairs)
    assert result.truncated and result.values == {}
    assert taken == MAX_PARAMETER_PAIRS + 1


def test_exactly_the_cap_is_not_truncated() -> None:
    pairs = [(f"p{i}", "v") for i in range(MAX_PARAMETER_PAIRS)]
    result, taken = _consumed(pairs)
    assert not result.truncated and len(result.values) == MAX_PARAMETER_PAIRS
    assert taken == MAX_PARAMETER_PAIRS
    assert decode_parameters([*pairs, ("extra", "v")]).truncated


def test_continuations_beyond_the_cap_are_dropped() -> None:
    pairs = [(f"filename*{i}", chr(ord("a") + i % 26)) for i in range(200)]
    result = decode_parameters(pairs)
    assert result.truncated
    assert len(result.values["filename"]) == MAX_PARAMETER_PAIRS


# --- PartInfo.stripped -------------------------------------------------------------------------

ZWSP = chr(0x200B)
RLO = chr(0x202E)

Pairs = tuple[tuple[str, str], ...]
Case = tuple[Pairs, Pairs | None, str | None, bool]

STRIPPED_CASES: dict[str, Case] = {
    "clean": ((("name", "a.txt"),), (("filename", "a.txt"),), "<c@example.com>", False),
    "disposition_filename": ((), (("filename", f"a{ZWSP}b.txt"),), None, True),
    "type_name": ((("name", f"a{RLO}b.txt"),), None, None, True),
    "extended_filename": ((), (("filename*", "utf-8''a%E2%80%AEb.txt"),), None, True),
    "continued_filename": (
        (),
        (("filename*0", f"a{ZWSP}"), ("filename*1", "b.txt")),
        None,
        True,
    ),
    "content_id": ((), None, f"<a{ZWSP}b@example.com>", True),
    "custom_parameter": ((("x-note", f"a{ZWSP}b"),), (("filename", "a.txt"),), None, False),
    "charset_parameter": ((("charset", f"utf-8{ZWSP}"),), (("filename", "a.txt"),), None, False),
    "unused_type_name": (
        (("name", f"a{ZWSP}b"),),
        (("filename", "clean.txt"),),
        None,
        False,
    ),
    "filename_emptied_by_stripping": ((), (("filename", ZWSP),), None, True),
    "filename_emptied_then_type_name": (
        (("name", "b.txt"),),
        (("filename", ZWSP),),
        None,
        True,
    ),
    "disposition_custom_parameter": (
        (),
        (("size", f"1{ZWSP}"), ("filename", "a.txt")),
        None,
        False,
    ),
}


def _bodystructure(case: Case) -> tuple[object, ...]:
    ctype, dispo, cid, _ = case
    flat = tuple(item for pair in ctype for item in pair) or None
    disposition = (
        (b"ATTACHMENT", tuple(item for pair in dispo for item in pair))
        if dispo is not None
        else None
    )
    return (
        b"APPLICATION",
        b"OCTET-STREAM",
        flat,
        cid.encode() if cid else None,
        None,
        b"BASE64",
        10,
        None,
        disposition,
        None,
        None,
    )


def _raw(case: Case) -> bytes:
    ctype, dispo, cid, _ = case
    quote = '"{}"'.format
    type_line = "; ".join(["application/octet-stream", *(f"{k}={quote(v)}" for k, v in ctype)])
    lines = [f"Content-Type: {type_line}"]
    if dispo is not None:
        lines.append(
            "Content-Disposition: "
            + "; ".join(["attachment", *(f"{k}={quote(v)}" for k, v in dispo)])
        )
    if cid is not None:
        lines.append(f"Content-ID: {cid}")
    return ("\r\n".join(lines) + "\r\n\r\nbody").encode()


@pytest.mark.parametrize("name", STRIPPED_CASES)
def test_the_bodystructure_path_flags_stripped_names_and_ids(name: str) -> None:
    case = STRIPPED_CASES[name]
    part = parse_bodystructure(_bodystructure(case)).parts[0]
    assert part.stripped is case[3]


@pytest.mark.parametrize("name", STRIPPED_CASES)
def test_the_raw_path_flags_stripped_names_and_ids(name: str) -> None:
    case = STRIPPED_CASES[name]
    part = walk_message(_raw(case)).parts[0]
    assert part.stripped is case[3]


def test_a_stripped_filename_is_still_shown_without_the_characters() -> None:
    case = STRIPPED_CASES["disposition_filename"]
    part = parse_bodystructure(_bodystructure(case)).parts[0]
    assert part.filename == "ab.txt" and part.stripped


def test_parameters_name_the_values_that_lost_characters() -> None:
    result = decode_parameters(
        [("filename", f"a{ZWSP}b"), ("size", "1"), ("name*", "x''c%E2%80%AEd")]
    )
    assert result.stripped and result.stripped_names == {"filename", "name"}
    clean = decode_parameters([("filename", "ab")])
    assert not clean.stripped and clean.stripped_names == frozenset()


# --- a multipart whose boundary lies past the parameter cap ------------------------------------

CANARY = "CANARY-HIDDEN-TEXT"


def _alternative(boundary_at: int, others: int) -> bytes:
    params = [f"p{i}=v" for i in range(others)]
    params.insert(boundary_at, 'boundary="bb"')
    html = f"<p>Shown</p><div style='display:none'>{CANARY}</div>"
    return (
        f"Content-Type: multipart/alternative; {'; '.join(params)}\r\n\r\n"
        f"--bb\r\nContent-Type: text/html\r\n\r\n{html}\r\n--bb--\r\n"
    ).encode()


def test_a_boundary_past_the_parameter_cap_does_not_expose_the_body_as_text() -> None:
    tree = walk_message(_alternative(MAX_PARAMETER_PAIRS, MAX_PARAMETER_PAIRS))
    assert tree.usable
    assert [p.content_type for p in tree.parts] == ["application/octet-stream"]
    assert select_body(tree).part is None
    assert any(n.kind == "limit_exceeded" and n.limit == "L-05" for n in tree.notes)


def test_the_same_message_with_the_boundary_in_range_still_parses() -> None:
    tree = walk_message(_alternative(0, MAX_PARAMETER_PAIRS - 1))
    assert [p.content_type for p in tree.parts] == ["text/html"]
    assert not any(n.limit == "L-05" for n in tree.notes)


def test_a_boundary_cut_short_by_the_parameter_cap_is_never_used() -> None:
    params = [f"p{i}=v" for i in range(MAX_PARAMETER_PAIRS - 1)]
    html = f"<p>Shown</p><div style='display:none'>{CANARY}</div>"
    head = f"boundary*0=bb; {'; '.join(params)}; boundary*1=zz"
    raw = (
        f"Content-Type: multipart/alternative; {head}\r\n\r\n"
        f"--bb\r\nContent-Type: text/html\r\n\r\n{html}\r\n--bb--\r\n"
    ).encode()
    tree = walk_message(raw)
    assert [p.content_type for p in tree.parts] == ["application/octet-stream"]
    assert select_body(tree).part is None
    assert any(n.kind == "limit_exceeded" and n.limit == "L-05" for n in tree.notes)


# --- a header block cut by L-05 ----------------------------------------------------------------

_CUT_LIMITS = Limits(max_header_bytes=256)


def _cut_between_segments(prefix: str = "") -> bytes:
    html = f"<p>Shown</p><div style='display:none'>{CANARY}</div>"
    pad = " ".join(f"x{i}=v;" for i in range(60))
    return (
        f"{prefix}Content-Type: multipart/alternative; boundary*0=bb;\r\n"
        f" {pad}\r\n boundary*1=zz\r\n\r\n"
        f"--bb\r\nContent-Type: text/html\r\n\r\n{html}\r\n--bb--\r\n"
    ).encode()


def test_a_boundary_read_from_a_cut_header_block_is_never_used() -> None:
    tree = walk_message(_cut_between_segments(), _CUT_LIMITS)
    assert [p.content_type for p in tree.parts] == ["application/octet-stream"]
    assert select_body(tree, _CUT_LIMITS).part is None
    assert any(n.kind == "limit_exceeded" and n.limit == "L-05" for n in tree.notes)


def test_a_nested_part_with_a_cut_header_block_is_opaque() -> None:
    inner = _cut_between_segments().decode()
    raw = (
        f'Content-Type: multipart/mixed; boundary="o"\r\n\r\n--o\r\n{inner}\r\n--o--\r\n'
    ).encode()
    tree = walk_message(raw, _CUT_LIMITS)
    assert [p.content_type for p in tree.parts] == ["application/octet-stream"]
    assert select_body(tree, _CUT_LIMITS).part is None


def test_a_header_block_within_the_cap_is_read_as_before() -> None:
    raw = b"Content-Type: text/html\r\n\r\n<p>x</p>"
    assert [p.content_type for p in walk_message(raw, _CUT_LIMITS).parts] == ["text/html"]
