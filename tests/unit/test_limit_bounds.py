"""For the L-nn bounds tested here, the answer at the bound differs from the one past it."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mailferret.aliases.match import Pattern, prefilter_fragment
from mailferret.auth import AuthMarkers, LoginPaused, attempt_path
from mailferret.cli.doctor_report import resolve_links
from mailferret.content import css, headers
from mailferret.content import html as html_module
from mailferret.content.html import html_to_text
from mailferret.content.mime import _TOKEN, _TYPE
from mailferret.content.pdf_worker import parse_arguments
from mailferret.imap.errors import ReadOnlyViolation
from mailferret.imap.grammar import announcement
from mailferret.limits import (
    CLAIM_ROUNDS,
    COLOUR_TEXT_CHARS,
    HTML_ALT_CHARS,
    HTML_URL_CHARS,
    MAX_ANNOUNCED_DIGITS,
    MAX_GENERATION,
    MAX_LINK_HOPS,
    MAX_MATH_DEPTH,
    MAX_REOPEN_RUN,
    MAX_REOPENED,
    MAX_STAMP,
    MIME_TOKEN_CHARS,
    MIN_PREFILTER_CHARS,
    PARAM_INDEX_DIGITS,
    PDF_ARG_DIGITS,
    REOPEN_BASE,
    REOPEN_WORK,
)
from tests.unit.auth.conftest import key_for


def test_l62_a_math_expression_nested_past_the_bound_fails_closed() -> None:
    def nested(depth: int) -> float | None:
        return css._math_value("calc(" + "(" * depth + "1px" + ")" * depth + ")")

    assert nested(MAX_MATH_DEPTH - 1) == 1.0
    assert nested(MAX_MATH_DEPTH) == float("-inf")


def test_l63_a_legacy_colour_ignores_what_follows_its_bound() -> None:
    head = "#" + "0" * (COLOUR_TEXT_CHARS - 1)
    assert css.legacy_color(head + "f" * 200) == css.legacy_color(head + "0" * 200)
    assert css.legacy_color("#" + "f" * 40) != css.legacy_color("#" + "0" * 40)


def test_l64_a_link_url_over_the_bound_is_dropped() -> None:
    prefix = "http://example.com/"
    assert html_module._safe_url(prefix + "a" * (HTML_URL_CHARS - len(prefix))) is not None
    assert html_module._safe_url(prefix + "a" * (HTML_URL_CHARS - len(prefix) + 1)) is None


def test_l65_alt_text_is_cut_at_the_bound() -> None:
    text = html_to_text(f'<p><img alt="{"x" * (HTML_ALT_CHARS + 50)}"></p>').text
    assert "x" * HTML_ALT_CHARS in text and "x" * (HTML_ALT_CHARS + 1) not in text


def test_l69_a_continuation_index_over_the_bound_is_not_an_index() -> None:
    assert headers._PARAM_NAME.fullmatch("a*" + "1" * PARAM_INDEX_DIGITS) is not None
    assert headers._PARAM_NAME.fullmatch("a*" + "1" * (PARAM_INDEX_DIGITS + 1)) is None


def test_l73_claim_rounds_lost_to_other_claimants_pause_the_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    markers = AuthMarkers(tmp_path / "data")
    calls: list[int] = []

    def lost(key: object, generation: int, nonce: str, *, ended: bool = False) -> str:
        calls.append(generation)
        return "exists"

    monkeypatch.setattr(markers, "_claim", lost)
    with pytest.raises(LoginPaused):
        markers.begin_attempt(key_for())
    assert len(calls) == CLAIM_ROUNDS


def test_l74_a_generation_at_the_bound_is_untrusted_and_one_below_is_not(tmp_path: Path) -> None:
    data = tmp_path / "data"
    markers = AuthMarkers(data)
    markers.begin_attempt(key_for())
    first = attempt_path(data, key_for(), 1)
    below = first.with_name(first.name.replace(".1.", f".{MAX_GENERATION - 1}."))
    at = first.with_name(first.name.replace(".1.", f".{MAX_GENERATION}."))
    below.write_bytes(first.read_bytes())
    assert markers._generations(key_for()) == ([1, MAX_GENERATION - 1], True)
    at.write_bytes(first.read_bytes())
    assert markers._generations(key_for())[1] is False


def test_l75_more_symlink_hops_than_the_bound_are_reported_incomplete(tmp_path: Path) -> None:
    def chain(count: int) -> Path:
        target = tmp_path / f"end{count}"
        target.mkdir()
        previous = target
        for index in range(count):
            link = tmp_path / f"link{count}_{index}"
            os.symlink(previous, link)
            previous = link
        return previous

    assert resolve_links(chain(MAX_LINK_HOPS)).complete
    assert not resolve_links(chain(MAX_LINK_HOPS + 1)).complete


@pytest.mark.parametrize(
    ("pattern", "fragment"),
    [
        ("a" * MIN_PREFILTER_CHARS + "*", "a" * MIN_PREFILTER_CHARS),
        ("a" * (MIN_PREFILTER_CHARS - 1) + "*", None),
    ],
)
def test_l80_a_wildcard_literal_run_under_the_bound_is_no_prefilter(
    pattern: str, fragment: str | None
) -> None:
    assert prefilter_fragment(Pattern(pattern, True)) == fragment
    assert prefilter_fragment(Pattern("ab", False)) == "ab"


def test_l81_a_mime_token_over_the_bound_does_not_match() -> None:
    assert _TOKEN.fullmatch("a" * MIME_TOKEN_CHARS)
    assert not _TOKEN.fullmatch("a" * (MIME_TOKEN_CHARS + 1))
    assert _TYPE.fullmatch("a" * MIME_TOKEN_CHARS + "/b")
    assert not _TYPE.fullmatch("a/" + "b" * (MIME_TOKEN_CHARS + 1))


def test_l82_an_announced_length_over_the_bound_is_refused() -> None:
    assert announcement(b"A1 FETCH {" + b"1" * MAX_ANNOUNCED_DIGITS + b"}") == int(
        "1" * MAX_ANNOUNCED_DIGITS
    )
    with pytest.raises(ReadOnlyViolation):
        announcement(b"A1 FETCH {" + b"1" * (MAX_ANNOUNCED_DIGITS + 1) + b"}")


def test_l83_a_stamp_past_the_bound_is_untrusted_and_the_bound_is_held(tmp_path: Path) -> None:
    data = tmp_path / "data"
    markers = AuthMarkers(data)
    path = attempt_path(data, key_for(), 1)
    data.mkdir()
    for at, state in ((MAX_STAMP, "held"), (MAX_STAMP + 1, "untrusted")):
        path.write_text(f'{{"username": "{key_for().username}", "nonce": "n", "at": {at}}}')
        assert markers._top(key_for())[1] == state


def test_l84_a_worker_argument_over_the_bound_is_refused() -> None:
    def argv(width: int) -> list[str]:
        names = ("pages", "chars", "stream-bytes", "memory", "input-bytes")
        return [part for name in names for part in (f"--{name}", "1" * width)]

    assert parse_arguments(argv(PDF_ARG_DIGITS)) is not None
    assert parse_arguments(argv(PDF_ARG_DIGITS + 1)) is None


def _hides_what_follows(html: str) -> bool:
    return "CANARY" not in html_to_text(html.replace("{c}", "CANARY")).text


def test_l85_one_run_past_the_followed_reopened_runs_hides_what_follows() -> None:
    def page(runs: int) -> str:
        paragraphs = "".join(f'<p><b style="color:#00000{i}">x</p>' for i in range(runs))
        return paragraphs + "<p>{c}</p>"

    assert not _hides_what_follows(page(MAX_REOPENED))
    assert _hides_what_follows(page(MAX_REOPENED + 1))


def test_l86_a_run_of_reopened_elements_past_the_bound_hides_what_follows() -> None:
    def page(length: int) -> str:
        return "<p>" + "<b>" * (length - 1) + '<b style="color:#333">x</p><p>{c}</p>'

    assert not _hides_what_follows(page(MAX_REOPEN_RUN))
    assert _hides_what_follows(page(MAX_REOPEN_RUN + 1))


def test_l87_and_l88_work_for_reopened_elements_is_allowed_up_to_the_bound() -> None:
    walk = html_module._Walk(None, None, None, ())  # type: ignore[arg-type]
    walk.entered = 10
    walk.reopen_work = REOPEN_WORK * 10 + REOPEN_BASE
    assert not html_module._over_budget(walk)
    walk.reopen_work += 1
    assert html_module._over_budget(walk)
