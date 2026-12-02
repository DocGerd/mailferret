"""Forwarded ``message/rfc822`` parts: both walks descend into them alike (T-04, T-05)."""

from __future__ import annotations

import itertools
import tracemalloc
from collections.abc import Callable

import pytest
from hypothesis import given, settings
from imapclient.response_parser import parse_fetch_response

from mailferret.content import mime
from mailferret.content.mime import (
    MimeTree,
    Note,
    PartInfo,
    attachment_fetchable,
    list_attachments,
    parse_bodystructure,
    select_body,
    walk_message,
)
from mailferret.limits import CHECK_INTERVAL, Limits
from tests.fixtures.mime_generators import (
    NESTED_CANARY,
    WRAPPED,
    Forwarded,
    Leaf,
    Model,
    Multi,
    attachment_leaf,
    expected_parts,
    forwarded_chain,
    forwarded_raw,
    forwarded_wire,
    multipart,
    text_leaf,
)
from tests.strategies.mime import forwarded_models, walk_limits
from tests.unit.content.timing import cpu_budget

FUZZ = settings(max_examples=200, deadline=None)
MIB = 1024 * 1024

SINGLE = Multi("mixed", (Leaf(), Forwarded(Leaf())))
MULTI = Multi("mixed", (Leaf(), Forwarded(Multi("mixed", (Leaf(), Leaf("application/pdf"))))))
TWO_LEVELS = Multi(
    "mixed",
    (
        Leaf(),
        Forwarded(
            Multi(
                "mixed",
                (
                    Leaf(),
                    Forwarded(
                        Multi(
                            "mixed",
                            (Leaf("text/html"), Leaf("application/pdf"), Leaf("image/png")),
                        )
                    ),
                ),
            )
        ),
    ),
)
DIGEST = Multi(
    "mixed",
    (
        Leaf(),
        Multi(
            "digest",
            (Forwarded(Leaf()), Forwarded(Multi("alternative", (Leaf(), Leaf("text/html"))), "")),
        ),
    ),
)
ROOT = Forwarded(Leaf())
_CONTAINER = (b"message", b"rfc822", None, None, None, b"7bit", 9, (None,) * 10)


def _structure(node: Model) -> object:
    text = forwarded_wire(node).encode()
    return parse_fetch_response([b"1 (UID 1 BODYSTRUCTURE " + text + b")"])[1][b"BODYSTRUCTURE"]


def _walks(node: Model, limits: Limits | None = None) -> tuple[MimeTree, MimeTree]:
    limits = limits or Limits()
    return parse_bodystructure(_structure(node), limits), walk_message(forwarded_raw(node), limits)


def _shape(tree: MimeTree) -> list[tuple[str, str, bool, int]]:
    return [(p.section, p.content_type, p.nested, p.depth) for p in tree.parts]


def _rows(tree: MimeTree) -> list[tuple[str, str, bool]]:
    return [(p.section, p.content_type, p.nested) for p in tree.parts]


def _sections(parts: tuple[PartInfo, ...]) -> list[str]:
    return [p.section for p in parts]


# --- numbering --------------------------------------------------------------------------------

_RFC822 = "message/rfc822"
_PDF = "application/pdf"


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (SINGLE, [("1", "text/plain", False), ("2", _RFC822, False), ("2.1", "text/plain", True)]),
        (
            MULTI,
            [
                ("1", "text/plain", False),
                ("2", _RFC822, False),
                ("2.1", "text/plain", True),
                ("2.2", _PDF, True),
            ],
        ),
        (
            TWO_LEVELS,
            [
                ("1", "text/plain", False),
                ("2", _RFC822, False),
                ("2.1", "text/plain", True),
                ("2.2", _RFC822, True),
                ("2.2.1", "text/html", True),
                ("2.2.2", _PDF, True),
                ("2.2.3", "image/png", True),
            ],
        ),
        (
            DIGEST,
            [
                ("1", "text/plain", False),
                ("2.1", _RFC822, False),
                ("2.1.1", "text/plain", True),
                ("2.2", _RFC822, False),
                ("2.2.1", "text/plain", True),
                ("2.2.2", "text/html", True),
            ],
        ),
        (ROOT, [("1", _RFC822, False), ("1.1", "text/plain", True)]),
    ],
)
def test_sections_inside_a_forwarded_message_follow_rfc_3501(
    model: Model, expected: list[tuple[str, str, bool]]
) -> None:
    for tree in _walks(model):
        assert _rows(tree) == expected
        assert tree.usable and tree.notes == ()


