"""``any_header``: a flat OR chain of HEADER keys with literal values (T-09)."""

from __future__ import annotations

from mailferret.imap import literal
from mailferret.query.criteria import any_header


def test_no_term_is_no_criteria() -> None:
    assert any_header([]) == []


def test_one_term_is_a_bare_header_key() -> None:
    assert any_header([("Subject", b"x")]) == ["HEADER", "Subject", literal(b"x")]


def test_terms_chain_as_prefix_ors_with_the_last_one_bare() -> None:
    assert any_header([("A", b"x"), ("B", b"y"), ("C", b"z")]) == [
        "OR",
        "HEADER",
        "A",
        literal(b"x"),
        "OR",
        "HEADER",
        "B",
        literal(b"y"),
        "HEADER",
        "C",
        literal(b"z"),
    ]


def test_two_terms_have_exactly_one_or() -> None:
    keys = any_header([("A", b"x"), ("B", b"y")])
    assert keys.count("OR") == 1
    assert keys[0] == "OR"


def test_the_value_is_always_a_literal_never_a_plain_string() -> None:
    value = b'x" OR HEADER B "y'
    keys = any_header([("A", value), ("B", b"y")])
    assert [type(key) for key in keys if not isinstance(key, str)] == [literal, literal]
    assert keys[3] == value
