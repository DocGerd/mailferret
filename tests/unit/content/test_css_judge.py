"""The judge of cleaned characters in CSS (#374, T-04)."""

from __future__ import annotations

import ast
import inspect
from collections.abc import Callable

import pytest
from hypothesis import assume, example, given, settings
from hypothesis import strategies as st

from mailferret.content import css, css_judge
from mailferret.content.css import (
    Expired,
    Style,
    evaluate,
    mark_controls_in_math,
    parse_declarations,
    parse_stylesheet,
)
from mailferret.content.css_judge import (
    Element,
    Key,
    Reason,
    Target,
    Verdicts,
    Withheld,
    attribute_selectors,
    browser_sheet,
    browser_style,
    judge_element,
    judge_names,
    judge_sheet,
    reads_alike,
    selector_keys,
)
from mailferret.content.invisible import clean_text
from mailferret.limits import MAX_JUDGED_PIECES
from tests.unit.content.timing import assert_scales_linearly

Z = "\u200b"
BOM = "\ufeff"
NBSP = "\u00a0"
KELVIN = "\u212a"
DARK = "@media (prefers-color-scheme:dark)"
FORMAT_CHARS = [Z, BOM, "\u00ad", "\u200c", "\u2060", "\u202e", "\u3164", "\U000e0041"]
CONTROLS = ["\x01", "\x0b", "\x7f", "\x85", "\ufffe"]


def read_by_main(raw: str) -> str:
    return clean_text(mark_controls_in_math(raw))[0]


def sheet(
    raw: str, cleaned: str | None = None, media: str | None = None, **attributes: str
) -> Verdicts:
    written = dict(attributes)
    if media is not None:
        written["media"] = media
    seen = {name: read_by_main(value) for name, value in written.items()}
    return judge_element(
        Element("style", seen, read_by_main(raw) if cleaned is None else cleaned),
        Element("style", written, raw),
        frozenset(),
    )


def element(
    tag: str, attributes: dict[str, str], keys: frozenset[Key] = frozenset()
) -> tuple[Verdicts, Verdicts]:
    """The verdicts on ``attributes``, and on the twin without the cleaned characters."""
    seen = {name: read_by_main(value) for name, value in attributes.items()}
    return (
        judge_element(Element(tag, seen), Element(tag, attributes), keys),
        judge_element(Element(tag, seen), Element(tag, seen), keys),
    )


def on_element(reason: Reason) -> Withheld:
    return Withheld(Target.ELEMENT, reason)


def part(reason: Reason) -> Withheld:
    return Withheld(Target.PART, reason)


def selectors(reason: Reason, *keys: Key) -> Withheld:
    return Withheld(Target.SELECTORS, reason, keys=frozenset(keys))


def block(reason: Reason, *keys: Key) -> Withheld:
    return Withheld(Target.BLOCK, reason, keys=frozenset(keys))


def readers(*names: str) -> Withheld:
    return Withheld(Target.READERS, Reason.CUSTOM_PROPERTY, names=frozenset(names))


def cls(name: str) -> Key:
    return ("c", name)


X = cls("x")
DECLARED = selectors(Reason.DECLARATION, X)

CSS_BITS = [
    *("{", "}", ";", ":", "(", ")", '"', "'", "\\", "/*", "*/", "url(", "<!--", "-->", "@media "),
    *(".a", "#b", "p", ",", " ", "\n", "display", "none", "x"),
]
css_texts = st.lists(st.sampled_from(CSS_BITS), max_size=30).map("".join)