@FUZZ
@given(model=forwarded_models)
def test_both_walks_agree_with_the_rfc_3501_oracle(model: Model) -> None:
    structure, raw = _walks(model)
    expected = expected_parts(model, Limits().max_mime_depth)
    assert _shape(structure) == expected
    assert _shape(raw) == expected
    for tree in (structure, raw):
        assert NESTED_CANARY not in repr(tree)


@FUZZ
@given(model=forwarded_models, limits=walk_limits)
def test_both_walks_agree_under_lowered_limits(model: Model, limits: Limits) -> None:
    structure, raw = _walks(model, limits)
    assert _shape(structure) == _shape(raw)
    assert set(structure.notes) == set(raw.notes)
    assert structure.usable == raw.usable
    for tree in (structure, raw):
        assert all(
            len(p.section.split(".")) <= p.depth <= limits.max_mime_depth for p in tree.parts
        )


@FUZZ
@given(model=forwarded_models)
def test_nested_raw_spans_lie_inside_their_container(model: Model) -> None:
    tree = walk_message(forwarded_raw(model))
    spans = {p.section: p.span for p in tree.parts if p.content_type == _RFC822}
    for part in tree.parts:
        if not part.nested:
            continue
        owner = max((s for s in spans if part.section.startswith(s + ".")), key=len)
        outer, inner = spans[owner], part.span
        assert outer is not None and inner is not None
        assert outer[0] <= inner[0] <= inner[1] <= outer[1]


@FUZZ
@given(model=forwarded_models)
def test_nested_parts_are_never_the_body_or_extra_text(model: Model) -> None:
    for tree in _walks(model):
        selection = select_body(tree)
        assert selection.part is None or not selection.part.nested
        assert not any(p.nested for p in selection.extra)
        listed = list_attachments(tree, selection.part).items
        assert [p for p in tree.parts if p.nested] == [p for p in listed if p.nested]


# --- transfer encodings -----------------------------------------------------------------------


@pytest.mark.parametrize("encoding", [*WRAPPED, "x-unknown"])
def test_a_transfer_encoded_forwarded_message_stays_a_leaf(encoding: str) -> None:
    model = Multi("mixed", (Leaf(), Forwarded(Multi("mixed", (Leaf(), Leaf(_PDF))), encoding)))
    for tree in _walks(model):
        assert _rows(tree) == [("1", "text/plain", False), ("2", _RFC822, False)]
        assert tree.notes == ()


@pytest.mark.parametrize("encoding", [None, 7, (b"7bit",)])
def test_a_forward_without_a_readable_encoding_stays_a_leaf(encoding: object) -> None:
    node = (*_CONTAINER[:5], encoding, 9, (None,) * 10, text_leaf(), 1)
    tree = parse_bodystructure(multipart([text_leaf(), node]))
    assert _sections(tree.parts) == ["1", "2"]


def test_an_identity_encoding_is_read_in_any_case() -> None:
    for encoding in ("7BIT", " 8bit ", "Binary"):
        node = (*_CONTAINER[:5], encoding.encode(), 9, (None,) * 10, text_leaf(), 1)
        assert _sections(parse_bodystructure(multipart([text_leaf(), node])).parts) == [
            "1",
            "2",
            "2.1",
        ]


