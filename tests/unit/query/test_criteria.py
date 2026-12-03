"""T-09: user text can add no key, close no string, announce no literal of its own."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import pytest

from mailferret.aliases import AliasRules, prefilter_fragment
from mailferret.aliases.match import Pattern
from mailferret.limits import Limits
from mailferret.query import QueryError, SearchFilters, SearchRequest, build_criteria, search
from mailferret.query.criteria import _prefilter
from tests.support.imap_fake import FakeImapServer
from tests.support.imap_verbs import assert_read_only
from tests.unit.query.conftest import Opener
from tests.unit.query.mailbox import FakeMailbox, Msg

RULES = AliasRules.create(domains=["alias.test"])
HOSTILE = [
    'a"b',
    "a) OR ALL (b",
    "x {5}",
    "abc{3}",
    "{3}",
    "back\\slash",
    "a b",
    "UNSEEN",
    "é{4}",
    "‮a",
    "NIL",
]


def _one_search(server: FakeImapServer, filters: SearchFilters, opener: Opener) -> list[str]:
    box = FakeMailbox({1: Msg(1)})
    box.install(server)
    search(opener(server), "work", SearchRequest("INBOX", filters), RULES)
    return [c.line for c in server.commands if c.sub in ("SEARCH", "SORT")]


@pytest.mark.parametrize("text", HOSTILE)
def test_a_hostile_text_is_one_well_formed_command_with_the_text_as_a_literal(
    server: FakeImapServer, opener: Opener, text: str
) -> None:
    searches = _one_search(server, SearchFilters(subject=text, sender=text), opener)
    assert len(searches) == 1
    assert searches[0].count("<lit>") == 2
    literals = [line for line in server.wire if line.startswith("<literal ")]
    expected = text.encode("utf-8").decode("latin-1")
    assert [line.split(">", 1)[1] for line in literals] == [expected, expected]
    framing = [line for line in server.wire if line.startswith("A") and "SORT" in line]
    assert all(line.count("(") == 1 for line in framing)
    assert_read_only(server.commands)


@pytest.mark.parametrize(
    "text", ["a\r\nA9 STORE 1 +FLAGS (\\Seen)", "a\nb", "a\x00b", "a\x7fb", ""]
)
def test_control_characters_and_empty_text_are_refused_before_any_command(
    server: FakeImapServer, opener: Opener, text: str
) -> None:
    box = FakeMailbox({1: Msg(1)})
    box.install(server)
    session = opener(server)
    before = len(server.commands)
    with pytest.raises(QueryError) as err:
        search(session, "work", SearchRequest("INBOX", SearchFilters(subject=text)), RULES)
    assert err.value.code == "invalid_input"
    assert len(server.commands) == before


def test_non_ascii_text_asks_for_utf8_and_ascii_does_not() -> None:
    assert build_criteria(SearchFilters(subject="café"), RULES).charset == "UTF-8"
    assert build_criteria(SearchFilters(subject="cafe"), RULES).charset is None


def test_text_over_l23_and_criteria_over_l24_are_refused() -> None:
    limits = Limits()
    with pytest.raises(QueryError) as err:
        build_criteria(SearchFilters(subject="x" * (limits.max_query_chars + 1)), RULES, limits)
    assert (err.value.code, err.value.limit) == ("limit_exceeded", "L-23")
    build_criteria(SearchFilters(subject="x" * limits.max_query_chars), RULES, limits)
    many = SearchFilters(
        sender="a",
        to="a",
        cc="a",
        subject="a",
        body="a",
        since=date(2024, 1, 1),
        before=date(2024, 2, 1),
        unseen=True,
        flagged=True,
        has_attachment=True,
        alias="a@alias.test",
    )
    assert many.count() == 11
    lowered = Limits(max_criteria=10)
    with pytest.raises(QueryError) as err:
        build_criteria(many, RULES, lowered)
    assert (err.value.code, err.value.limit) == ("limit_exceeded", "L-24")
    build_criteria(many, RULES, Limits(max_criteria=11))


def test_an_alias_pattern_over_l23_is_refused() -> None:
    limits = Limits()
    with pytest.raises(QueryError) as err:
        build_criteria(SearchFilters(alias="a" * (limits.max_query_chars + 1)), RULES, limits)
    assert (err.value.code, err.value.limit) == ("limit_exceeded", "L-23")
    with pytest.raises(QueryError) as err:
        build_criteria(SearchFilters(alias="İ" * limits.max_query_chars), RULES, limits)
    assert err.value.limit == "L-23"


def test_an_alias_filter_needs_alias_rules() -> None:
    with pytest.raises(QueryError) as err:
        build_criteria(SearchFilters(alias="a@b.test"), AliasRules.create())
    assert err.value.code == "invalid_input"


def _literals(keys: tuple[Any, ...]) -> list[bytes]:
    return [bytes(k) for k in keys if type(k).__name__ == "literal"]


def test_the_prefilter_ors_the_priority_headers_over_the_fragment() -> None:
    built = build_criteria(SearchFilters(alias="shop-*@alias.test"), RULES)
    assert built.alias is not None
    assert _literals(built.keys) == [b"@alias.test"] * 4
    assert [k for k in built.keys if isinstance(k, str)].count("OR") == 3
    exact = build_criteria(SearchFilters(alias="shop@alias.test"), RULES)
    assert _literals(exact.keys) == [b"shop@alias.test"] * 4


@pytest.mark.parametrize("pattern", ["*über*", "*ü*", "a?"])
def test_a_fragment_that_is_non_ascii_or_too_short_is_not_prefiltered(pattern: str) -> None:
    built = build_criteria(SearchFilters(alias=pattern), RULES)
    assert built.keys == ()
    assert built.alias is not None


def test_a_non_ascii_exact_fragment_is_not_prefiltered() -> None:
    assert build_criteria(SearchFilters(alias="bü@example.com"), RULES).keys == ()


def test_an_idn_domain_prefilters_only_the_ascii_local_part() -> None:
    built = build_criteria(SearchFilters(alias="x@bücher.example"), RULES)
    assert _literals(built.keys) == [b"x@"] * 4


def test_a_control_character_fragment_is_not_prefiltered() -> None:
    pattern = Pattern("a\x01b@alias.test", False)
    fragment = prefilter_fragment(pattern)
    assert fragment is not None
    assert fragment.isascii()
    assert "\x01" in fragment
    assert _prefilter(pattern, RULES, Limits()) == []


def test_dates_are_days_and_flags_are_fixed_keywords() -> None:
    built = build_criteria(
        SearchFilters(since=datetime(2024, 3, 4, 23, 59), before=date(2024, 5, 6), unseen=True),
        RULES,
    )
    assert built.keys == ("SINCE", date(2024, 3, 4), "BEFORE", date(2024, 5, 6), "UNSEEN")
    assert built.alias is None and not built.has_attachment