SHEETS: list[tuple[str, str, set[Withheld]]] = [
    ("property name", f".x{{x:y;displ{Z}ay:none}}", {DECLARED}),
    ("invalid override", f".x{{visibility:vis{Z}ible}}", {DECLARED}),
    ("duplicate", f".x{{display:none;display:bl{Z}ock}}", {DECLARED}),
    ("margin", f".x{{margin:0{Z}}}", {DECLARED}),
    ("unclosed block", f".x{{display:no{Z}ne", {DECLARED}),
    ("in a string", f'.x{{font:1em "a{Z}"}}', {DECLARED}),
    ("in a url", f".x{{background:url(a{Z})}}", {DECLARED}),
    ("in brackets", f".x{{width:calc(1px{Z})}}", {DECLARED}),
    ("non-blank before an exempt name", f".x{{{NBSP}font-family:a{Z}}}", {DECLARED}),
    ("inside an exempt name", f".x{{font{Z}-family:a}}", {DECLARED}),
    ("escaped exempt name", f".x{{\\66 ont-family:a{Z}}}", {DECLARED}),
    ("backslash", f".x{{x:y\\{Z};display:none}}", {part(Reason.SPLIT)}),
    (
        "longer name than url",
        f'.x{{y:{Z}url(a")}}.x2{{visibility:visible}}.b{{y:")}}',
        {part(Reason.SPLIT)},
    ),
    (
        "longer name than url, exempt",
        f".x{{font-family:a{Z}url(/*)}}",
        {part(Reason.SPLIT)},
    ),
    ("escaped bracket", f".a{{y:\\{Z}[}}.x{{visibility:visible}}.b{{y:]}}", {part(Reason.SPLIT)}),
    (
        "bracket out of a comment",
        f".a{{font-family:/{Z}*[*/}}.x{{visibility:visible}}",
        {part(Reason.SPLIT)},
    ),
    (
        "bracket closed in the wrong order",
        f".a{{font-family:[({Z}])}}",
        {part(Reason.SPLIT)},
    ),
    ("comment opener", f".x{{x:y}}/{Z}* .x{{display:none}} */", {part(Reason.SPLIT)}),
    ("comment closer", f"/* *{Z}/ .x{{visibility:visible}} /* */", {part(Reason.SPLIT)}),
    ("string cut by a form feed", '.x{font-family:"q\x0c;display:none}', {part(Reason.SPLIT)}),
    ("quote after url(", f'.x{{x:url({Z}"a)b")}}', {part(Reason.SPLIT)}),
    (
        "cdo",
        f"<!{Z}-- .x{{display:none}}",
        {selectors(Reason.SELECTOR, X)},
    ),
    (
        "selector",
        f".x{{visibility:hidden}}.a{Z}{{visibility:visible}}",
        {selectors(Reason.SELECTOR, cls("a"), cls(f"a{Z}"))},
    ),
    (
        "type selector",
        f"p{Z}{{display:none}}",
        {selectors(Reason.SELECTOR, ("t", "p"), ("t", f"p{Z}"))},
    ),
    (
        "compound and id",
        f"p.a{Z},#b,q#c{{display:none}}",
        {
            selectors(
                Reason.SELECTOR,
                ("tc", "p.a"),
                ("tc", f"p.a{Z}"),
                ("i", "b"),
                ("ti", "q#c"),
            )
        },
    ),
    (
        "a list one selector of which is invalid",
        ".a\x01,.b{visibility:visible}",
        {selectors(Reason.SELECTOR, cls("a"), cls("b"))},
    ),
    (
        "kelvin in a selector",
        f".{KELVIN}{Z}{{display:none}}",
        {selectors(Reason.SELECTOR, cls("k"), cls(f"{KELVIN}{Z}"), cls(f"k{Z}"))},
    ),
    ("no-break space in a selector", f".a{NBSP}{Z}{{display:none}}", {part(Reason.SELECTOR)}),
    (
        "in a dark block",
        f"{DARK}{{.a{Z}{{visibility:visible}}}}",
        {selectors(Reason.SELECTOR, cls("a"), cls(f"a{Z}"))},
    ),
    (
        "scheme prelude",
        f"@media (prefers-color-scheme:{Z}dark){{.x{{visibility:visible}}}}",
        {block(Reason.MEDIA, X)},
    ),
    ("before the at", f"{Z}{DARK}{{.x{{visibility:visible}}}}", {block(Reason.MEDIA, X)}),
    (
        "inner at-rule",
        f"@media screen{{@media (prefers-color-scheme:d{Z}ark){{.x{{visibility:visible}}}}}}",
        {block(Reason.MEDIA, X)},
    ),
    (
        "outer at-rule",
        f"@med{Z}ia screen{{@supports (x:y){{{DARK}{{.x{{visibility:visible}}}}}}}}",
        {block(Reason.MEDIA, X)},
    ),
    (
        "scheme named by a declaration",
        f"@supports{Z} (x:y){{.x{{visibility:visible;y:prefers-color-scheme}}}}",
        {block(Reason.MEDIA, X)},
    ),
    (
        "an at-rule to main only",
        f"/**{Z}/@a/**/.x{{display:none}}",
        {selectors(Reason.SELECTOR, X)},
    ),
    (
        "an at-rule to the browser only",
        f"/**{Z}/x*/@media screen{{.x{{display:none}}}}",
        {block(Reason.MEDIA, X)},
    ),
    (
        "a scheme to the browser only",
        f"@media /{Z}*, (prefers-color-scheme:dark), */ print{{.x{{display:none}}}}",
        {block(Reason.MEDIA, X)},
    ),
    (
        "statement in a block",
        f"{DARK}{{a{{}}{Z};.x{{visibility:visible}}}}",
        {part(Reason.STATEMENT)},
    ),
    (
        "statement two blocks down",
        f"@media screen{{{DARK}{{{Z}x:y;.x{{visibility:visible}}}}}}",
        {part(Reason.STATEMENT)},
    ),
    (
        "statement in an at-rule to the browser only",
        f"/**{Z}/x*/@media screen{{{Z};a{{}}}}",
        {part(Reason.STATEMENT)},
    ),
    (
        "a nested rule in the block",
        f"{DARK}{Z}{{.x{{.y{{x:y}}}}}}",
        {block(Reason.MEDIA, X)},
    ),
    (
        "custom value",
        f".x{{--a:no{Z}ne}}",
        {readers("--a")},
    ),
    ("custom case", f".x{{--A{KELVIN}:x{Z}}}", {readers(f"--A{KELVIN}")}),
    ("custom name", f".x{{--a{NBSP}:x{Z}}}", {readers("--a", f"--a{NBSP}")}),
    ("escaped custom", f".x{{-\\2d a:x{Z}}}", {readers("--a")}),
    ("broken custom", f".x{{-{Z}-a:none}}", {readers("--a"), DECLARED}),
    ("custom in an at-rule", f"@page{{--a:x{Z}}}", {readers("--a")}),
    (
        "colour scheme",
        f".x{{color-scheme:da{Z}rk}}",
        {DECLARED, part(Reason.COLOUR_SCHEME)},
    ),
    ("colour scheme of no key", f"p p{{color-scheme:dark{Z}}}", {part(Reason.COLOUR_SCHEME)}),
    ("colour scheme amid junk", f"p p{{x:y color-scheme:dark{Z}}}", {part(Reason.COLOUR_SCHEME)}),
    ("colour scheme selector", f"p p{Z}{{color-scheme:dark}}", {part(Reason.COLOUR_SCHEME)}),
    (
        "colour scheme under an at-rule",
        f"@supp{Z}orts (x:y){{p p{{color-scheme:dark}}}}",
        {part(Reason.COLOUR_SCHEME)},
    ),
    ("statement", f"a{{}}{Z};.x{{visibility:visible}}", {part(Reason.STATEMENT)}),
    ("stray brace", f"{Z}}}.x{{visibility:visible}}", {part(Reason.STATEMENT)}),
    ("stray brace after an at", f"@a{Z}}}.x{{visibility:visible}}", {part(Reason.STATEMENT)}),
    ("control before an at", "\x0b@import url(a);.x{x:y}", {part(Reason.STATEMENT)}),
    ("control after an at", f"a{{}}{Z}x;", {part(Reason.STATEMENT)}),
    (
        "escaped brace",
        f".x{{visibility:hidden}}.a{{y:(\\{Z}{{)}}.x{{visibility:visible}}.b{{y:}})}}",
        {part(Reason.SPLIT)},
    ),
    (
        "brace out of a comment",
        f".x{{visibility:hidden}}.a{{y:(/{Z}*{{*/)}}.x{{visibility:visible}}.b{{y:}})}}",
        {part(Reason.SPLIT)},
    ),
    (
        "quote past the last delimiter",
        f'{Z}url(a")")a{{}}.x{{display:none}}',
        {part(Reason.SPLIT)},
    ),
    ("url after a hyphen", f".x{{y:{Z}-url(a)}}", {part(Reason.SPLIT)}),
    ("url in a hash", f".x{{y:{Z}#url(a)}}", {part(Reason.SPLIT)}),
    ("url in an at-keyword", f".x{{y:{Z}@url(a)}}", {part(Reason.SPLIT)}),
    ("url after an escaped blank", f".x{{y:{Z}\\30 url(a)}}", {part(Reason.SPLIT)}),
    ("url after an escaped parenthesis", f".x{{y:({Z}\\)url(a))}}", {part(Reason.SPLIT)}),
    ("url spelt with a letter escape", f".x{{y:{Z}\\url(a)}}", {part(Reason.SPLIT)}),
    ("newline in an escape", f'.x{{y:{Z} "\\61\n}}', {part(Reason.SPLIT)}),
    ("control after the at sign", "a{}@\x01import url(a);.x{x:y}", {part(Reason.STATEMENT)}),
    ("zero width after an at", f'a{{}}@{Z}import "a";.x{{x:y}}', {part(Reason.STATEMENT)}),
    ("no name after a hyphen", f'a{{}}@-{Z}1 "a";.x{{x:y}}', {part(Reason.STATEMENT)}),
    (
        "scheme in an at-rule in a style rule",
        f".x{{@media /{Z}*,(prefers-color-scheme:dark),*/ print{{display:none}}}}",
        {selectors(Reason.MEDIA, X)},
    ),
    (
        "rule in an at-rule in a style rule",
        f".x{{@media /{Z}*,(prefers-color-scheme:dark),*/ print{{&{{display:none}}}}}}",
        {selectors(Reason.MEDIA, X)},
    ),
    (
        "inner of two at-rules in a style rule",
        f".x{{@supports (x:y){{@media /{Z}*,(prefers-color-scheme:dark),*/ print"
        "{display:none}}}",
        {selectors(Reason.MEDIA, X)},
    ),
    (
        "outer of two at-rules in a style rule",
        f".x{{@media /{Z}*,(prefers-color-scheme:dark),*/ print"
        "{@supports (x:y){display:none}}}",
        {selectors(Reason.MEDIA, X)},
    ),
    (
        "at-rule under two style rules",
        f".a{{.x{{@media /{Z}*,(prefers-color-scheme:dark),*/ print{{display:none}}}}}}",
        {selectors(Reason.MEDIA, cls("a"), X)},
    ),
    (
        "declaration in an at-rule in a style rule",
        f".x{{@media screen{{display:no{Z}ne}}}}",
        {DECLARED},
    ),
    (
        "declaration after a block in a nested at-rule",
        f".x{{@media screen{{a{{}}display:no{Z}ne}}}}",
        {DECLARED},
    ),
    ("declaration in a nested rule", f".x{{&{{display:no{Z}ne}}}}", {DECLARED}),
    (
        "selector of a nested rule",
        f".x{{&:not(.q{Z}){{display:none}}}}",
        {selectors(Reason.SELECTOR, X)},
    ),
    (
        "comment to main only",
        '.x{x:"\\a\n/*\x0c;visibility:hidden;y:*/}',
        {part(Reason.SPLIT)},
    ),
    (
        "comment to main only, a piece later",
        '.x{x:"\\a\n;y:/*\x0c;visibility:hidden;y:*/}',
        {part(Reason.SPLIT)},
    ),
    (
        "comment to main only, past the last delimiter",
        "\\url(/*)a{}/*\x01*/",
        {part(Reason.SPLIT)},
    ),
    (
        "at-rule of no scheme in a style rule",
        f".x{{display:none;@m{Z}edia screen{{display:block}}}}",
        {selectors(Reason.MEDIA, X)},
    ),
    (
        "condition of no scheme in a style rule",
        f".x{{@media (max-width:{Z}6px){{display:none}}}}",
        {selectors(Reason.MEDIA, X)},
    ),
    (
        "nested selector that only unhides",
        f".x{{display:none;&.q{Z}{{display:block}}}}",
        {selectors(Reason.SELECTOR, X)},
    ),
    (
        "nested under a name main cannot hold",
        f".x{NBSP}{Z}{{&{{display:no{Z}ne}}}}",
        {part(Reason.DECLARATION), part(Reason.SELECTOR)},
    ),
]

