"""Cleaned characters judged against a parse of the uncleaned source (#374, T-04)."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mailferret.content import html as html_module
from mailferret.content.html import NOTE_LIMIT_DEADLINE, HtmlText, html_to_text
from mailferret.content.invisible import clean_text
from mailferret.limits import CHECK_INTERVAL
from tests.unit.content.timing import assert_scales_linearly

Z = "\u200b"
BOM = "\ufeff"
DARK = "@media (prefers-color-scheme:dark)"


def text_of(source: str) -> str:
    return html_to_text(source).text


def twin(source: str) -> str:
    """``source`` without the characters a browser does not clean."""
    return clean_text(source)[0]


HIDE = "{visibility:hidden}"
SHOW = "{visibility:visible}"

# Each hides TEXT in a browser, which main's reading of the cleaned source shows.
HIDDEN_IN_A_BROWSER = {
    "media prelude": f"<style>{DARK}{{.x{HIDE}}}@media (prefers-color-scheme:{Z}dark){{.x{SHOW}}}"
    "</style><p class=x>TEXT",
    "style media": f"<style>{DARK}{{.x{HIDE}}}</style>"
    f'<style media="(prefers-color-scheme:{Z}dark)">.x{SHOW}</style><p class=x>TEXT',
    "before at": f"<style>{DARK}{{.x{HIDE}}}{Z}{DARK}{{.x{SHOW}}}</style><p class=x>TEXT",
    "property name": f"<style>.x{HIDE}.x{{visi{Z}bility:visible}}</style><p class=x>TEXT",
    "value": f"<style>.x{HIDE}.x{{visibility:visi{Z}ble}}</style><p class=x>TEXT",
    "type selector": f"<style>p{HIDE}p{Z}{SHOW}</style><p>TEXT",
    "class selector": f"<style>.x{HIDE}.x{Z}{SHOW}</style><p class=x>TEXT",
    "class value": f"<style>p{HIDE}.y{SHOW}</style><p class=y{Z}>TEXT",
    "id value": f"<style>p{HIDE}#y{SHOW}</style><p id=y{Z}>TEXT",
    "style attribute": f'<p style="visibility:hidden;visibility:visi{Z}ble">TEXT',
    "root custom property": '<p style="--a:16px\x85+\x852px;width:calc(var(--a))">TEXT',
    "comment delimiter": f"<!-- x --{Z}> TEXT -->",
    "style tag name": f"<style>.x{HIDE}</style><style{Z}>.x{SHOW}</style{Z}><p class=x>TEXT",
    "end tag name": f"<div hidden>A</div{Z}>TEXT",
    "start tag name": '<style>span{visibility:visible}</style><div style="visibility:hidden">'
    f"<span{Z}>TEXT",
    "comment at the end": f"<div></div><!-- x --{Z}> TEXT -->",
    "math marks reach a sheet": "<p>calc(</p><style>.x{x:y&#11;visibility:hidden}</style>"
    "<p class=x>TEXT",
    "nul end tag name": "<div hidden>A</div\x00>TEXT",
}


@pytest.mark.parametrize("source", HIDDEN_IN_A_BROWSER.values(), ids=HIDDEN_IN_A_BROWSER)
def test_what_only_the_cleaned_source_shows_is_withheld(
    source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = html_to_text(source)
    assert "TEXT" not in result.text
    assert "html_parse_failed" not in result.notes
    monkeypatch.setattr(html_module, "_needs_witness", lambda written, cleaned: False)
    assert "TEXT" in text_of(source)  # only the witness withholds it


# The others write the character as a reference.
WITH_A_LITERAL = {k: v for k, v in HIDDEN_IN_A_BROWSER.items() if twin(v) != v}


@pytest.mark.parametrize("source", WITH_A_LITERAL.values(), ids=WITH_A_LITERAL)
def test_the_twin_without_the_cleaned_character_is_shown(source: str) -> None:
    assert "TEXT" in text_of(twin(source))


def test_a_withheld_element_keeps_the_rest_of_the_mail() -> None:
    source = (
        "<style>.x{display:none}</style><p>before</p>"
        f'<p style="display:none;display:blo{Z}ck">TEXT</p><p>after</p>'
    )
    assert text_of(source) == "before\n\nafter"


def test_a_withheld_selector_keeps_the_rest_of_the_mail() -> None:
    source = (
        f"<style>.x{{display:none}}.x{{dis{Z}play:block}}</style>"
        '<p>before</p><div class="x y">TEXT</div><p>after</p>'
    )
    assert text_of(source) == "before\n\nafter"


ORDINARY = {
    "preheader": '<div style="display:none">a\u200c \u200c\u00a0&zwnj;&nbsp;</div><p>TEXT',
    "bom before the doctype": BOM + "<!DOCTYPE html><html><head><style>p{color:#333}</style>"
    "</head><body><p>TEXT",
    "bom between head and body": "<html><head></head>" + BOM + '<body bgcolor="white"><p>TEXT',
    "zero width in head": "<html><head>"
    + Z
    + "<style>p{color:#333}</style></head>"
    + Z
    + "<body class=x bgcolor=white><p>TEXT",
    "zero width in font-family": f'<p style="font-family:Ar{Z}ial">TEXT',
    "zero width in a sheet font-family": f"<style>p{{font-family:Ar{Z}ial}}</style><p>TEXT",
    "zero width in href": f'<p><a href="https://example.com/{Z}a">TEXT</a>',
    "soft hyphen in a class no rule names": '<p class="a\u00adb">TEXT',
    "zero width in text": f"<p>TE{Z}XT",
    "nul in text": "<p>TE\x00XT</p><p>TEXT",
    "form feed in a value": '<p style="color:\x0c#333">TEXT',
    "form feed in a sheet": "<style>p{color:\x0c#333;\x0c}\x0c</style><p>TEXT",
    "crlf": "<style>\r\np{color:#333}\r\n</style>\r\n<p>TEXT" + Z,
    "references": "<p>&#x200b;&#8204;&zwnj;&shy&#x200bTEXT</p>",
}


@pytest.mark.parametrize("source", ORDINARY.values(), ids=ORDINARY)
def test_ordinary_mail_with_cleaned_characters_stays_visible(source: str) -> None:
    assert "TEXT" in text_of(source).replace(" ", "")


def test_preheader_padding_and_a_large_ordinary_sheet_are_not_hit_by_l105() -> None:
    rules = "".join(f".c{i}{{color:#333;margin:0;padding:0}}\n" for i in range(4000))
    source = (
        f"<style>p{{font-family:Ar{Z}ial}}\n{rules}</style>"
        f'<div style="display:none">{"&zwnj;&nbsp;" * 100}</div><p class="c1{Z}x">TEXT'
    )
    assert text_of(source).endswith("TEXT")


def test_past_l105_the_part_is_withheld() -> None:
    assert text_of(f"<style>{'a{}' * 30000}{Z}</style><p>TEXT") == ""


def test_a_witness_that_cannot_be_parsed_withholds_the_part(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parse = html_module._parse
    failed: list[str] = []

    def stub(source: str) -> tuple[Any, bool]:
        if Z in source:
            failed.append(source)
            return None, False
        return parse(source)

    monkeypatch.setattr(html_module, "_parse", stub)
    assert text_of(f"<p>TE{Z}XT") == ""
    assert failed


# A browser reopens the ``<b>`` in the next block, and keeps a hoisted one open around it.
REOPENED = {
    "reopened": "<p><TAG ATTR>a</p><p>TEXT</p>",
    "hoisted": "<div><TAG ATTR><p>TEXT</p></TAG></div>",
}
# The second is inert to main: nothing styles it.
FORMATTING_WITHHELD = {
    "styled": ("<style>b{visibility:hidden}</style>", "b", f'style="visibility:visi{Z}ble"'),
    "inert": ("", "font", f'size="3{Z}"'),
}


@pytest.mark.parametrize("markup", REOPENED.values(), ids=REOPENED)
@pytest.mark.parametrize(
    ("sheet", "tag", "attribute"), FORMATTING_WITHHELD.values(), ids=FORMATTING_WITHHELD
)
def test_a_withheld_formatting_element_withholds_where_a_browser_keeps_it_open(
    sheet: str, tag: str, attribute: str, markup: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = sheet + markup.replace("TAG", tag).replace("ATTR", attribute)
    assert "TEXT" not in text_of(source)
    monkeypatch.setattr(html_module, "_needs_witness", lambda written, cleaned: False)
    assert "TEXT" in text_of(source)


def test_a_differing_element_is_not_taken_for_its_equal_twin_when_reopened() -> None:
    source = (
        '<p><b style="x:y;color:#000">a</p><p>b</p></div>'
        f'<div><p><b style="x:y;color:#0{Z}00">c</p><p>TEXT</p></div>'
    )
    assert "TEXT" not in text_of(source)


def test_a_custom_property_read_by_a_sheet_withholds_the_part() -> None:
    source = f"<style>p{{width:var(--a)}}</style><div style='--a:1{Z}px'><p>TEXT"
    assert text_of(source) == ""


def test_a_deadline_while_pairing_returns_nothing() -> None:
    source = f"<p>{Z}</p>" + "<br>" * (CHECK_INTERVAL * 4)
    calls = itertools.count()
    assert not html_to_text(source, expired=lambda: next(calls) < 0).truncated
    total = next(calls)
    reached: list[HtmlText] = []
    for limit in range(total):
        count = itertools.count()

        def expired(limit: int = limit, count: Any = count) -> bool:
            return next(count) >= limit

        result = html_to_text(source, expired=expired)
        assert result.truncated and NOTE_LIMIT_DEADLINE in result.notes
        reached.append(result)
    assert reached


def test_pairing_and_judging_scale_linearly() -> None:
    def work(count: int) -> Callable[[], object]:
        source = "<style>.a{color:#333}</style>" + f'<p class="a{Z}" title="t">x{Z}</p>' * count
        return lambda: html_to_text(source)

    assert_scales_linearly(lambda count: work(count)(), 500, 4000)


_PIECES = st.sampled_from(
    [
        "<p>",
        "</p>",
        "<div style='",
        "'>",
        "display:none;",
        "calc(",
        ")",
        "<style>",
        "</style>",
        ".x{color:",
        "}",
        "TEXT ",
        " class=x ",
        "<!--",
        "-->",
        "&#11;",
        "&#x0b;",
        "&#11",
        "&#x200b;",
        "&#8203",
        "&#x85;",
        "&#0;",
        "&zwnj;",
        "&shy",
        "&NoBreak;",
        Z,
        BOM,
        "\x0b",
        "\x85",
        "\x0c",
        "\x00",
    ]
)


@settings(max_examples=300)
@given(st.lists(_PIECES, max_size=14).map("".join))
def test_the_gated_witness_gives_what_an_ungated_one_does(source: str) -> None:
    gated = html_to_text(source)
    original = html_module._needs_witness
    html_module._needs_witness = lambda written, cleaned: True
    try:
        assert html_to_text(source) == gated
    finally:
        html_module._needs_witness = original
