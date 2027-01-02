"""Cleaned characters judged against a parse of the uncleaned source (#374, T-04)."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any, NoReturn

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mailferret.content import hoisting
from mailferret.content import html as html_module
from mailferret.content.css import Expired
from mailferret.content.html import NOTE_HIDDEN, NOTE_LIMIT_DEADLINE, HtmlText, html_to_text
from mailferret.content.invisible import clean_text
from mailferret.limits import CHECK_INTERVAL
from tests.unit.content.timing import assert_costs_at_most, assert_scales_linearly

Z = "\u200b"
BOM = "\ufeff"
DARK = "@media (prefers-color-scheme:dark)"


def text_of(source: str) -> str:
    return html_to_text(source).text


def twin(source: str) -> str:
    """``source`` without the characters a browser does not clean."""
    return clean_text(source)[0]


def main_reading(source: str) -> str:
    """Without a witness."""
    original = html_module._needs_witness
    html_module._needs_witness = lambda written, cleaned: False
    try:
        return text_of(source)
    finally:
        html_module._needs_witness = original


# The build of the running libxml2, whatever a test patches ``LIBXML2_MODELLED`` to.
MODELLED = hoisting.etree.LIBXML_VERSION[:2] == hoisting.LIBXML2_MODELLED


def only_modelled(reason: str) -> pytest.MarkDecorator:
    return pytest.mark.skipif(not MODELLED, reason=f"{reason} (#374)")


CUTS_TAG_NAMES = only_modelled(
    "an older libxml2 cuts a tag name at the character, so the witness reads it as main does, "
    "which shows the text"
)
GLUED_NAME = only_modelled("an older libxml2 cannot keep a glued name, so the part is hidden")

HIDE = "{visibility:hidden}"
SHOW = "{visibility:visible}"


# Each hides TEXT in a browser, which main's reading of the cleaned source shows.
def _five(tag: str, attributes: Callable[[int], str]) -> str:
    """Formatting elements, each as faint as half, unclosed: a browser opens again all it tells
    apart."""
    tags = (f"<p><{tag} {attributes(i)}>a</p>" for i in range(1, 6))
    return "<!DOCTYPE html>" + "".join(tags) + "<p>TEXT"


# What tells one of five formatting elements from the next is only what is cleaned.
TOLD_APART = {
    "dropped declaration": _five("b", lambda i: f'style="opacity:.5;color:#000{Z * i}"'),
    "dropped property": _five("b", lambda i: f'style="opacity:.5;x{Z * i}:y"'),
    "lone attribute": _five("b", lambda i: f'style="opacity:.5" {Z * i}'),
    "attribute name": _five("b", lambda i: f'style="opacity:.5" d{Z * i}=y'),
    "class": _five("b", lambda i: f'style="opacity:.5" class="c{Z * i}"'),
    "id": _five("i", lambda i: f'style="opacity:.5" id="c{Z * i}"'),
    "title": _five("font", lambda i: f'style="opacity:.5" title="c{Z * i}"'),
    "font family": _five("b", lambda i: f'style="opacity:.5;font-family:a{Z * i}"'),
}


def _repeated(attributes: Callable[[str], str]) -> str:
    """As ``_five``, three of them written alike."""
    tags = (f"<p><b {attributes(Z * i)}>a</p>" for i in (1, 1, 1, 2, 3))
    return "<!DOCTYPE html>" + "".join(tags) + "<p>TEXT"


WRITTEN_ALIKE = {
    "repeated declaration": _repeated(lambda z: f'style="opacity:.5;color:#000{z}"'),
    "repeated title": _repeated(lambda z: f'style="opacity:.5" title="c{z}"'),
    "repeated font family": _repeated(lambda z: f'style="opacity:.5;font-family:a{z}"'),
    "repeated class": _repeated(lambda z: f'style="opacity:.5" class="c{z}"'),
    "repeated id": _repeated(lambda z: f'style="opacity:.5" id="c{z}"'),
}


HIDDEN_IN_A_BROWSER = {
    **TOLD_APART,
    **WRITTEN_ALIKE,
    "end tag of an unknown name": f"<style>p{{x:y;visibility:hidden}}</style><p>A</p{Z}>TEXT",
    "a later body tag's style": f"<style>p{{visibility:inherit}}body{HIDE}</style><p>x</p>"
    f'<body {Z}style="visibility:visible"><p>TEXT',
    "a universal selector after the mark": f"<style>p{HIDE}{BOM}*,p{SHOW}</style><p>TEXT",
    "a list with an unknown selector": f"<style>p{HIDE}{BOM}a:link,x:y,p{SHOW}</style><p>TEXT",
    "selected data attribute": f'<style>p:not([data-x="a"]){{display:none}}</style>'
    f'<p data-x="a{Z}">TEXT',
    "selected language": f'<style>p:not(:lang(en)){{display:none}}</style><p lang="en{Z}">TEXT',
    "selected width": '<style>td:not([width="6"]){display:none}</style><table><tr>'
    f'<td width="6{Z}">TEXT',
    "dropped colour": f'<div style="color:#fff"><p style="color:#000{Z}">TEXT',
    "dropped colour of a rule": f'<style>.x{{color:#000{Z}}}</style><div style="color:#fff">'
    "<p class=x>TEXT",
    "name in a function": f'<p style="--v:visible;visibility:var(--v{Z},hidden)">TEXT',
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


IN_A_TAG_NAME = {
    "style tag name",
    "end tag name",
    "start tag name",
    "end tag of an unknown name",
}
LOSES_NAMES = only_modelled(
    "an older libxml2 loses a lone attribute named by cleaned characters, so the elements parse "
    "as written alike"
)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(
            v,
            id=k,
            marks=[CUTS_TAG_NAMES]
            if k in IN_A_TAG_NAME
            else [LOSES_NAMES]
            if k == "lone attribute"
            else [],
        )
        for k, v in HIDDEN_IN_A_BROWSER.items()
    ],
)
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
    "zero width in values": "<table width=600><tr><td "
    f'style="color:#333{Z};font-size:14px{Z};{Z}line-height:1.5">TEXT',
    "zero width in values of rules": f"<style>p{{color:#333{Z};margin:0{Z}!important}}"
    f"@media screen{{td{{width:100%{Z}}}}}</style><p>TEXT",
    "a value of a formatting tag": f'<div><b style="color:#fff" dir="l{Z}"></b></div>TEXT'
    f'<i style="color:#333{Z}">',
    "values of attributes only selectors read": f'<html lang="en{Z}"><body data-x="{Z}" '
    f'aria-label="a{Z}"><table role="presentation{Z}" align="center{Z}"><tr><td>TEXT',
    "numbers with a character after them": f'<table width="600{Z}" cellpadding="0{Z}">'
    f'<tr><td height="50%{BOM}">TEXT',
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
    "zero width before a leading style": Z + "<style>p{color:#333}</style><p>TEXT",
    "bom between html and head": "<html>" + BOM + "<head></head><body><p>TEXT",
    "bom before an html tag with attributes": "<!DOCTYPE html>"
    + BOM
    + "<html lang=en xmlns=urn:x><head></head><body lang=en><p>TEXT",
}


DROPS_CONTROLS = only_modelled(
    "an older libxml2 drops a form feed from a sheet as it does any control, so the parsed text "
    "cannot tell them apart and the sheet is judged as different"
)


WRAPS_THE_SHEET = only_modelled(
    "an older libxml2 puts a p of its own round the character and the sheet, which is not left "
    "out, so the part is hidden"
)
_ON_MODELLED_ONLY = {
    "form feed in a sheet": [DROPS_CONTROLS],
    "zero width in head": [WRAPS_THE_SHEET],
    "zero width before a leading style": [WRAPS_THE_SHEET],
}


@pytest.mark.parametrize(
    "source",
    [pytest.param(v, id=k, marks=_ON_MODELLED_ONLY.get(k, [])) for k, v in ORDINARY.items()],
)
def test_ordinary_mail_with_cleaned_characters_stays_visible(source: str) -> None:
    assert "TEXT" in text_of(source).replace(" ", "")


@pytest.mark.parametrize("tag", ["b", "font"])
def test_an_attribute_of_a_formatting_element_still_withholds_it(tag: str) -> None:
    assert text_of(f'<{tag} data-x="a{Z}">TEXT') == ""


def test_a_head_whose_attributes_the_witness_lost_stays_hidden() -> None:
    assert text_of(f"{Z}<head class=x><p>TEXT") == ""


def _with_a_paragraph(
    parse: Callable[[str], tuple[Any, bool]], added: list[str]
) -> Callable[[str], tuple[Any, bool]]:
    """As an older libxml2 does: a ``p`` of its own for a character outside one."""

    def stub(source: str) -> tuple[Any, bool]:
        root, limited = parse(source)
        if Z in source:
            added.append("p")
            root.find("body").insert(0, root.makeelement("p"))
        return root, limited

    return stub


def test_the_paragraph_an_older_libxml2_adds_hides_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    added: list[str] = []
    monkeypatch.setattr(html_module, "LIBXML2_MODELLED", (99, 0))
    monkeypatch.setattr(html_module, "_parse", _with_a_paragraph(html_module._parse, added))
    assert "TEXT" in text_of(f"<body>{Z}<div>TEXT")
    assert added == ["p"]  # in the witness's parse alone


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
        f'<div><p><b style="x:y;color:rgb(0,0,{Z}0)">c</p><p>TEXT</p></div>'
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


# --- what a browser ignores -------------------------------------------------------------------

MAIL = (
    '<body><h1>Hi</h1><p>Dear reader, <a href="https://example.com/a">link</a></p>'
    "<table width=600><tr><td>TEXT<td>two</table>"
)
IGNORED_BY_A_BROWSER = {
    "mark before link styles": f"<style>{BOM}a:link, a:visited{{color:#00c}}"
    f"body{{color:#333}}</style>{MAIL}",
    "mark before a universal list": f"<style>{BOM}*, body{{margin:0}}body{{color:#333}}</style>"
    f"{MAIL}",
    "a sheet of a charset alone": f'<style>{BOM}@charset "utf-8";</style>{MAIL}',
    "mark before body": f"<style>{BOM}body{{color:#333}}</style>{MAIL}",
    "mark before a list": f"<style>{BOM}body,td{{color:#333;font-size:14px}}</style>{MAIL}",
    "mark, comment, newline": f"<style>{BOM}/* x */\nbody, td{{color:#333}}</style>{MAIL}",
    "mark before charset": f'<style>{BOM}@charset "UTF-8";\r\nbody{{color:#333}}</style>{MAIL}',
    "mark before import": f"<style>{BOM}@import url('https://example.com/css?a=A+B:4,7');"
    f"body{{color:#333}}</style>{MAIL}",
    "mark before media": f"<style>{BOM}@media screen{{td{{width:100%!important}}}}"
    f"body{{color:#333}}</style>{MAIL}",
    "mark mid-sheet": f"<style>h1{{color:#222}}{BOM}body{{color:#333}}</style>{MAIL}",
    "mark and a dark block": f"<style>{BOM}body{{color:#333;background:#fff}}"
    f"{DARK}{{body{{background:#111;color:#eee}}}}</style>{MAIL}",
    "mark before a root scheme": f"<style>{BOM}:root{{color-scheme:light dark}}"
    f"body{{color:#333;background:#fff}}</style>{MAIL}",
    "lone character in a tag": MAIL.replace("<table", f"<table {Z}"),
    "glued attribute": MAIL.replace("width", f"{Z}width"),
    "glued style": MAIL.replace("<h1", f'<h1 {Z}style="color:#333"'),
    "character after a value": MAIL.replace('/a"', f'/a"{Z}'),
    "end tag": MAIL.replace("</h1", f"</h1 {Z}"),
    "control between attributes": MAIL.replace("<table", "<table \x0b"),
    "brace names": MAIL.replace("<table", "<table {{x}}=1 {a}b=2 } {").replace("Hi", f"H{Z}i"),
    "brace names, glued attribute": MAIL.replace("<table", f"<table {{{{x}}}}=1 {Z}{{y}}"),
}


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(v, id=k, marks=[GLUED_NAME] if k.startswith("glued ") else [])
        for k, v in IGNORED_BY_A_BROWSER.items()
    ],
)
def test_ordinary_mail_with_what_a_browser_ignores_stays_visible(source: str) -> None:
    result = html_to_text(source)
    assert "html_parse_failed" not in result.notes
    assert "Dear reader" in result.text and "TEXT" in result.text and "two" in result.text


def test_a_list_keeps_its_other_selectors() -> None:
    source = f"<style>td{HIDE}{BOM}i,td{SHOW}</style><table><tr><td>TEXT</table>"
    assert text_of(source) == "TEXT"


@GLUED_NAME
def test_a_glued_address_is_left_out() -> None:
    source = f'<p><a {Z}href="https://example.com/a">TEXT</a>'
    assert main_reading(source) == "TEXT (https://example.com/a)"
    assert text_of(source) == "TEXT"


# Main's reading of the cleaned source shows TEXT in each. A browser hides it in all but the
# "a formatting element's" entries, an accepted over-hiding.
SHOWN_BY_MAIN_ONLY = {
    "a formatting element's title": f'<p><b title="a{Z}">x</p><p>TEXT',
    "a formatting element's face": f'<font face="Arial{Z}">TEXT',
    "background of a dropped rule": f"<style>{BOM}p{{background:#000}}</style>"
    '<p style="color:#fff">TEXT',
    "rule after a charset": f'<style>{BOM}@charset "u";p{{background:#000}}</style>'
    '<p style="color:#fff">TEXT',
    "important in a dropped rule": f"<style>p{HIDE}{BOM}p{{visibility:visible!important}}</style>"
    "<p>TEXT",
    "dropped dark block": f"<style>{DARK}{{.x{HIDE}}}{BOM}{DARK}{{.x{SHOW}}}</style>"
    "<p class=x>TEXT",
    "dropped root scheme": f"<meta name=color-scheme content=dark><style>{BOM}:root"
    '{color-scheme:light}</style><p style="color:#000">TEXT',
    "visibility undone": f"<style>.x{HIDE}{BOM}.x{SHOW}</style><p class=x>TEXT",
    "font size undone": f"<style>.x{{font-size:0}}{BOM}.x{{font-size:16px}}</style><p class=x>TEXT",
    "glued style": f'<div style="visibility:hidden"><span {Z}style="visibility:visible">TEXT',
    "glued open": f"<details {Z}open><summary>s</summary>TEXT</details>",
    "duplicate style": f'<p {Z}style="visibility:visible" style="visibility:hidden">TEXT',
    "glued bgcolor": f'<table {Z}bgcolor="#000000"><tr><td style="color:#fff">TEXT',
    "glued label": f'<select><option {Z}label="TEXT">other</option></select>',
    "glued alt": f'<img src=x {Z}alt="TEXT">',
    "self-closing in svg": f'<svg><g style="visibility:hidden"/{Z}><text>TEXT</text></svg>',
    "reopened": f'<style>b{HIDE}</style><p><b {Z}style="visibility:visible">a</p><p>TEXT</p>',
}


@pytest.mark.parametrize("source", SHOWN_BY_MAIN_ONLY.values(), ids=SHOWN_BY_MAIN_ONLY)
def test_what_a_browser_ignores_does_not_show_what_it_hides(source: str) -> None:
    assert "TEXT" in main_reading(source)
    assert "TEXT" not in text_of(source)


# Not read by the narrowing, so the whole part stays hidden.
UNRECOGNISED = {
    "a hash before url": f"<style>p{HIDE}{BOM}i #url({{){{}}p{SHOW}</style>",
    "backslash": f"<style>.a\\{{{{}}{BOM}p{{}}</style>",
    "comment opener after the mark": f"<style>{BOM}<!-- body{{color:#333}} --></style>",
    "unclosed string": f'<style>a{{x:"}}{BOM}body{{color:#333}}</style>',
    "unclosed bracket": f"<style>{BOM}body{{x:(}}</style>",
    "unclosed comment": f"<style>{BOM}body{{color:#333}}/*</style>",
    "unknown pseudo-class first": f"<style>{BOM}a:x,a:visited{{color:#00c}}</style>",
    "attribute selector first": f"<style>{BOM}a[x],td{{color:#333}}</style>",
    "comment glued to the mark": f"<style>{BOM}/* x */body, td{{color:#333}}</style>",
    "statement without a block": f"<style>{BOM})</style>",
    "brace inside brackets": f"<style>{BOM}({{)</style>",
    "a name ending in url": f"<style>{BOM}x aurl(/*){{}}</style>",
}


@pytest.mark.parametrize("sheet", UNRECOGNISED.values(), ids=UNRECOGNISED)
def test_an_unrecognised_form_stays_hidden(sheet: str) -> None:
    assert text_of(f"{sheet}<p>TEXT") == ""


CUTS_NAMES = only_modelled(
    "an older libxml2 cuts or drops the name, so nothing is over-hidden there"
)


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(f"<td{Z}>TEXT", marks=CUTS_NAMES, id="tag name"),
        pytest.param(f"<p {Z}=x>TEXT", marks=CUTS_NAMES, id="equals after the character"),
        pytest.param("<p a\x00b>TEXT", id="nul in a name"),
    ],
)
def test_a_cleaned_character_in_a_name_that_counts_stays_hidden(source: str) -> None:
    assert text_of(source) == ""


def _cut_names(parse: Callable[[str], tuple[Any, bool]], cut: list[str]) -> Any:
    """As an older libxml2 may: a name is cut at a character it cannot hold, or lost."""

    def stub(source: str) -> tuple[Any, bool]:
        root, limited = parse(source)
        for el in root.iter():
            for name, value in el.attrib.items():
                if Z not in name:
                    continue
                cut.append(name)
                del el.attrib[name]
                if head := name.partition(Z)[0]:
                    el.set(head, value)
        return root, limited

    return stub


@pytest.mark.parametrize(
    "source",
    [IGNORED_BY_A_BROWSER["glued attribute"], SHOWN_BY_MAIN_ONLY["glued style"]],
    ids=["ordinary", "attack"],
)
def test_an_older_libxml2_hides_a_glued_name(source: str, monkeypatch: pytest.MonkeyPatch) -> None:
    cut: list[str] = []
    monkeypatch.setattr(html_module, "LIBXML2_MODELLED", (0, 0))
    monkeypatch.setattr(html_module, "_parse", _cut_names(html_module._parse, cut))
    assert text_of(source) == ""
    assert cut or not MODELLED  # an older build has cut the name already


def test_an_older_libxml2_narrows_no_name_it_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(html_module, "LIBXML2_MODELLED", (0, 0))
    assert text_of(IGNORED_BY_A_BROWSER["glued attribute"]) == ""


def test_a_deadline_in_the_first_walk_withholds_the_rest() -> None:
    source = f"<style>{BOM}i{{}}</style><p>start</p>" + "<p>TEXT</p>" * (CHECK_INTERVAL * 3)
    complete = html_to_text(source).text
    calls = itertools.count()
    html_to_text(source, expired=lambda: next(calls) < 0)
    partial: list[str] = []
    for limit in range(next(calls)):
        count = itertools.count()

        def expired(limit: int = limit, count: Any = count) -> bool:
            # true once: only one step sees it, and what follows must still be withheld
            return next(count) == limit

        result = html_to_text(source, expired=expired)
        assert complete.startswith(result.text)
        if result.text != complete:
            assert result.truncated and NOTE_LIMIT_DEADLINE in result.notes
            partial.append(result.text)
    assert any(partial)


_NARROWED = st.sampled_from(
    [
        "<style>",
        "</style>",
        BOM,
        Z,
        "p",
        "body,td",
        ".x",
        "{visibility:hidden}",
        "{visibility:visible}",
        "{color:#fff}",
        "{background:#000}",
        DARK + "{",
        "}",
        "@charset 'u';",
        "<p",
        "<div",
        "<b",
        " class=x",
        " style='visibility:visible'",
        " style='visibility:hidden'",
        " alt=a",
        " hidden",
        ">",
        "</p>",
        "<a href='https://example.com/'>",
        "<img",
        "TEXT ",
        "WORD ",
    ]
)


@settings(max_examples=300)
@given(st.lists(_NARROWED, max_size=24).map("".join))
def test_nothing_is_shown_that_the_tree_alone_does_not_show(source: str) -> None:
    # Characters, not words: withholding an element inside a word leaves a shorter one.
    alone = iter("".join(main_reading(source).split()))
    assert all(char in alone for char in "".join(text_of(source).split()))


@pytest.mark.parametrize(
    "unit",
    [f"{BOM}.a{{}}", f"{BOM}{'a' * 200}:,td{{}}", f"/**/ {BOM}", "a(){}" + BOM],
    ids=["statements", "long first selectors", "blank runs", "marks after blocks"],
)
def test_the_narrowing_scales_linearly(unit: str) -> None:
    def work(count: int) -> object:
        return html_to_text(f"<style>{unit * count}</style><p>TEXT")

    assert_scales_linearly(work, 500, 4000)


def test_a_long_name_does_not_backtrack() -> None:
    def work(count: int) -> object:
        return html_to_text(f"<style>{BOM}{'a' * count}:,td{{}}</style><p>TEXT")

    assert_scales_linearly(work, 2000, 64000)


def test_what_is_judged_is_withheld_in_the_second_walk() -> None:
    source = (
        f"<style>{BOM}i{{}}</style><p>before</p><div style='visibility:hidden'>"
        f"<span style='visibility:visible;visibility:var(--v,visi{Z}ble)'>TEXT</span></div>"
    )
    assert "TEXT" in main_reading(source)
    assert text_of(source) == "before"


def test_a_control_the_tree_library_cannot_set_withholds_the_part() -> None:
    result = html_to_text(f'<head>{BOM}</head><body style="x:y\x01">TEXT')
    assert result.text == ""
    assert "html_parse_failed" not in result.notes


@pytest.mark.parametrize("char", [Z, "\x85", "\x9f"])
def test_a_cleaned_character_in_a_value_a_math_function_reads_withholds_it(char: str) -> None:
    source = (
        f'<div style="line-height:0"><div style="--s:20p{char}x;line-height:calc(var(--s))">TEXT'
    )
    assert "TEXT" not in text_of(source)


def test_past_l105_the_keys_of_a_differing_class_withhold_the_part() -> None:
    sheet = "a{}" * 30000 + f"p{HIDE}.y{SHOW}"
    assert text_of(f'<style>{sheet}</style><p class="y{Z}">TEXT') == ""


def test_a_browser_reading_cut_at_the_budget_marks_the_result_truncated() -> None:
    source = f"<style>{BOM}i{{display:none}}</style><i>{'word ' * 200_000}</i><p>TEXT"
    result = html_to_text(source)
    assert result.truncated
    assert "limit_exceeded:L-03" in result.notes


def _tree(source: str) -> Any:
    root, _ = html_module._parse(source)
    return root


PAIRED: list[Callable[[], object]] = [
    lambda: html_module._outline(_tree("<p>x"), lambda: True),
    lambda: html_module._Judged(keys={("t", "p")}).reached(_tree("<p>x"), lambda: True),
    lambda: html_module._judge([(_tree("<p>x"), _tree("<p>x"))], False, lambda: True),
]


@pytest.mark.parametrize("step", PAIRED, ids=["outline", "reached", "judge"])
def test_each_step_over_the_elements_asks_for_the_deadline(step: Callable[[], object]) -> None:
    with pytest.raises(Expired):
        step()


def _not_reached(*args: object, **kwargs: object) -> NoReturn:
    raise AssertionError("past the deadline")


def test_the_deadline_is_asked_after_the_witness_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree("<p>x")
    monkeypatch.setattr(html_module, "_adopt_attributes", _not_reached)
    with pytest.raises(Expired):
        html_module._read_witness(root, "<p>x", lambda: True)


def test_the_deadline_is_asked_before_the_browser_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree("<p>x")
    monkeypatch.setattr(html_module, "_parse", _not_reached)
    with pytest.raises(Expired):
        html_module._browser_tree(root, "<p>x", html_module._Judged(), lambda: True, None)


def test_the_browser_tree_asks_for_the_deadline_while_it_changes() -> None:
    root = _tree('<p a="1">x')
    judged = html_module._Judged(changes=[(next(root.iter("p")), {}, None)])
    asked = iter([False, True])
    with pytest.raises(Expired):
        html_module._browser_tree(root, '<p a="1">x', judged, lambda: next(asked), None)


def test_attributes_are_those_lxml_has() -> None:
    source = '<p {b}c=1 {}=2 a{=3 xml:lang=4 xmlns:o=5 o:p=6 \u00fc=7 &#x200b;=8 q="a&amp;b" r>'
    el = next(_tree(source).iter("p"))
    assert list(html_module._read_attributes(el).items()) == el.attrib.items()


def test_many_attributes_are_read_in_one_pass() -> None:
    el = next(_tree(f"<p {' '.join(f'a{i}=v' for i in range(20_000))}>").iter("p"))
    assert_costs_at_most(lambda: html_module._read_attributes(el), lambda: el.keys(), 20)


# The sheet and the elements grow together: it is read once, not for each of them.
def test_the_styles_are_read_once_however_many_attributes_differ() -> None:
    assert_scales_linearly(
        lambda n: html_to_text(
            f"<style>x{{y:{'a' * 200 * n}}}</style>" + f'<p data-x="{Z}">x</p>' * n
        ),
        500,
        4_000,
    )


def test_the_judge_asks_for_the_deadline_between_attributes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(html_module, "judge_element", _not_reached)
    source = f'<p a="{Z}" b="{Z}">x'
    asked = iter([False, True])
    trees = (_tree(clean_text(source)[0]), _tree(source))
    pairs = [(next(trees[0].iter("p")), next(trees[1].iter("p")))]
    with pytest.raises(Expired):
        html_module._judge(pairs, False, lambda: next(asked))


@CUTS_NAMES
def test_many_cleaned_attribute_names_are_read_in_linear_time() -> None:
    def work(n: int) -> None:
        written = {f"a{i}{Z}": "" for i in range(n)}
        attrs = {f"a{i}": "" for i in range(n)}
        assert html_module._browsers_attributes(attrs, written) == ({}, {})

    assert_scales_linearly(work, 4_000, 64_000)


OLDER, NEWER = (99, 0), (0, 0)  # modelled versions that make the running libxml2 one or the other


def _paired(tree: str, witness: str) -> bool:
    return html_module._pair(_tree(tree), _tree(witness), None) is not None


@pytest.mark.parametrize(("modelled", "paired"), [(OLDER, True), (NEWER, False)])
def test_only_an_older_libxml2_has_a_blank_paragraph_left_out(
    modelled: tuple[int, int], paired: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(html_module, "LIBXML2_MODELLED", modelled)
    assert _paired("<div>y</div>", "<p>\u200b</p><div>y</div>") is paired


@pytest.mark.parametrize(
    ("tree", "witness"),
    [
        ("<p>A</p>TEXT", "<p>ATEXT"),
        ("<p></p><div>y</div>", "<div>y</div>"),
        ("<body>TEXT<div>y</div>", "<body><p>TEXT</p><div>y</div>"),
        ("<body><b>x</b><div>y</div>", "<body><p><b>x</b></p><div>y</div>"),
    ],
    ids=["text pairs elsewhere", "one the tree alone has", "holds text", "holds an element"],
)
def test_no_other_paragraph_is_left_out(
    tree: str, witness: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(html_module, "LIBXML2_MODELLED", OLDER)
    assert not _paired(tree, witness)


def _rewriting(
    parse: Callable[[str], tuple[Any, bool]], old: str, new: str, seen: list[str]
) -> Callable[[str], tuple[Any, bool]]:
    """A parser that reads ``old`` as ``new``."""

    def stub(source: str) -> tuple[Any, bool]:
        if old in source:
            seen.append(source)
        return parse(source.replace(old, new))

    return stub


# An older libxml2 drops a form feed from a sheet, which joins what it parts.
@pytest.mark.parametrize(
    "sheet",
    [
        f"p{HIDE}{BOM}p{SHOW}p{{visibility:visi\x0cble}}",
        f"div\x0cp{HIDE}{BOM}p{{visibility:visible!important}}",
    ],
    ids=["value", "selector"],
)
def test_a_sheet_a_control_was_dropped_from_is_not_narrowed(
    sheet: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = f"<style>{sheet}</style><div><p>TEXT"
    seen: list[str] = []
    monkeypatch.setattr(html_module, "LIBXML2_MODELLED", OLDER)
    monkeypatch.setattr(html_module, "_parse", _rewriting(html_module._parse, "\x0c", "", seen))
    assert "TEXT" in main_reading(source)
    assert "TEXT" not in text_of(source)
    assert seen


# An older libxml2 cuts a name at the character, so the witness cannot tell it was there.
@pytest.mark.parametrize(
    "sheet", ["", f"<style>p{{x:y}}{BOM}p{{visibility:visible}}</style>"], ids=["bare", "narrowed"]
)
def test_a_witness_that_cuts_a_name_shows_nothing_main_hides(
    sheet: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = f'{sheet}<div style="display:none">SECRET</div{Z}>TEXT'
    seen: list[str] = []
    monkeypatch.setattr(html_module, "LIBXML2_MODELLED", OLDER)
    monkeypatch.setattr(
        html_module, "_parse", _rewriting(html_module._parse, f"div{Z}", "div", seen)
    )
    result = text_of(source)
    assert "SECRET" not in result
    assert result in main_reading(source)
    assert seen


@pytest.mark.parametrize(
    "style",
    [
        "<style>[dat\\61-x]{x:y}</style>",
        "<style>p:not(:la\\6e g(en)){x:y}</style>",
        "<style>p:not(:/**/lang(en)){x:y}</style>",
        "<style>p{x:y} /* [</style>",
        "<style>[a\\]|data-x]{x:y}</style>",
        "<style>p{width:attr(data-x)}</style>",
        "<style>p{--w:attr(data-x)}</style>",
        '<p style="width:attr(data-x)">a</p>',
        '<p style="--w:attr(data-x)">a</p>',
        f'<p sty{Z}le="x:[">a</p>',
        "<body></body><style>[data-y]{x:y}</style>",
    ],
)
def test_a_part_that_may_read_attributes_withholds_them(style: str) -> None:
    source = f'{style}<p data-x="v{Z}">TEXT'
    assert "TEXT" not in text_of(source)
    assert "TEXT" in text_of(twin(source))


def test_a_part_that_reads_attributes_withholds_a_number_too() -> None:
    source = f'<style>[lang]{{x:y}}</style><table><tr><td width="600{Z}">TEXT'
    assert "TEXT" not in text_of(source)
    assert "TEXT" in text_of(twin(source))


ADDRESS = "https://a.example.com/"


@CUTS_NAMES
@pytest.mark.parametrize(
    "source",
    [
        f'<a href{Z}="{ADDRESS}" href="https://b.example.com/">{ADDRESS}</a>',
        f'<a href{Z}="{ADDRESS}">{ADDRESS}</a>',
    ],
    ids=["a browser has another", "a browser has none"],
)
def test_a_label_that_reads_as_an_address_a_browser_does_not_use_is_noted(source: str) -> None:
    result = html_to_text(source)
    assert result.text == ADDRESS
    assert NOTE_HIDDEN in result.notes
    assert NOTE_HIDDEN not in html_to_text(twin(source)).notes