# Nothing main reads differs.
HARMLESS: list[tuple[str, str]] = [
    ("exempt", f".x{{font-family:a{Z};padding:0{Z};padding-left:1{Z}}}"),
    ("backslash and control", ".x{x:y\\\x01;display:none}"),
    ("unmodelled", f".x{{x:y{Z}}}"),
    ("unmodelled string", f'.x{{x:"{Z}"}}'),
    ("nested brackets", f'.x{{x:[a(b){Z}]url(c) "[" \\[}}'),
    ("url at the start", f".x{{x:url(a{Z})}}"),
    ("semicolon in parentheses", f".x{{x:(a;b{Z})}}"),
    ("comma in an at-rule of no scheme", f"@a{Z},.x{{display:none}}"),
    ("in a comment", f"/* a{Z}b */ .x{{display:none}}"),
    ("after the last rule", f".x{{display:none}}{Z}"),
    ("no declaration", f".x{{x:y;{Z}}}"),
    ("at-statement", f"@import url(a{Z}.css);.x{{display:none}}"),
    ("font face", f"@font-face{{src:url(a{Z})}}"),
    ("nested in a style rule", f".a{{x:y{Z};.b{{}}}}"),
    ("font face, no rule after", f"@font-face{{src:url(a{Z});x:y}}"),
    ("at-statement in a block", f"{DARK}{{@import url(a{Z});.x{{display:none}}}}"),
    ("statement after the last rule", f"{DARK}{{.x{{x:y}}{Z};}}"),
    ("an at-rule to main only, no effect", f"/**{Z}/@a/**/.x{{x:y}}"),
    ("modelled name in an at-rule", f"@page{{margin:0{Z}}}"),
    ("no effect, mark", f"{BOM}body{{margin:0}}"),
    ("no effect, padding", f"{BOM}body{{padding:0}}"),
    ("media of no scheme", f"@media (max-width:{Z}600px){{.x{{display:none}}}}"),
    ("selector of no key", f"div p{Z}{{display:none}}"),
    ("urls after tokens", f".x{{x:a url(a),url(b)url(c{Z}) [url(d)]}}"),
    ("escape before no newline", f'.x{{x:"\\61 {Z}"}}'),
    ("braces in parentheses", f".x{{x:({{{Z}}})}}"),
    ("unmodelled in a nested at-rule", f".x{{@media screen{{x:y{Z}}}}}"),
    ("comments where all is cut alike", f'.x{{x:"a";y:/*{Z}*/z}}/*{Z}*/'),
    ("no effect in a block", f"{DARK}{Z}{{.x{{x:y}}}}"),
]


@pytest.mark.parametrize(
    ("raw", "expected"), [(r, e) for _, r, e in SHEETS], ids=[n for n, _, _ in SHEETS]
)
def test_sheet(raw: str, expected: set[Withheld]) -> None:
    assert sheet(raw) == expected
    assert sheet(read_by_main(raw)) == set()


@pytest.mark.parametrize("raw", [r for _, r in HARMLESS], ids=[n for n, _ in HARMLESS])
def test_sheet_that_withholds_nothing(raw: str) -> None:
    assert read_by_main(raw) != raw
    assert sheet(raw) == set()


def test_a_backslash_before_a_control_leaves_the_split() -> None:
    assert sheet(".x{display:none\\\x01;x:y}") == {DECLARED}


def test_non_blank_before_a_selector() -> None:
    # equal preludes: the raw names are not needed
    assert sheet(f"{NBSP}.x{{display:n{Z}one}}") == {DECLARED}
    assert sheet(f"{NBSP}.x{Z}{{display:none}}") == {part(Reason.SELECTOR)}


def test_comment_and_escape_in_a_raw_selector() -> None:
    # main reads the comment as a blank, which leaves no selector it models
    assert sheet(f"p/**/.a{Z}{{display:none}}") == {selectors(Reason.SELECTOR, ("tc", f"p.a{Z}"))}
    assert sheet(f".\\61{Z}{{display:none}}") == {
        selectors(Reason.SELECTOR, cls("a"), cls(f"a{Z}"))
    }
    # a pseudo-class with a cleaned character after it is none
    assert sheet(f":ROOT{Z}{{display:none}}") == {selectors(Reason.SELECTOR, ("r", ":root"))}