# --- malformed nesting --------------------------------------------------------------------------


@pytest.mark.parametrize("tail", [(), (None,), (b"garbage",), ((),), ([],), (7,)])
def test_a_forwarded_message_without_a_readable_structure_stays_a_listed_leaf(
    tail: tuple[object, ...],
) -> None:
    tree = parse_bodystructure(multipart([text_leaf(), (*_CONTAINER, *tail)]))
    assert _sections(tree.parts) == ["1", "2"]
    assert tree.parts[1].content_type == _RFC822
    assert Note("malformed", None, "2") in tree.notes
    assert tree.usable


def test_an_unreadable_nested_part_costs_a_note_not_the_container() -> None:
    tree = parse_bodystructure(multipart([text_leaf(), (*_CONTAINER, (b"text",), 1)]))
    assert _sections(tree.parts) == ["1", "2"]
    assert Note("part_failed", None, "2.1") in tree.notes
    nested = multipart([text_leaf(), (b"x",), attachment_leaf()])
    tree = parse_bodystructure(multipart([text_leaf(), (*_CONTAINER, nested, 1)]))
    assert _sections(tree.parts) == ["1", "2", "2.1", "2.3"]
    assert Note("part_failed", None, "2.2") in tree.notes
    assert tree.usable


def _mixed(*parts: bytes) -> bytes:
    body = b"".join(b"--b\r\n" + p + b"\r\n" for p in parts) + b"--b--\r\n"
    return b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n' + body


_PLAIN = b"Content-Type: text/plain\r\n\r\nplain"


def _forward(inner: bytes, headers: bytes = b"") -> bytes:
    return b"Content-Type: message/rfc822\r\n" + headers + b"\r\n" + inner


def test_an_empty_forwarded_message_is_malformed_and_listed() -> None:
    tree = walk_message(_mixed(_PLAIN, b"Content-Type: message/rfc822\r\n\r\n"))
    assert _sections(tree.parts) == ["1", "2"]
    assert Note("malformed", None, "2") in tree.notes


def test_a_nested_multipart_without_its_closing_delimiter_keeps_its_parts() -> None:
    inner = b'Content-Type: multipart/mixed; boundary="c"\r\n\r\n--c\r\n' + _PLAIN + b"\r\n--c\r\n"
    tree = walk_message(_mixed(_PLAIN, _forward(inner + _PLAIN)))
    assert _rows(tree) == [
        ("1", "text/plain", False),
        ("2", _RFC822, False),
        ("2.1", "text/plain", True),
        ("2.2", "text/plain", True),
    ]
    assert Note("malformed", None, "2") in tree.notes


def test_a_nested_multipart_without_a_boundary_degrades_to_text() -> None:
    inner = b"Content-Type: multipart/mixed\r\n\r\n--c\r\n" + _PLAIN + b"\r\n--c--\r\n"
    tree = walk_message(_mixed(_PLAIN, _forward(inner)))
    assert _rows(tree)[2:] == [("2.1", "text/plain", True)]
    assert ("malformed", None) in {(n.kind, n.limit) for n in tree.notes}


def test_a_nested_multipart_reusing_the_outer_boundary_stays_bounded() -> None:
    inner = b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n--b\r\n' + _PLAIN + b"\r\n--b--"
    raw = _mixed(_PLAIN, _forward(inner), _PLAIN)
    tree = walk_message(raw)
    assert tree.usable
    assert len({p.section for p in tree.parts}) == len(tree.parts)
    for part in tree.parts:
        assert part.span is not None and 0 <= part.span[0] <= part.span[1] <= len(raw)


def test_a_poisoned_container_is_not_descended() -> None:
    raw = forwarded_raw(MULTI)

    def poisoned(*args: object, **kwargs: object) -> PartInfo:
        if args[3] == "2":
            raise RuntimeError("poisoned")
        return real(*args, **kwargs)  # type: ignore[arg-type]

    real = mime._raw_leaf
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(mime, "_raw_leaf", poisoned)
        tree = walk_message(raw)
    assert _sections(tree.parts) == ["1"]
    assert Note("part_failed", None, "2") in tree.notes