def test_a_reference_in_math_that_took_the_semicolon() -> None:
    source = "<p>calc(</p><style>.x{x:y&#11;display:none}"
    cleaned = read_by_main(source).partition("<style>")[2]
    raw = source.partition("<style>")[2]
    assert sheet(raw, cleaned) == {part(Reason.SPLIT)}


# --- <style media> and other attributes of <style> --------------------------------------------


@pytest.mark.parametrize("media", [f"screen{Z}", f"(prefers-color-scheme:{Z}dark)"])
def test_style_media(media: str) -> None:
    css_text = ".x{visibility:visible}p.a{display:none}.b{x:y}"
    keys = (X, ("tc", "p.a"))
    assert sheet(css_text, media=media) == {block(Reason.STYLE_MEDIA, *keys)}
    assert sheet(css_text, media=read_by_main(media)) == set()


def test_style_media_over_a_colour_scheme() -> None:
    assert sheet("p p{color-scheme:dark}", media=f"screen{Z}") == {part(Reason.COLOUR_SCHEME)}
    assert sheet("color-scheme:dark;", media=f"screen{Z}") == {part(Reason.COLOUR_SCHEME)}


def test_other_style_attributes() -> None:
    assert sheet(".x{x:y}", type=f"text/{Z}css") == {part(Reason.ATTRIBUTE)}
    assert sheet(".x{x:y}", title=f"a{Z}") == set()


# --- the byte order mark -----------------------------------------------------------------------


def test_a_byte_order_mark_has_its_own_reason() -> None:
    body = ("t", "body")
    assert sheet(f"{BOM}body{{color:#333}}") == {
        selectors(Reason.BYTE_ORDER_MARK, body, ("t", f"{BOM}body"))
    }
    assert sheet(f"{BOM}{DARK}{{.x{{visibility:visible}}}}") == {block(Reason.BYTE_ORDER_MARK, X)}
    assert sheet(f'{BOM}@charset "a";body{{color:red}}') == {part(Reason.BYTE_ORDER_MARK)}


@pytest.mark.parametrize(
    "raw",
    [
        f" {BOM}.x{{display:none}}",
        f"{BOM}{BOM}.x{{display:none}}",
        f"{BOM}.x{{display:no{Z}ne}}",
        f"{BOM}.x{{display:none}}{Z}",
        f"{Z}.x{{display:none}}",
    ],
    ids=["after a blank", "twice", "and in a value", "and at the end", "zero width space"],
)
def test_near_a_byte_order_mark(raw: str) -> None:
    found = sheet(raw)
    assert found
    assert Reason.BYTE_ORDER_MARK not in {one.reason for one in found}


def test_a_byte_order_mark_beside_another_difference() -> None:
    for found in (
        sheet(f"{BOM}.x{{display:none}}", media=f"screen{Z}"),
        sheet(f"{BOM}.x{{display:none}}", type=f"a{Z}"),
    ):
        assert found
        assert Reason.BYTE_ORDER_MARK not in {one.reason for one in found}


# --- names -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_tag", "raw_names"),
    [
        (f"p{Z}", ["class", "id"]),
        ("p", ["class", f"id{Z}"]),
        ("p", ["class"]),
        ("p", ["id", "class"]),
    ],
)
def test_other_names(raw_tag: str, raw_names: list[str]) -> None:
    assert judge_names("p", ["class", "id"], raw_tag, raw_names) == {part(Reason.MARKUP)}
    assert judge_names("p", ["class", "id"], "p", ["class", "id"]) == set()
    cleaned = Element("p", dict.fromkeys(["class", "id"], "a"))
    written = Element(raw_tag, dict.fromkeys(raw_names, "a"))
    assert judge_element(cleaned, written, frozenset()) == {part(Reason.MARKUP)}


# --- rule by rule ------------------------------------------------------------------------------


def rules(raw: str) -> list[tuple[str, set[Key], bool, set[Withheld]]]:
    return [
        (raw[one.start : one.end], set(one.keys), one.leading_mark, set(one.withheld))
        for one in judge_sheet(read_by_main(raw), raw).rules
    ]


BODY = {("t", "body"), ("t", f"{BOM}body")}


@pytest.mark.parametrize(
    "before",
    ["", "h1{x:y}", "h1{x:y}\r\n/* c\r\n */\r\n", "<!-- h1{x:y} -->\n", "/**/<!-->;"],
)
def test_each_rule_is_reported_with_its_extent(before: str) -> None:
    rule = f"{BOM}body{{color:#333}}"
    raw = before + rule + "p{x:y}"
    [(text, keys, mark, withheld)] = rules(raw)
    assert text.endswith(rule)
    assert raw[: raw.index(rule)].endswith(text[: -len(rule)])
    assert keys == BODY
    assert mark
    assert withheld == {selectors(Reason.SELECTOR, *BODY)}


def test_extent_over_comments_and_cdo() -> None:
    rule = f"<!-- /*\r\n*/ {BOM}body{{color:#333}}"
    raw = f"a{{x:y}}\r\n{rule} -->"
    assert [text for text, *_ in rules(raw)] == [f"\r\n{rule}"]


@pytest.mark.parametrize(
    "raw",
    [
        f"{BOM}{BOM}body{{color:#333}}",
        f"{BOM}body{{color:#333{Z}}}",
        f"{BOM}body{Z}{{color:#333}}",
        f"a,{BOM}body{{color:#333}}",
        f"{Z}body{{color:#333}}",
        f"{DARK}{{{BOM}body{{color:#333}}}}",
        f"body{{{BOM}color:#333}}",
    ],
    ids=["twice", "and in a value", "and in the name", "later", "zero width", "inside", "decl"],
)
def test_a_rule_that_differs_in_more_than_a_leading_mark(raw: str) -> None:
    [(text, _, mark, _)] = rules(raw)
    assert text == raw
    assert not mark


def test_a_rule_that_differs_only_in_what_main_takes_for_a_comment() -> None:
    raw = '.x{x:"\\a\n/*\x0c;visibility:hidden;y:*/}'
    [(text, keys, mark, withheld)] = rules(raw)
    assert (text, keys, mark) == (raw, {X}, False)
    assert withheld == {part(Reason.SPLIT)}


def test_a_statement_that_differs_is_not_a_split() -> None:
    raw = f'h1{{x:y}}{BOM}@charset "a";td{{display:none}}'
    report = judge_sheet(read_by_main(raw), raw)
    assert report.withheld == {part(Reason.STATEMENT)}
    [(text, keys, mark, withheld)] = rules(raw)
    assert (text, keys, mark) == (f'{BOM}@charset "a";', set(), True)
    assert withheld == {part(Reason.STATEMENT)}


def test_each_rule_withholds_its_own() -> None:
    raw = f".a{{display:no{Z}ne}}.b{{display:no{Z}ne}}"
    assert [one[3] for one in rules(raw)] == [
        {selectors(Reason.DECLARATION, cls("a"))},
        {selectors(Reason.DECLARATION, cls("b"))},
    ]


def test_nothing_in_an_unclosed_comment_is_a_rule() -> None:
    assert selector_keys("/*.b{x:y}", "a{x:y}/*.c{x:y}") == {("t", "a")}


def test_sheets_cut_differently_report_no_rules() -> None:
    raw = f".a{{x:y\\{Z};display:none}}"
    assert judge_sheet(read_by_main(raw), raw) == ({part(Reason.SPLIT)}, ())


def test_a_sheet_and_its_copy_report_nothing() -> None:
    assert judge_sheet(".a{display:none}", ".a{display:none}") == (set(), ())
    raw = f"/*{Z}*/.a{{x:y}}{Z}"
    assert judge_sheet(read_by_main(raw), raw).rules == ()


def test_a_sheet_alone_has_the_mark_reason_too() -> None:
    raw = f"{BOM}body{{color:#333}}"
    report = judge_sheet(read_by_main(raw), raw)
    assert {one.reason for one in report.withheld} == {Reason.BYTE_ORDER_MARK}


LINE_BITS = ["\r", "\n", "\f", "\x00", "\\\r\n", "<!-->", "<!--->"]


@given(st.lists(st.sampled_from(CSS_BITS + LINE_BITS), max_size=30).map("".join))
@example("\r\r\n{")
def test_a_sheet_cut_where_a_piece_ends_has_the_same_pieces(text: str) -> None:
    pieces, delimiters, ends, written = css_judge._split(text, css_judge._Clock(None))
    assert "".join(map("".join, zip(written, delimiters, strict=True))) == css.preprocess(text)
    # the text ``parse_stylesheet`` cuts
    marked = css._strip_comments(text, "\x00")[0].replace("<!--", " ").replace("-->", " ")
    assert "".join(map("".join, zip(pieces, delimiters, strict=True))) == marked
    assert ends[-1] == len(text)
    for index, end in enumerate(ends[:-1]):
        assert text[end - 1] == delimiters[index]
        assert css_judge._split(text[:end], css_judge._Clock(None))[0] == [*pieces[: index + 1], ""]


# --- class and id ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "keys"),
    [
        (f"x{Z}", {X}),
        (f"x y{Z}", {("tc", f"p.y{Z}")}),
        (f"x{Z}", {("tc", "p.x")}),
        ("a\x01x", {X}),
        (f"x{NBSP}y z{Z}", {X}),
        (f"{KELVIN} y{Z}", {cls("k")}),
    ],
    ids=["zero width", "raw only", "tag qualified", "control", "no-break space", "kelvin"],
)
def test_class(raw: str, keys: set[Key]) -> None:
    found, twin = element("p", {"class": raw}, frozenset(keys))
    assert found == {on_element(Reason.CLASS_OR_ID)}
    assert twin == set()


@pytest.mark.parametrize(
    ("raw", "keys"),
    [(f"foo\u00adbar x{Z}y", {cls("zz")}), (f"x y{Z}", {X}), (f"x{Z}", set())],
)
def test_class_that_matches_the_same_rules(raw: str, keys: set[Key]) -> None:
    assert element("p", {"class": raw}, frozenset(keys))[0] == set()


@pytest.mark.parametrize(
    ("raw", "keys"),
    [
        (f"a{Z}", {("i", "a")}),
        (f"a{Z}", {("ti", "p#a")}),
        (f"a{Z}", {("i", f"a{Z}")}),
        (f"{KELVIN}{Z}", {("i", "k")}),
    ],
)
def test_id(raw: str, keys: set[Key]) -> None:
    found, twin = element("p", {"id": raw}, frozenset(keys))
    assert found == {on_element(Reason.CLASS_OR_ID)}
    assert twin == set()
    assert element("p", {"id": raw}, frozenset({cls("a")}))[0] == set()


# --- other attributes --------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["bgcolor", "width", "hidden", "fill", "data-x"])
def test_attribute(name: str) -> None:
    found, twin = element("p", {name: f"1{Z}"})
    assert found == {on_element(Reason.ATTRIBUTE)}
    assert twin == set()


@pytest.mark.parametrize("name", ["alt", "href", "src", "title"])
def test_exempt_attribute(name: str) -> None:
    for tag in ("p", "body"):
        assert element(tag, {name: f"a{Z}"})[0] == set()


def test_attribute_of_body() -> None:
    assert element("body", {"bgcolor": f"#fff{Z}"})[0] == {part(Reason.ATTRIBUTE)}


@pytest.mark.parametrize(
    "attributes",
    [
        {"name": "color-scheme", "content": f"dark{Z}"},
        {"name": f"color-{Z}scheme", "content": "dark"},
        {"name": " Supported-Color-Schemes\x01", "content": "dark"},
    ],
)
def test_colour_scheme_meta(attributes: dict[str, str]) -> None:
    assert element("meta", attributes)[0] == {part(Reason.COLOUR_SCHEME)}


def test_other_meta() -> None:
    assert element("meta", {"name": "viewport", "content": f"a{Z}"})[0] == {
        on_element(Reason.ATTRIBUTE)
    }


# --- style attributes --------------------------------------------------------------------------

STYLED = on_element(Reason.DECLARATION)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (f"x:y;visibility:vis{Z}ible", {STYLED}),
        (f"display:none !impor{Z}tant", {STYLED}),
        (f"x:y\\{Z};display:none", {STYLED}),
        (f"x:y\\{Z};--a:none", {STYLED, readers("--a")}),
        (f"--b:1;x:y\\{Z};--a:none", {STYLED, readers("--a", "--b")}),
        (f"x:y\\{Z};color-scheme:dark", {STYLED, part(Reason.COLOUR_SCHEME)}),
        (f"--a:no{Z}ne", {readers("--a")}),
        (f"color-scheme:da{Z}rk", {STYLED, part(Reason.COLOUR_SCHEME)}),
        (f"x:y;/{Z}* */display:none", {STYLED}),
        (f"x:y\\{Z}[;--a:none;z:]", {STYLED}),
        (f"x:{Z}url(a)", {STYLED}),
        # as many pieces either way, but not the same ones
        (f"x:y\\{Z};display:none;/**{Z}/;z:1*/", {STYLED}),
        (f"/*x*{Z}/display:none", {STYLED}),
        (f"x:y\\{Z}{{;visibility:visible;z:}}", {STYLED}),
        (f"x:y/{Z}*{{*/;visibility:visible;z:}}", {STYLED}),
        (f"visibility:hidden;y:(/{Z}*{{*/);visibility:visible;z:}})", {STYLED}),
        (f"--b:\\{Z}{{;visibility:visible;z:}}", {STYLED, readers("--b")}),
        (f"q{{}}visibility:vis{Z}ible", {STYLED}),
        ('x:"\\a\n;y:/*\x0c;visibility:visible*/', {STYLED}),
    ],
)
def test_style_attribute(raw: str, expected: set[Withheld]) -> None:
    found, twin = element("p", {"style": raw})
    assert found == expected
    assert twin == set()