# --- limits inside nesting ----------------------------------------------------------------------


def test_l06_a_chain_of_forwarded_messages_is_cut_at_the_depth_limit() -> None:
    limits = Limits()
    model = forwarded_chain(40)
    for tree in _walks(model, limits):
        assert ("limit_exceeded", "L-06") in {(n.kind, n.limit) for n in tree.notes}
        assert _shape(tree) == expected_parts(model, limits.max_mime_depth)
        assert max(p.depth for p in tree.parts) == limits.max_mime_depth
        assert tree.usable


def _peak(call: Callable[[], object]) -> int:
    tracemalloc.start()
    try:
        call()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_l06_a_1000_deep_chain_is_bounded_in_both_walks() -> None:
    raw = b"Content-Type: message/rfc822\r\n\r\n" * 1000 + b"Content-Type: text/plain\r\n\r\nx"
    structure: object = text_leaf()
    for _ in range(1000):
        structure = (*_CONTAINER, structure, 1)
    limits = Limits()
    trees: list[MimeTree] = []
    assert _peak(lambda: trees.append(walk_message(raw, limits))) < MIB
    assert _peak(lambda: trees.append(parse_bodystructure(structure, limits))) < MIB
    for tree in trees:
        assert Note("limit_exceeded", "L-06") in tree.notes
        assert len(tree.parts) == limits.max_mime_depth
        assert tree.parts[-1].section == ".".join(["1"] * limits.max_mime_depth)