@pytest.mark.parametrize(
    "raw",
    [f"font-family:a{Z};padding:0{Z}", f"x:y{Z}", f"x:(a;b{Z})", f"/*{Z}*/x:y", f"x:y;{Z}"],
)
def test_style_attribute_that_withholds_nothing(raw: str) -> None:
    assert element("p", {"style": raw})[0] == set()


# --- selector keys -----------------------------------------------------------------------------


def test_selector_keys_are_those_of_both_readings_at_any_depth() -> None:
    raw = f".a{Z}{{x:y}}{DARK}{{#b{{x:y}}}}"
    assert selector_keys(read_by_main(raw), raw) == {
        cls("a"),
        cls(f"a{Z}"),
        ("i", "b"),
    }


@given(css_texts)
def test_every_rule_main_files_has_its_key(text: str) -> None:
    filed = parse_stylesheet(text)
    assert set(filed._flags) | filed.refused <= selector_keys(text, text)


@given(css_texts)
def test_declarations_are_cut_as_main_cuts_them(text: str) -> None:
    pieces, written = css_judge._attribute_pieces(text, css_judge._Clock(None))
    assert ";".join(written) == css.preprocess(text)
    named = [piece for piece in pieces if ":" in piece.replace("\x00", " ")]
    assert len(named) == len(parse_declarations(text)[0])


# --- the modelled properties -------------------------------------------------------------------

PROBES = [
    *("none", "hidden", "collapse", "0", "-9999px", "1px", "100px", "transparent", "red"),
    *("visible", "dark", "text", "initial", "scale(0)", "rect(0,0,0,0)", "fail-closed()"),
]


def test_every_property_css_reads_is_modelled() -> None:
    names = {
        node.value
        for node in ast.walk(ast.parse(inspect.getsource(css)))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    } | css._VARIABLE_PROPERTIES
    read = {
        name
        for name in names
        if "\x00" not in name  # internal, no sheet can spell it
        and any(evaluate([(name, probe, False)]) != Style() for probe in PROBES)
    }
    assert {"display", "color-scheme", "all", "-webkit-transform"} <= read
    assert [name for name in read if not css_judge._modelled(name)] == []
    assert not css_judge._modelled("font-family")
    assert not css_judge._modelled("padding")


# --- properties --------------------------------------------------------------------------------

attribute_maps = st.dictionaries(
    st.sampled_from(["class", "id", "style", "name", "content", "media", "bgcolor"]), st.text()
)


@given(st.sampled_from(["p", "body", "meta", "style"]), attribute_maps, st.text() | css_texts)
def test_equal_values_withhold_nothing(tag: str, attributes: dict[str, str], text: str) -> None:
    one = Element(tag, attributes, text)
    assert judge_element(one, one, selector_keys(text, text)) == set()


DARK_SHEET = f"{DARK}{{.x{{visibility:visible}}}}"
# Every place before the last brace, less where nothing main reads can change: between the two
# braces that close a block, and the selector of a rule that only sets a custom property.
SHEET_POSITIONS = [
    *((".x{visibility:hidden}", i) for i in range(21)),
    *(("p.a,#b{display:none;color:#333}", i) for i in range(31)),
    *((DARK_SHEET, i) for i in range(len(DARK_SHEET) - 1)),
    *((".x{color-scheme:dark}", i) for i in range(21)),
    *((".x{--a:none}", i) for i in range(3, 12)),
]


@given(st.sampled_from(SHEET_POSITIONS), st.sampled_from(FORMAT_CHARS))
def test_a_format_character_in_a_sheet_is_never_nothing(
    position: tuple[str, int], char: str
) -> None:
    text, index = position
    raw = text[:index] + char + text[index:]
    assert read_by_main(raw) == text
    assert sheet(raw)


@given(
    st.sampled_from([0, 2, 3, 13, 14, 20]),
    st.sampled_from(CONTROLS),
)
def test_a_control_between_tokens_is_never_nothing(index: int, char: str) -> None:
    text = ".x{visibility:hidden}"
    raw = text[:index] + char + text[index:]
    assume(read_by_main(raw) != raw)
    assert sheet(raw)


@given(
    st.sampled_from(
        [
            ("style", "visibility:hidden;--a:none"),
            ("class", "x"),
            ("id", "x"),
            ("bgcolor", "#fff"),
        ]
    ),
    st.integers(0, 30),
    st.sampled_from(FORMAT_CHARS),
)
def test_a_format_character_in_an_attribute_is_never_nothing(
    attribute: tuple[str, str], index: int, char: str
) -> None:
    name, value = attribute
    assume(index <= len(value))
    raw = value[:index] + char + value[index:]
    assert element("p", {name: raw}, frozenset({X, ("i", "x")}))[0]


@settings(max_examples=50)
@given(css_texts, st.integers(0, 200), st.sampled_from(FORMAT_CHARS + CONTROLS))
def test_any_sheet_is_judged(text: str, index: int, char: str) -> None:
    raw = text[:index] + char + text[index:]
    sheet(raw, media=char)
    selector_keys(read_by_main(raw), raw)


# --- the deadline ------------------------------------------------------------------------------

LONG = "a{display:none}" * 400
ENTRIES: list[Callable[[Callable[[], bool]], object]] = [
    lambda expired: judge_sheet(LONG, Z + LONG, expired),
    lambda expired: selector_keys(LONG, LONG, expired),
    lambda expired: judge_element(
        Element("style", {}, LONG), Element("style", {}, Z + LONG), frozenset(), expired
    ),
    lambda expired: judge_element(
        Element("p", {"style": "x:y;" * 400}),
        Element("p", {"style": "x:y;" * 400 + Z}),
        frozenset(),
        expired,
    ),
]


@pytest.mark.parametrize("entry", ENTRIES)
def test_the_deadline_is_asked_at_once_and_again(
    entry: Callable[[Callable[[], bool]], object],
) -> None:
    with pytest.raises(Expired):
        entry(lambda: True)
    asked: list[None] = []

    def later() -> bool:
        asked.append(None)
        return len(asked) > 2

    with pytest.raises(Expired):
        entry(later)


# --- cost --------------------------------------------------------------------------------------


def _sheet_of(raw: str) -> None:
    judge_element(Element("style", {}, read_by_main(raw)), Element("style", {}, raw), frozenset())


def _blocks_of(opening: str, count: int) -> str:
    return opening * count + ".x{display:none}" + "}" * count