@pytest.mark.parametrize("filler", [b"x", b"\r\n", b"--\r\n"])
def test_l06_x_l01_a_forwarded_chain_rescan_is_bounded_at_default_limits(filler: bytes) -> None:
    limits = Limits()
    raw = b"Content-Type: message/rfc822\r\n\r\n" * 40 + b"Content-Type: text/plain\r\n\r\n"
    raw += filler * ((limits.max_message_bytes - len(raw)) // len(filler))
    with cpu_budget(5):
        tree = walk_message(raw, limits)
    assert Note("limit_exceeded", "L-06") in tree.notes and tree.usable


def test_l07_parts_inside_a_forwarded_message_count_against_the_part_limit() -> None:
    model = Multi("mixed", (Leaf(), Forwarded(Multi("mixed", tuple(Leaf() for _ in range(50))))))
    limits = Limits(max_mime_parts=10)
    for tree in _walks(model, limits):
        assert Note("limit_exceeded", "L-07") in tree.notes
        assert len(tree.parts) < limits.max_mime_parts
        assert tree.parts[2].section == "2.1"
    wide = Multi("mixed", (Leaf(), Forwarded(Multi("mixed", tuple(Leaf() for _ in range(400))))))
    for tree in _walks(wide):
        assert Note("limit_exceeded", "L-07") in tree.notes
        assert len(tree.parts) < Limits().max_mime_parts


def test_l08_a_nested_part_declaring_2_gib_is_not_fetchable() -> None:
    tree = parse_bodystructure(
        multipart([text_leaf(), (*_CONTAINER, attachment_leaf(size=2**31), 1)])
    )
    nested = tree.parts[2]
    assert nested.section == "2.1" and nested.nested
    assert not attachment_fetchable(nested)


# --- untrusted nested headers -------------------------------------------------------------------

_HOSTILE = (
    b"Content-Type: application/pdf; name*=utf-8''..%2F..%2Fa%E2%80%8B.pdf\r\n"
    b"Content-Disposition: attachment; filename*=utf-8''..%2F..%2Fa%E2%80%8B.pdf\r\n"
    b"Content-ID: <a\xe2\x80\x8b\x01b@example.com>\r\n"
    b"Content-Transfer-Encoding: base64\r\n\r\nJVBERg=="
)


def _meta(part: PartInfo) -> tuple[object, ...]:
    return (part.filename, part.content_id, part.stripped, part.disposition, part.content_type)


def test_nested_names_and_ids_are_cleaned_like_top_level_ones() -> None:
    top = walk_message(_mixed(_PLAIN, _HOSTILE)).parts[1]
    subject = b"Subject: " + NESTED_CANARY.encode() + b"\r\n"
    nested = walk_message(_mixed(_PLAIN, _forward(subject + _HOSTILE))).parts[2]
    assert nested.nested and not top.nested
    assert _meta(nested) == _meta(top)
    assert top.stripped
    leaf = (
        b"application",
        b"pdf",
        None,
        b"<a\xe2\x80\x8b\x01b@example.com>",
        None,
        b"base64",
        8,
        None,
        (b"attachment", (b"filename*", b"utf-8''..%2F..%2Fa%E2%80%8B.pdf")),
    )
    top_bs = parse_bodystructure(multipart([text_leaf(), leaf])).parts[1]
    nested_bs = parse_bodystructure(multipart([text_leaf(), (*_CONTAINER, leaf, 1)])).parts[2]
    assert _meta(nested_bs) == _meta(top_bs)
    assert top_bs.stripped


# --- selection ----------------------------------------------------------------------------------


def test_a_mail_that_only_forwards_has_no_body() -> None:
    model = Multi("mixed", (Forwarded(Multi("alternative", (Leaf(), Leaf("text/html")))),))
    for tree in _walks(model):
        selection = select_body(tree)
        assert selection.part is None and selection.extra == ()
        assert _sections(list_attachments(tree, selection.part).items) == ["1", "1.1", "1.2"]


def test_a_forward_before_the_text_does_not_displace_the_body() -> None:
    model = Multi("mixed", (Forwarded(Leaf()), Leaf("text/html"), Leaf()))
    for tree in _walks(model):
        selection = select_body(tree)
        assert selection.part is not None and selection.part.section == "2"
        assert _sections(selection.extra) == ["3"]
        assert _sections(list_attachments(tree, selection.part).items) == ["1", "1.1"]


# --- L-13 -------------------------------------------------------------------------------------


def test_an_expired_deadline_stops_the_raw_walk_with_a_note() -> None:
    tree = walk_message(forwarded_raw(TWO_LEVELS), expired=lambda: True)
    assert tree.parts == () and not tree.usable
    assert tree.notes == (Note("limit_exceeded", "L-13"),)


def test_the_walk_keeps_what_it_read_before_the_deadline() -> None:
    calls = itertools.count()
    tree = walk_message(forwarded_raw(TWO_LEVELS), expired=lambda: next(calls) >= 3)
    assert _sections(tree.parts) == ["1", "2"]
    assert tree.usable
    assert Note("limit_exceeded", "L-13") in tree.notes


def test_a_deadline_that_never_expires_changes_nothing() -> None:
    raw = forwarded_raw(TWO_LEVELS)
    assert walk_message(raw, expired=lambda: False) == walk_message(raw)


def test_the_delimiter_scan_checks_the_deadline() -> None:
    count = CHECK_INTERVAL + 50
    raw = _mixed(*[_PLAIN] * count)
    spans, closed, stopped = mime._split_multipart(raw, 0, len(raw), b"b", 10 * count, lambda: True)
    assert stopped and not closed
    assert len(spans) < CHECK_INTERVAL
    spans, closed, stopped = mime._split_multipart(
        raw, 0, len(raw), b"b", 10 * count, lambda: False
    )
    assert not stopped and closed and len(spans) == count
    calls = itertools.count()
    tree = walk_message(raw, expired=lambda: next(calls) >= 1)
    assert tree.parts == () and Note("limit_exceeded", "L-13") in tree.notes