SHAPES: list[Callable[[int], str]] = [
    lambda n: ".a{display:n" + Z + "one}" * 1 + (".b{display:n" + Z + "one}") * n,
    lambda n: ",".join([".a"] * n) + "{" + f"display:n{Z}one;" * n + "}",
    lambda n: ",".join([f".a{Z}"] * n) + "{display:none}",
    lambda n: _blocks_of(f"{DARK}{Z}{{", n),
    lambda n: _blocks_of(f".a{Z}{{", n),
    lambda n: _blocks_of(".a{", n) + Z,
    lambda n: "{" * n + f"x:y{Z}",
    lambda n: "}" * n + f"{Z}}}" * n,
    lambda n: ";" * n + f"{Z};" * n,
    lambda n: "(" * n + Z,
    lambda n: "url(" * n + Z,
    lambda n: "/*" * n + Z,
    lambda n: '"\\' * n + Z,
    lambda n: ".x{all:inherit" + f";all:inherit{Z}" * n + "}",
    lambda n: "/**/<!---->\r\n;" * n + f"{Z}a{{display:none}}",
    lambda n: f"{BOM}a{{display:none}}" * n,
    lambda n: "@a{" + f"{Z}x;" * n + "a{}}",
    lambda n: "@a{" + f"{Z}x;a{{}}" * n + "}",
    lambda n: ".a{" * n + f"display:n{Z}one" + "}" * n,
    lambda n: ".x{x:" + "\\a " * n + Z,
    lambda n: ".x{x:" + "a url(b) " * n + Z,
    lambda n: ".x{x:" + "a" * n + "\\" + Z,
]


@pytest.mark.parametrize("shape", SHAPES)
def test_a_sheet_is_judged_in_linear_time(shape: Callable[[int], str]) -> None:
    assert_scales_linearly(lambda n: _sheet_of(shape(n)), 500, 4000)


@pytest.mark.parametrize("shape", SHAPES)
def test_keys_are_read_in_linear_time(shape: Callable[[int], str]) -> None:
    assert_scales_linearly(lambda n: selector_keys(shape(n), shape(n)), 500, 4000)


def test_many_rules_against_long_class_lists_are_linear() -> None:
    def work(n: int) -> None:
        rules = "".join(f".c{i}{{display:none}}" for i in range(n))
        keys = selector_keys(rules, rules)
        long = " ".join(f"c{i}" for i in range(n))
        element("p", {"class": long + Z}, keys)
        for i in range(n):
            element("p", {"class": f"c{i}{Z}"}, keys)

    assert_scales_linearly(work, 500, 4000)


def test_attributes_and_names_are_judged_in_linear_time() -> None:
    def work(n: int) -> None:
        element("p", {f"a{i}": f"1{Z}" for i in range(n)})
        element("p", {"style": f"display:n{Z}one;" * n})
        element("p", {"style": f"--a{Z}:1;" * n + f"x:y\\{Z};"})
        element("p", {"style": "(" * n + Z})
        judge_names("p", ["a"] * n, "p", ["a"] * n)

    assert_scales_linearly(work, 500, 4000)


OVERSIZED: Verdicts = frozenset({Withheld(Target.PART, Reason.OVERSIZED)})


@pytest.mark.parametrize("unit", ["{", "a{}", "}", ";", "b{{{}}}", "@media x{"])
def test_a_sheet_past_l105_withholds_the_part(unit: str) -> None:
    text = unit * (MAX_JUDGED_PIECES + 1)
    report = judge_sheet(text, Z + text)
    assert report == (OVERSIZED, ())
    assert sheet(Z + text) == OVERSIZED
    assert selector_keys(text, Z + text) is None


def test_a_style_attribute_past_l105_withholds_the_part() -> None:
    assert element("p", {"style": "a:;" * MAX_JUDGED_PIECES + Z})[0] == OVERSIZED
    assert element("p", {"style": "a:;" * (MAX_JUDGED_PIECES - 2) + Z})[0] != OVERSIZED


def test_l105_counts_pieces_and_blocks() -> None:
    # a rule is a block and two pieces, and one piece follows the last
    rules = "a{}" * ((MAX_JUDGED_PIECES - 1) // 3)
    assert judge_sheet(rules, Z + rules).withheld != OVERSIZED
    assert judge_sheet(rules + "a{}", Z + rules + "a{}").withheld == OVERSIZED


def test_a_large_ordinary_sheet_is_under_l105() -> None:
    rules = "".join(f".c{i}{{color:#333;margin:0;padding:0}}\n" for i in range(4000))
    raw = f"@media (prefers-color-scheme:dark){{{rules}}}{BOM}p{{x:y}}"
    report = judge_sheet(clean_text(raw)[0], raw)
    assert report.rules
    assert Reason.OVERSIZED not in {verdict.reason for verdict in report.withheld}


def test_a_form_feed_is_a_blank_except_beside_a_string() -> None:
    assert sheet("p{color:\x0c#333;\x0c}\x0c") == frozenset()
    assert element("p", {"style": "color:\x0c#333"})[0] == frozenset()
    assert sheet('p{color:red;x:"a\x0cb"}')
    assert element("p", {"style": 'color:"a\x0cb"'})[0]


@pytest.mark.parametrize(
    ("raw", "read"),
    [
        (f"{BOM}body{{color:#333}}", ""),
        (f"{BOM}body,td{{x:y}}p{{x:z}}", "td{x:y}p{x:z}"),
        (f"h1{{}}\r\n{BOM}.x{{}}p{{}}", "h1{}p{}"),
        (f"{BOM}@media screen{{.a{{x:y}}}}td{{}}", "td{}"),
        (f'{BOM}@charset "x";td{{}}p{{}}', "p{}"),
        (f"{BOM}a b,td{{}}", "td{}"),
        (f"p{{content:'{BOM}'}}", f"p{{content:'{BOM}'}}"),
        (f"p{{}} x{BOM}{{}}", f"p{{}} x{BOM}{{}}"),
    ],
)
def test_browser_sheet(raw: str, read: str) -> None:
    assert browser_sheet(raw) == read


@pytest.mark.parametrize(
    ("raw", "read"),
    [
        (f"color:#333{Z};x:y", ";x:y"),
        (f"x:y;{BOM}display : none{Z} !important", "x:y;"),
        (f"col{Z}or:red", ""),
        (f"{Z}padding:4px;x:y", ";x:y"),
        (f"x{Z}:y", ""),
        (f"x:y;-{Z}-a:b", "x:y;"),
        (f"color:red/**/{Z};width:1px", ";width:1px"),
        ("color:red\x01", ""),
    ],
)
def test_browser_style_drops(raw: str, read: str) -> None:
    assert browser_style(raw) == read


@pytest.mark.parametrize(
    "raw",
    [
        "color:red",
        f"color:red;{Z}",
        f"color:red/*{Z}*/",
        f"--a:b{Z}",
        f"--{Z}a:b",
        f"padding:4px{Z}",
        f"color{Z}:red" + '"',
        f"color:var(--a{Z})",
        f"width:calc(1px{Z})",
        f"background:url(a{Z})",
        f'color:"{Z}"',
        f"color:red{Z}\\",
        f"color:red{Z}/1",
        f"font:1px a{Z}",
        f"font-family:a{Z}",
        f"color-scheme:dark{Z}",
        f"color{Z}",
        f"a:);color:red{Z}",
    ],
)
def test_browser_style_keeps(raw: str) -> None:
    assert browser_style(raw) == raw


@pytest.mark.parametrize(
    ("raw", "read"),
    [
        (f"a{{color:red{Z};x:y}}", "a{;x:y}"),
        (f"a{{color:red{Z}}}b{{top:0{Z}", "a{}b{"),
        (f"@media screen{{a{{color:red{Z}}}}}", "@media screen{a{}}"),
        (f"color:red{Z};a{{}}", f"color:red{Z};a{{}}"),
        (f"@media screen{{color:red{Z};a{{}}}}", f"@media screen{{color:red{Z};a{{}}}}"),
        (f"@font-face{{top:0{Z}}}", f"@font-face{{top:0{Z}}}"),
        (f"a{{top:0{Z}{{}}}}", f"a{{top:0{Z}{{}}}}"),
        (f"a{{x:)}}b{{top:0{Z}}}", f"a{{x:)}}b{{top:0{Z}}}"),
    ],
)
def test_browser_sheet_without_declarations(raw: str, read: str) -> None:
    assert browser_sheet(raw) == read


@pytest.mark.parametrize(
    ("tag", "name", "cleaned", "raw"),
    [
        ("body", "data-x", "v", f"v{Z}"),
        ("p", "aria-label", "x", f"{Z}x"),
        ("html", "xml:lang", "en", f"e{Z}n"),
        ("a", "rel", "noopener", f"noopener{Z}"),
        ("table", "width", "600", f"600{BOM}"),
        ("td", "height", "50%", f"50%{Z}"),
        ("td", "cellpadding", " 0px", f" 0px{Z}"),
    ],
)
def test_reads_alike(tag: str, name: str, cleaned: str, raw: str) -> None:
    assert reads_alike(tag, name, cleaned, raw, frozenset())


@pytest.mark.parametrize(
    ("tag", "name", "cleaned", "raw", "sheet"),
    [
        ("p", "data-x", "v", f"v{Z}", "[data-x=v]{x:y}"),
        ("p", "data-x", "v", f"v{Z}", "p[ /**/ D\\41 TA-X ]{x:y}"),
        ("p", "lang", "en", f"en{Z}", "p:not(:lang(en)){x:y}"),
        ("p", "xml:lang", "en", f"en{Z}", ":LANG(en){x:y}"),
        ("p", "dir", "rtl", f"rtl{Z}", ":dir(rtl){x:y}"),
        ("td", "width", "600", f"600{Z}", 'td[width="600"]{x:y}'),
        ("td", "width", "600", f"6{Z}00", ""),
        ("td", "width", "600", f"{Z}600", ""),
        ("td", "width", "6", f"6{Z}0", ""),
        ("td", "width", "auto", f"auto{Z}", ""),
        ("rect", "width", "600", f"600{Z}", ""),
        ("td", "bgcolor", "#ffffff", f"#ffffff{Z}", ""),
        ("p", "rel", "x", f"x{Z}", ""),
        ("input", "type", "hidden", f"hidden{Z}", ""),
        ("p", "hidden", "", f"{Z}", ""),
    ],
)
def test_reads_otherwise(tag: str, name: str, cleaned: str, raw: str, sheet: str) -> None:
    assert not reads_alike(tag, name, cleaned, raw, attribute_selectors([sheet]))


@pytest.mark.parametrize(
    "sheet",
    [
        "[data-x]{x:y}",
        "p[ data-x |= v ]{x:y}",
        "[*|data-x]{x:y}",
        "[|data-x]{x:y}",
        "[data-x",
        'a{content:"[y="}[data-x]{x:y}',
        'a{content:"["}[title="]"][data-x]{x:y}',
    ],
)
def test_attribute_selector_names(sheet: str) -> None:
    assert "data-x" in attribute_selectors([sheet])


def test_attribute_selector_names_with_a_namespace_or_a_dot() -> None:
    sheet = "[xml\\:lang]{x:y}[data-a\\.b]{x:y}:dir(rtl){x:y}"
    assert attribute_selectors([sheet]) >= {"xml", "lang", "data-a.b", "dir"}


def test_attribute_selector_names_are_whole() -> None:
    assert reads_alike("p", "lang", "en", f"en{Z}", attribute_selectors(["[hreflang]{x:y}"]))


@pytest.mark.parametrize(
    ("raw", "read"),
    [
        (f"{BOM}*,td{{x:y}}p{{x:y}}", "p{x:y}"),
        (f"{BOM}*|b, td{{x:y}}", ""),
        (f"{BOM}a:link,a:visited{{x:y}}", "a:visited{x:y}"),
        (f"{BOM}:root, .a:HOVER > b + i ~ .c *{{x:y}}", " .a:HOVER > b + i ~ .c *{x:y}"),
        (f'{BOM}@charset "utf-8";', ""),
        (f"p{{x:y}}{BOM}@charset 'u'\n", "p{x:y}"),
    ],
)
def test_browser_sheet_of_a_list_or_a_charset(raw: str, read: str) -> None:
    assert browser_sheet(raw) == read


@pytest.mark.parametrize(
    "raw",
    [
        f"{BOM} *,td{{}}",
        f"{BOM}a:x,td{{}}",
        f"{BOM}a:linkx,td{{}}",
        f"{BOM}a::before,td{{}}",
        f"{BOM}a:not(b),td{{}}",
        f"{BOM}a:link,x:y{{}}",
        f"{BOM}a:link,td[x]{{}}",
        f"{BOM}a:link,,td{{}}",
        f"{BOM}a:link,td/**/b{{}}",
        f'{BOM}@charset "u";x',
        f"{BOM}@charset u;",
        f"{BOM}@import 'a';",
    ],
)
def test_browser_sheet_unsure_of_a_list_or_a_charset(raw: str) -> None:
    assert browser_sheet(raw) is None


@pytest.mark.parametrize(
    "shape",
    [
        lambda n: f"{BOM}a:link{' b' * n}!,td{{}}",
        lambda n: f"{BOM}a{':link' * n}!,td{{}}",
        lambda n: f"{BOM}a:link,{'a > ' * n}!{{}}",
        lambda n: f"{BOM}a:link,{'td, ' * n}!{{}}",
        lambda n: f"{BOM}a:link,b{' ' * n}!{{}}",
    ],
    ids=["first descendants", "first pseudos", "combinators", "list", "blanks"],
)
def test_a_list_with_a_pseudo_class_is_read_in_linear_time(shape: Callable[[int], str]) -> None:
    assert_scales_linearly(lambda n: browser_sheet(shape(n)), 2000, 64000)


@pytest.mark.parametrize("raw", [f"{BOM})", f"{BOM}({{)", f"{BOM}x:y"])
def test_a_mark_on_a_statement_without_a_block_is_not_dropped(raw: str) -> None:
    assert browser_sheet(raw) is None


def test_a_mark_verdict_without_a_rule() -> None:
    report = judge_sheet(")", f"{BOM})")
    assert report == (frozenset({Withheld(Target.PART, Reason.BYTE_ORDER_MARK)}), ())


def test_browser_sheet_past_l105_and_past_a_deadline() -> None:
    assert browser_sheet(f"{BOM}a{{}}" * (MAX_JUDGED_PIECES + 1)) is None
    with pytest.raises(Expired):
        browser_sheet(f"{BOM}a{{}}", lambda: True)
