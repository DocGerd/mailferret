"""What the characters that cleaning removes could change in how CSS is read (T-04).

Each entry point takes main's parsed values (``cleaned``) and the uncleaned ones (``raw``) and
says what to withhold. Equal values withhold nothing. A difference is let through only where
main's reading cannot depend on it, as in a declaration ``css`` does not read or an attribute that
cannot hide text. An empty result means nothing to withhold; an error propagates and must never
be read as one.

The raw side is read ASCII-strictly: folding or splitting by Unicode would repeat the misreading.
"""

from __future__ import annotations

import enum
import re
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from dataclasses import dataclass, field
from typing import Final, NamedTuple

from mailferret.content.css import (
    _ALIASES,
    _ASCII_BLANKS,
    _COLOR_SCHEME,
    _COMMENT_MARK,
    _ESCAPE,
    _SCHEME_FEATURE,
    _SKIPPED,
    _STRUCTURE,
    _VARIABLE_PROPERTIES,
    Expired,
    Style,
    _declarations,
    _is_mask,
    _plain,
    _reading,
    _selector_key,
    _strip_comments,
    _unescape_match,
    evaluate,
    normalize,
    normalize_declaration,
    preprocess,
)
from mailferret.content.invisible import clean_text
from mailferret.limits import CHECK_INTERVAL, MAX_JUDGED_PIECES

Key = tuple[str, str]  # a selector, as ``Sheet`` keys it


class Target(enum.Enum):
    ELEMENT = enum.auto()
    SELECTORS = enum.auto()  # what ``keys`` match
    BLOCK = enum.auto()  # every selector inside a block, as ``keys``
    READERS = enum.auto()  # every element whose var() reads one of ``names``
    PART = enum.auto()


class Reason(enum.Enum):
    DECLARATION = enum.auto()
    CUSTOM_PROPERTY = enum.auto()
    SELECTOR = enum.auto()
    MEDIA = enum.auto()
    STYLE_MEDIA = enum.auto()
    CLASS_OR_ID = enum.auto()
    ATTRIBUTE = enum.auto()
    COLOUR_SCHEME = enum.auto()
    SPLIT = enum.auto()  # the sheet is, or may be, cut into other rules
    STATEMENT = enum.auto()  # a statement that differs may run into a rule
    BYTE_ORDER_MARK = enum.auto()  # the only difference is one at the start of a sheet
    MARKUP = enum.auto()  # another tag or attribute name
    UNPAIRED = enum.auto()
    UNPARSED = enum.auto()
    OVERSIZED = enum.auto()  # more blocks and pieces than L-105


@dataclass(frozen=True, slots=True)
class Withheld:
    target: Target
    reason: Reason
    keys: frozenset[Key] = frozenset()
    names: frozenset[str] = frozenset()  # custom properties, case kept


Verdicts = frozenset[Withheld]

# For a caller that cannot pair the elements of the two readings, or has no second one.
UNPAIRED: Final[Verdicts] = frozenset({Withheld(Target.PART, Reason.UNPAIRED)})
UNPARSED: Final[Verdicts] = frozenset({Withheld(Target.PART, Reason.UNPARSED)})
_OVERSIZED: Final[Verdicts] = frozenset({Withheld(Target.PART, Reason.OVERSIZED)})


class Element(NamedTuple):
    tag: str
    attributes: Mapping[str, str]
    text: str = ""  # read for ``<style>`` only


_EXEMPT_ATTRIBUTES: Final = frozenset({"alt", "href", "src", "title"})
_SCHEME_METAS: Final = ("color-scheme", "supported-color-schemes")
_MODELLED: Final = _VARIABLE_PROPERTIES | _ALIASES.keys() | {"all", "color-scheme"}
_CSS_BLANKS: Final = " \t\n"  # what ``preprocess`` leaves
_LOWER: Final = {code: code + 32 for code in range(ord("A"), ord("Z") + 1)}
# Every character from U+0080 up is part of an identifier.
_IDENT: Final = "[a-z_\\-\x80-\U0010ffff][a-z0-9_\\-\x80-\U0010ffff]*+"
_RAW_SELECTOR: Final = re.compile(f"({_IDENT})?(?:([.#])({_IDENT}))?")
_BYTE_ORDER_MARK: Final = chr(0xFEFF)
_NESTING: Final = re.compile(_SKIPPED + r"|[\[\](){}]", re.DOTALL)
_OPENING: Final = {")": "(", "]": "[", "}": "{"}
# An identifier as a browser reads one, escapes included.
_NAME_RUN: Final = re.compile(
    "(?:[A-Za-z0-9_\\-\x80-\U0010ffff]++|\\\\(?:[0-9a-fA-F]{1,6}[ \t\n]?|[^\n]))++"
)
# A browser reads the newline into the escape, where ``css`` ends a string at it.
_NEWLINE_ESCAPE: Final = re.compile(r"\\[0-9a-fA-F]{1,6}\n")
_BEFORE_URL: Final = " \t\n:,;()[]{}"  # after one of these, ``url(`` starts a token of its own
_AT_RULE: Final = re.compile(r"@-?[A-Za-z_]")
# Properties that take no name of the author's, unlike ``font`` and ``color-scheme``.
_CLOSED: Final = (_VARIABLE_PROPERTIES | _ALIASES.keys() | {"all"}) - {"font", "color-scheme"}
# A declaration with no string, function, block, escape or ``/`` in it.
_PLAIN_DECLARATION: Final = re.compile("[ \t\nA-Za-z0-9!#$%&*+,.:;=>?@^_`|~-]*+")
# Attributes a browser hides nothing by, unless a selector reads them.
_SELECTED_ONLY: Final = re.compile(
    "(?:data|aria)-[a-z0-9_.-]*+|(?:xml:)?lang|dir|role|align|valign|summary|scope|tabindex|xmlns"
)
_LINK_ONLY: Final = frozenset({"name", "rel", "target"})  # of ``<a>``
_SIZED: Final = frozenset(
    {"table", "thead", "tbody", "tfoot", "tr", "td", "th", "col", "colgroup", "img", "hr", "div"}
)
_NUMBERS: Final = frozenset(
    {"width", "height", "border", "cellpadding", "cellspacing", "hspace", "vspace"}
)
# What HTML reads as the same number whatever follows it.
_NUMBER: Final = re.compile(r"[ \t\n\f\r]*+[0-9]++(?:\.[0-9]*+)?+(?:%|px)?+")
_ATTRIBUTE_SELECTOR: Final = re.compile(r"\[[^\]]*+|:(?:lang|dir)\(")

# ``browser_sheet`` reads only these; a mark stands for a comment.
_PLAIN_WORD: Final = re.compile("[A-Za-z0-9_\\-\x80-\U0010ffff]++")
_PLAIN_STRING: Final = re.compile(r"\"[^\"\\\n]*+\"|'[^'\\\n]*+'")
_PLAIN_URL: Final = re.compile(
    r"\([ \t\n]*+(?:\"[^\"\\\n]*+\"|'[^'\\\n]*+'|[^\s\"'()\\\x00]*+)[ \t\n]*+\)"
)
_PLAIN_BLANKS: Final = re.compile("[ \t\n\x00]++")
_PLAIN_DELIMITERS: Final = frozenset("!#$%&*+,./:;=>?@^|~")
_LEAD: Final = re.compile(r"(?:[ \t\n\x00]|<!--|-->)*+")
# Only at the start, after ``}`` or after ``;`` can a top-level statement begin.
_MAY_BEGIN: Final = re.compile("(?:\\A|[};])(?:[ \t\n\x00]|<!--|-->)*+\ufeff")
# Type, class and id names, and descendants of them: a selector every browser accepts.
_NAME: Final = "[A-Za-z_][A-Za-z0-9_\\-]*+"
_COMPOUND: Final = f"[.#]?+{_NAME}(?:[.#]{_NAME})*+"
_FIRST_SELECTOR: Final = re.compile(
    f"\ufeff(?:[A-Za-z0-9_\\-]*+(?:[.#]{_NAME})*+|\x00*+[ \t\n][\x00 \t\n]*+{_COMPOUND})"
    f"(?:[ \t\n]++{_COMPOUND})*+[ \t\n]*+"
)
# With a pseudo-class, a list is read only where every browser accepts all of it.
_PSEUDO: Final = (
    "(?::(?ai:link|visited|hover|active|focus|root|first-child|last-child)"
    "(?![A-Za-z0-9_\\-\x80-\U0010ffff]))"
)
_SIMPLE: Final = f"(?:\\*|[.#]?{_NAME}|(?={_PSEUDO}))(?:[.#]{_NAME}|{_PSEUDO})*+"
_COMBINED: Final = f"(?:(?:[\x00 \t\n]*+[>+~][\x00 \t\n]*+|\x00*+[ \t\n][\x00 \t\n]*+){_SIMPLE})*+"
_FIRST_PSEUDO: Final = re.compile(
    f"\ufeff[A-Za-z0-9_\\-]*+(?:[.#]{_NAME})*+{_PSEUDO}++{_COMBINED}[\x00 \t\n]*+"
)
_SELECTOR: Final = f"[\x00 \t\n]*+{_SIMPLE}{_COMBINED}[\x00 \t\n]*+"
_SELECTOR_LIST: Final = re.compile(f"{_SELECTOR}(?:,{_SELECTOR})*+")
# A sheet's last statement, which has no block and so is no rule to a browser.
_BARE_CHARSET: Final = re.compile(
    "\ufeff@charset[\x00 \t\n]++(?:\"[^\"\\\\\n]*+\"|'[^'\\\\\n]*+')[\x00 \t\n]*+;?+[\x00 \t\n]*+"
)


class Rule(NamedTuple):
    """A top-level rule or statement of a sheet that differs."""

    start: int  # its extent in the sheet as given
    end: int
    keys: frozenset[Key]  # every selector key it names
    leading_mark: bool  # the only difference is one U+FEFF before anything else in it
    withheld: Verdicts  # what it alone withholds, under the reasons that hold without the mark


class SheetReport(NamedTuple):
    withheld: Verdicts
    rules: tuple[Rule, ...]  # empty when the two sheets are cut differently


class _Oversized(Exception):
    pass


class _Clock:
    __slots__ = ("_expired", "_turns")

    def __init__(self, expired: Callable[[], bool] | None) -> None:
        self._expired = expired
        self._turns = 0

    def tick(self) -> None:
        if self._expired is not None and self._turns % CHECK_INTERVAL == 0 and self._expired():
            raise Expired
        self._turns += 1


class _Findings:
    def __init__(self) -> None:
        self._found: dict[tuple[Target, Reason], tuple[set[Key], set[str]]] = {}

    def add(
        self, target: Target, reason: Reason, keys: Iterable[Key] = (), names: Iterable[str] = ()
    ) -> None:
        known = self._found.setdefault((target, reason), (set(), set()))
        known[0].update(keys)
        known[1].update(names)

    def __bool__(self) -> bool:
        return bool(self._found)

    def merge(self, other: _Findings) -> None:
        for (target, reason), (keys, names) in other._found.items():
            self.add(target, reason, keys, names)

    def verdicts(self, reason: Reason | None = None) -> Verdicts:
        return frozenset(
            Withheld(target, reason or own, frozenset(keys), frozenset(names))
            for (target, own), (keys, names) in self._found.items()
        )


def judge_names(
    cleaned_tag: str, cleaned_names: Sequence[str], raw_tag: str, raw_names: Sequence[str]
) -> Verdicts:
    """The whole part when two paired elements differ in their tag or attribute names."""
    if cleaned_tag == raw_tag and list(cleaned_names) == list(raw_names):
        return frozenset()
    return frozenset({Withheld(Target.PART, Reason.MARKUP)})


def unshared_names(
    cleaned_names: Sequence[str], raw_names: Sequence[str]
) -> tuple[list[str], list[str]]:
    """The attribute names only ``raw`` has, and those only ``cleaned`` has, each in order."""
    cleaned, raw = set(cleaned_names), set(raw_names)
    return (
        [name for name in raw_names if name not in cleaned],
        [name for name in cleaned_names if name not in raw],
    )


def judge_sheet(cleaned: str, raw: str, expired: Callable[[], bool] | None = None) -> SheetReport:
    """What the differences between a sheet as given (``raw``) and its cleaned copy withhold,
    in all and rule by rule. The ``media`` it came with is for ``judge_element``."""
    if cleaned == raw:
        return SheetReport(frozenset(), ())
    found = _Findings()
    try:
        rules = _judge_sheet(cleaned, raw, False, found, _Clock(expired))
    except _Oversized:
        return SheetReport(_OVERSIZED, ())
    only_mark = raw == _BYTE_ORDER_MARK + cleaned
    withheld = found.verdicts(Reason.BYTE_ORDER_MARK if only_mark else None)
    return SheetReport(withheld, tuple(rules))


def selector_keys(
    cleaned_css: str, raw_css: str, expired: Callable[[], bool] | None = None
) -> frozenset[Key] | None:
    """Every selector key either reading of a sheet names, for ``judge_element``; ``None`` past
    L-105, where the part is to be withheld."""
    clock = _Clock(expired)
    keys: set[Key] = set()
    for css, raw in ((cleaned_css, False), (raw_css, True)):
        try:
            pieces, delimiters, _, _ = _split(css, clock)
        except _Oversized:
            return None
        for piece, delimiter in zip(pieces, delimiters, strict=True):
            if delimiter == "{":
                keys.update(_raw_keys(piece, clock)[0] if raw else _main_keys(piece, clock))
    return frozenset(keys)


def judge_element(
    cleaned: Element,
    raw: Element,
    keys: Set[Key],
    expired: Callable[[], bool] | None = None,
) -> Verdicts:
    """What the differences between two paired elements withhold.

    ``keys`` are the ``selector_keys`` of all the part's sheets; an ``ELEMENT`` target is this
    element. ``expired`` is the L-13 deadline (``Expired``).
    """
    mismatch = judge_names(cleaned.tag, list(cleaned.attributes), raw.tag, list(raw.attributes))
    if mismatch:
        return mismatch
    try:
        return _judge_pair(cleaned, raw, keys, _Clock(expired))
    except _Oversized:
        return _OVERSIZED


def _judge_pair(cleaned: Element, raw: Element, keys: Set[Key], clock: _Clock) -> Verdicts:
    clock.tick()
    if cleaned.tag == "style":
        return _judge_style(cleaned, raw, clock)
    tag = cleaned.tag
    scheme_meta = (
        tag == "meta"
        and cleaned.attributes.get("name", "").strip().lower() in _SCHEME_METAS  # as main reads it
    )
    found = _Findings()
    for name, value in cleaned.attributes.items():
        clock.tick()
        other = raw.attributes[name]
        if value == other or name in _EXEMPT_ATTRIBUTES:
            continue
        if scheme_meta:
            found.add(Target.PART, Reason.COLOUR_SCHEME)
        elif name == "style":
            _judge_style_attribute(value, other, found, clock)
        elif name in ("class", "id"):
            if _matches_differ(tag, name, value, other, keys):
                found.add(Target.ELEMENT, Reason.CLASS_OR_ID)
        else:
            found.add(Target.PART if tag == "body" else Target.ELEMENT, Reason.ATTRIBUTE)
    return found.verdicts()


def _unsure(piece: str) -> bool:
    """Whether a browser may end a piece, or a construct in it, elsewhere than ``css`` cuts it.
    It is certainly cut alike only where every ``()``, ``[]`` and ``{}`` closes in order, no
    ``{}`` stands outside the others, ``url(`` is the whole name before its ``(``, no function
    name is escaped and no escape takes in a newline."""
    text = piece.replace(_COMMENT_MARK, " ")
    if _NEWLINE_ESCAPE.search(text):
        return True
    if "\\" in text:
        for run in _NAME_RUN.finditer(text):
            if "\\" in run.group() and text.startswith("(", run.end()):
                return True
    open_brackets: list[str] = []
    for match in _NESTING.finditer(text):
        symbol = match.group()
        if symbol in ("(", "[", "{"):
            if symbol == "{" and not open_brackets:
                return True  # a browser may end a rule at its ``}``
            open_brackets.append(symbol)
        elif symbol in _OPENING:
            if not open_brackets or open_brackets.pop() != _OPENING[symbol]:
                return True
        elif (
            len(symbol) > 2
            and symbol[0] not in "\"'"  # a ``url(``
            and match.start()
            and text[match.start() - 1] not in _BEFORE_URL
        ):
            return True
    return bool(open_brackets)


def _apart(
    old: list[str],
    new: list[str],
    old_written: list[str],
    new_written: list[str],
    clock: _Clock,
) -> set[int]:
    """The pieces that differ as written, from the first one a browser may cut otherwise on: from
    there it may read what ``css`` takes for a comment."""
    apart: set[int] = set()
    adrift = False
    for index, (first, second) in enumerate(zip(old, new, strict=True)):
        clock.tick()
        adrift = adrift or _unsure(first) or (first != second and _unsure(second))
        if adrift and old_written[index] != new_written[index]:
            apart.add(index)
    return apart


# --- what a browser ignores -------------------------------------------------------------------


def _is_cleaned(char: str) -> bool:
    """Whether cleaning removes ``char``, or stands a blank for what is none in CSS; U+FFFD is
    the NUL a browser reads."""
    return char == "\ufffd" or clean_text(char)[0] in ("", " ")


def _ignored(piece: str) -> bool:
    """Whether a browser certainly drops this declaration: a cleaned character is in the name of
    what is no custom property, or in a value that takes none but its own words."""
    text = piece.replace(_COMMENT_MARK, " ")
    cleaned = [char for char in set(text) if char not in _CSS_BLANKS and _is_cleaned(char)]
    if not cleaned:
        return False
    rest = text.translate(dict.fromkeys(map(ord, cleaned)))
    if _PLAIN_DECLARATION.fullmatch(rest) is None:
        return False
    if ":" not in rest:
        return False
    written = text.partition(":")[0].strip(_CSS_BLANKS)
    name = rest.partition(":")[0].strip()
    if written.translate(dict.fromkeys(map(ord, cleaned))) != written:
        return not written.startswith("--")  # no property's name holds one
    return name.translate(_LOWER) in _CLOSED


def attribute_selectors(sheets: Iterable[str]) -> str:
    """What the attribute selectors, ``:lang()`` and ``:dir()`` of ``sheets`` name, as a browser
    reads them."""
    return " ".join(
        match.group()
        for sheet in sheets
        for match in _ATTRIBUTE_SELECTOR.finditer(normalize(_strip_comments(sheet, " ")[0]))
    )


def reads_alike(tag: str, name: str, cleaned: str, raw: str, selected: str) -> bool:
    """Whether a browser hides no differently by ``raw``, the value as written, than by
    ``cleaned``: nothing in ``selected`` reads it, and it is one only selectors read, or a number
    with nothing but cleaned characters after it."""
    if name.rpartition(":")[2] in selected:
        return False
    if _SELECTED_ONLY.fullmatch(name) or (tag == "a" and name in _LINK_ONLY):
        return True
    return (
        tag in _SIZED
        and name in _NUMBERS
        and raw.startswith(cleaned)
        and _NUMBER.fullmatch(cleaned) is not None
        and all(map(_is_cleaned, raw[len(cleaned) :]))
    )


def browser_style(raw: str, expired: Callable[[], bool] | None = None) -> str:
    """A ``style`` attribute as given without the declarations a browser certainly drops, up to
    the first piece it may cut otherwise than ``css`` does."""
    try:
        pieces, written = _attribute_pieces(raw, _Clock(expired))
    except _Oversized:
        return raw  # the judge withholds it
    dropped = False
    for index, piece in enumerate(pieces):
        if _unsure(piece):
            break
        if _ignored(piece):
            written[index] = ""
            dropped = True
    return ";".join(written) if dropped else raw


def _without_ignored(css: str, clock: _Clock) -> str:
    """``css`` without the declarations of style rules that a browser certainly drops, up to the
    first piece it may cut otherwise than ``css`` does."""
    pieces, delimiters, _, written = _split(css, clock)
    sure = len(pieces)
    for index, piece in enumerate(pieces):
        clock.tick()
        if _unsure(piece):
            sure = index
            break
    dropped = False
    for block in _blocks(delimiters, clock)[0][1:]:
        clock.tick()
        # in an at-rule, what ends at ``;`` before a rule may belong to that rule's selector
        if "@" in pieces[block.prelude]:
            continue
        for index in block.pieces:
            clock.tick()
            if index < sure and _ignored(pieces[index]):
                written[index] = ""
                dropped = True
    return "".join(map("".join, zip(written, delimiters, strict=True))) if dropped else css


def browser_sheet(raw: str, expired: Callable[[], bool] | None = None) -> str | None:
    """A sheet as given without what a browser certainly ignores in it for a cleaned character:
    declarations, and, for a U+FEFF, which joins the next name, where one begins a top-level
    statement, that statement through its first block or the first selector of its list.

    ``None`` where L-105 is passed, the sheet is not plain up to the last U+FEFF that can begin a
    statement, or a statement of one has no block.
    """
    try:
        text = _without_ignored(raw, _Clock(expired))
    except _Oversized:
        return None
    return _without_marked(text, expired)


def _without_marked(raw: str, expired: Callable[[], bool] | None) -> str | None:
    if _BYTE_ORDER_MARK not in raw:
        return raw
    marked, unclosed = _strip_comments(raw, _COMMENT_MARK)
    if _MAY_BEGIN.search(marked) is None:
        return raw
    if unclosed:
        return None
    clock = _Clock(expired)
    last = marked.rfind(_BYTE_ORDER_MARK)
    kept: list[str] = []
    done = index = statements = 0  # ``done``: up to where ``marked`` is in ``kept`` or dropped
    while index <= last:
        statements += 1
        if statements > MAX_JUDGED_PIECES:
            return None
        lead = _LEAD.match(marked, index)
        assert lead is not None  # noqa: S101
        start = lead.end()
        found = _statement(marked, start, clock)
        if found is None:
            return None
        brace, end = found
        if marked.startswith(_BYTE_ORDER_MARK, start):
            if brace is None:
                if _BARE_CHARSET.fullmatch(marked, start) is None:
                    return None
                kept.append(marked[done:index])
                done = len(marked)
                break
            prelude = marked[start:brace]
            kept.append(marked[done:index])
            # an at-rule name after the mark: a ``,`` may be inside it, and all of it goes; with
            # a ``*`` right after the mark the list is none to a browser, so all of it goes too
            if (
                "," in prelude
                and not prelude[1:].lstrip(" \t\n\x00").startswith("@")
                and not prelude.startswith("*", 1)
            ):
                first, _, others = prelude.partition(",")
                if _FIRST_SELECTOR.fullmatch(first) is None and (
                    _FIRST_PSEUDO.fullmatch(first) is None
                    or _SELECTOR_LIST.fullmatch(others) is None
                ):
                    return None
                kept += (others, marked[brace:end])
            done = end
        index = end
    if not done:
        return raw
    kept.append(marked[done:])
    return "".join(kept).replace(_COMMENT_MARK, "/**/")


def _statement(text: str, index: int, clock: _Clock) -> tuple[int | None, int] | None:
    """The top-level statement at ``index``: where its first ``{`` is, if it has one, and where it
    ends, as CSS Syntax reads plain text; ``None`` for any other text. Only an at-rule ends at
    ``;``."""
    at_rule = text.startswith("@", index)
    opened: list[str] = []
    brace = None
    while index < len(text):
        clock.tick()
        char = text[index]
        if at_rule and char == ";" and not opened:
            return None, index + 1
        if word := _PLAIN_WORD.match(text, index):
            name, begin, index = word.group().lower(), index, word.end()
            if name.endswith("url") and text.startswith("(", index):
                # any other such name opens a block, and so may a hash or an at-keyword
                if name != "url" or (begin and text[begin - 1] in "#@"):
                    return None
                url = _PLAIN_URL.match(text, index)
                if url is None:
                    return None
                index = url.end()
        elif token := _PLAIN_STRING.match(text, index) or _PLAIN_BLANKS.match(text, index):
            index = token.end()
        elif char in "([" or (char == "{" and (not opened or opened[-1] == "{")):
            if char == "{" and brace is None:
                brace = index
            opened.append(char)
            index += 1
        elif char in _OPENING:
            if not opened or opened.pop() != _OPENING[char]:
                return None
            index += 1
            if char == "}" and not opened:
                return brace, index
        elif char in _PLAIN_DELIMITERS:
            index += 1
        else:
            return None
    return None if opened else (None, index)


# --- attributes -------------------------------------------------------------------------------


def _matches_differ(tag: str, name: str, cleaned: str, raw: str, keys: Set[Key]) -> bool:
    """Whether main's ``class`` or ``id`` and the raw one are matched by different selectors."""
    if name == "class":
        kinds = ("c", "tc", ".")
        main = [value.lower() for value in cleaned.split()]
        browser = [value.translate(_LOWER) for value in _ASCII_BLANKS.split(raw)]
    else:
        kinds = ("i", "ti", "#")
        main, browser = [cleaned.lower()], [raw.translate(_LOWER)]
    alone, tagged, joint = kinds

    def matched(values: list[str]) -> set[Key]:
        return {
            key
            for value in values
            if value
            for key in ((alone, value), (tagged, f"{tag}{joint}{value}"))
            if key in keys
        }

    return matched(main) != matched(browser)


def _blanked(pieces: list[str]) -> list[str]:
    """``pieces`` with every newline a space, where no string or escape can tell the two apart:
    a form feed is a newline to a browser and a space once cleaned."""
    return [
        piece if '"' in piece or "'" in piece or "\\" in piece else piece.replace("\n", " ")
        for piece in pieces
    ]


def _attribute_pieces(style: str, clock: _Clock) -> tuple[list[str], list[str]]:
    """The declarations of a ``style`` attribute, cut as ``css`` cuts them, with comments as marks
    and as written."""
    text = preprocess(style)
    marked, comments = _marked(text)
    pieces: list[str] = []
    written: list[str] = []
    depth = start = 0
    for match in _STRUCTURE.finditer(marked.replace(_COMMENT_MARK, " ")):
        clock.tick()
        symbol = match.group()
        if symbol == "(":
            depth += 1
        elif symbol == ")":
            depth = max(depth - 1, 0)
        elif symbol == ";" and depth == 0:
            if len(pieces) + 1 >= MAX_JUDGED_PIECES:  # one more follows the last ``;``
                raise _Oversized
            pieces.append(marked[start : match.start()])
            written.append(text[comments(start) : comments(match.start())])
            start = match.end()
    pieces.append(marked[start:])
    written.append(text[comments(start) :])
    return pieces, written


def _judge_style_attribute(cleaned: str, raw: str, found: _Findings, clock: _Clock) -> None:
    if cleaned == raw:
        return
    old, old_written = _attribute_pieces(cleaned, clock)
    new, new_written = _attribute_pieces(raw, clock)
    old, new = _blanked(old), _blanked(new)
    apart: set[int] = set()
    if len(old) == len(new):
        pairs = list(zip(old, new, strict=True))
        apart = _apart(old, new, old_written, new_written, clock)
    else:  # cut differently: every declaration of either side is in doubt
        found.add(Target.ELEMENT, Reason.DECLARATION)
        pairs = [(piece, "") for piece in old] + [("", piece) for piece in new]
    if apart:
        found.add(Target.ELEMENT, Reason.DECLARATION)
    for first, second in pairs:
        clock.tick()
        if first != second and _judge_declaration(first, second, found):
            found.add(Target.ELEMENT, Reason.DECLARATION)


# --- declarations ------------------------------------------------------------------------------


def _modelled(name: str) -> bool:
    return name in _MODELLED or _is_mask(name)


def _judge_declaration(cleaned: str, raw: str, found: _Findings) -> bool:
    """Record what two unequal declarations change beyond the one that declares them, and return
    whether they change that one too."""
    old_name, old_colon, _ = cleaned.replace(_COMMENT_MARK, " ").partition(":")
    new_name, new_colon, _ = raw.replace(_COMMENT_MARK, " ").partition(":")
    own = False
    customs: set[str] = set()
    scheme = _COLOR_SCHEME.search(normalize(cleaned.replace(_COMMENT_MARK, " "))) is not None
    if old_colon:
        name = normalize_declaration(old_name)
        if name.startswith("--"):
            customs.add(name)
        else:
            own = _modelled(name)
        scheme = scheme or name == "color-scheme"
    if new_colon:
        written = new_name.strip(_CSS_BLANKS)
        decoded = _ESCAPE.sub(_unescape_match, written)
        if decoded.startswith("--"):
            customs.add(decoded)
        else:
            own = own or not _plain(written) or _modelled(written.translate(_LOWER))
        scheme = scheme or decoded.translate(_LOWER) == "color-scheme"
    if customs:
        found.add(Target.READERS, Reason.CUSTOM_PROPERTY, names=customs)
    if scheme:
        found.add(Target.PART, Reason.COLOUR_SCHEME)
    return own


# --- selectors ---------------------------------------------------------------------------------


def _main_keys(prelude: str, clock: _Clock) -> set[Key]:
    """The keys ``Sheet`` files a rule under."""
    keys: set[Key] = set()
    for selector in prelude.replace(_COMMENT_MARK, " ").split(","):
        clock.tick()
        key = _selector_key(normalize(selector))
        if key is not None:
            keys.add(key)
    return keys


def _key(tag: str, kind: str, name: str) -> Key:
    if not kind:
        return ("t", tag)
    if kind == "#":
        return ("ti", f"{tag}#{name}") if tag else ("i", name)
    return ("tc", f"{tag}.{name}") if tag else ("c", name)


def _raw_keys(prelude: str, clock: _Clock) -> tuple[set[Key], bool]:
    """The keys of the selectors as written (a comment joins what is around it), and whether one
    has a name that main, which splits at Unicode blanks, cannot hold."""
    keys: set[Key] = set()
    lost = False
    for selector in prelude.replace(_COMMENT_MARK, "").split(","):
        clock.tick()
        text = _ESCAPE.sub(_unescape_match, selector.strip(_CSS_BLANKS)).translate(_LOWER)
        match = _RAW_SELECTOR.fullmatch(text)
        if match is None or not text:
            continue
        tag, kind, name = (group or "" for group in match.groups())
        lost = lost or any(char.isspace() for char in tag + name)
        # also as main lower-cases an element's classes, so that the key can meet them
        keys.update((_key(tag, kind, name), _key(tag.lower(), kind, name.lower())))
    return keys, lost


# --- style sheets ------------------------------------------------------------------------------


def _shrunk(
    text: str, spans: Iterable[tuple[int, int]], filler: str
) -> tuple[str, Callable[[int], int]]:
    """``text`` with one ``filler`` for each of ``spans``, and where a position of that was."""
    parts: list[str] = []
    after, gone = [0], [0]
    last = length = 0
    for begin, end in spans:
        parts += (text[last:begin], filler)
        length += begin - last + len(filler)
        after.append(length)
        gone.append(gone[-1] + end - begin - len(filler))
        last = end
    parts.append(text[last:])
    return "".join(parts), lambda at: at + gone[bisect_right(after, at) - 1]


def _occurrences(text: str, needle: str) -> Iterator[tuple[int, int]]:
    return (match.span() for match in re.finditer(re.escape(needle), text))


def _comments(text: str, marked: str) -> Iterator[tuple[int, int]]:
    """Where the comments were that are marks in ``marked``."""
    position = 0
    for part in marked.split(_COMMENT_MARK)[:-1]:
        position += len(part)
        closed = text.find("*/", position + 2)
        end = len(text) if closed < 0 else closed + 2
        yield position, end
        position = end


def _marked(text: str) -> tuple[str, Callable[[int], int]]:
    """``text`` with a mark for each comment, and where a position of that was."""
    stripped, _ = _strip_comments(text, _COMMENT_MARK)
    return _shrunk(text, _comments(text, stripped), _COMMENT_MARK)


def _split(css: str, clock: _Clock) -> tuple[list[str], list[str], list[int], list[str]]:
    """The pieces of a sheet, the delimiter after each (``""`` after the last), where in ``css``
    each ends with it, and each as written. They are cut as ``parse_stylesheet`` cuts them;
    comments are marks in the pieces."""
    text, lines = _shrunk(css, _occurrences(css, "\r\n"), "\n")
    text = preprocess(text.replace("\r", "\n"))  # a CR left over makes no new CRLF
    marked, comments = _marked(text)
    marked, opened = _shrunk(marked, _occurrences(marked, "<!--"), " ")
    marked, closed = _shrunk(marked, _occurrences(marked, "-->"), " ")
    pieces: list[str] = []
    delimiters: list[str] = []
    ends: list[int] = []
    written: list[str] = []
    parens = start = after = 0  # ``after``: where in ``text`` the piece starts
    size = 1  # blocks and pieces; one piece follows the last delimiter
    for match in _STRUCTURE.finditer(marked.replace(_COMMENT_MARK, " ")):
        clock.tick()
        symbol = match.group()
        if symbol == "(":
            parens += 1
        elif symbol == ")":
            parens = max(parens - 1, 0)
        elif parens == 0 and symbol in ("{", "}", ";"):
            size += 2 if symbol == "{" else 1
            if size > MAX_JUDGED_PIECES:
                raise _Oversized
            pieces.append(marked[start : match.start()])
            delimiters.append(symbol)
            at = comments(opened(closed(match.start())))
            ends.append(lines(at) + 1)
            written.append(text[after:at])
            after = at + 1
            start = match.end()
    pieces.append(marked[start:])
    delimiters.append("")
    ends.append(len(css))
    written.append(text[after:])
    return pieces, delimiters, ends, written


@dataclass(slots=True)
class _Block:
    parent: _Block | None
    prelude: int  # its piece
    pieces: list[int] = field(default_factory=list)  # its declarations
    nested: bool = False
    last_rule: int = -1  # the prelude of the last block directly inside
    schemed: bool = False  # names prefers-color-scheme inside
    colours: bool = False  # declares color-scheme inside
    inside: Reason | None = None  # why every selector inside is withheld
    style_rule: bool = False  # not certainly an at-rule, so its prelude selects
    withholds: frozenset[Reason] = frozenset()  # the empty set is shared: one per block costs
    below: frozenset[Reason] = frozenset()  # what the blocks inside it withhold


@dataclass(slots=True)
class _Statement:
    first: int  # its pieces
    last: int
    blocks: list[_Block] = field(default_factory=list)  # none: it opens no block


def _blocks(delimiters: list[str], clock: _Clock) -> tuple[list[_Block], list[_Statement]]:
    """The sheet as a block and those in it, in order of opening, and its top-level statements."""
    root = _Block(None, -1)
    blocks, stack = [root], [root]
    statements: list[_Statement] = []
    for index, delimiter in enumerate(delimiters):
        clock.tick()
        if delimiter == "{":
            stack[-1].nested = True
            stack[-1].last_rule = index
            block = _Block(stack[-1], index)
            if len(stack) == 1:
                statements.append(_Statement(index, len(delimiters) - 1))
            statements[-1].blocks.append(block)
            blocks.append(block)
            stack.append(block)
        elif len(stack) > 1:
            stack[-1].pieces.append(index)
            if delimiter == "}":
                stack.pop()
                if len(stack) == 1:
                    statements[-1].last = index
        elif delimiter:
            statements.append(_Statement(index, index))
    return blocks, statements


def _has_effect(block: _Block, pieces: list[str]) -> bool:
    """Whether main files the rule: it declares something, or holds a block."""
    if block.nested:
        return True
    body = ";".join(pieces[index] for index in block.pieces)
    return evaluate(_declarations(body)[0]) != Style()


def _leading_mark(old: list[str], new: list[str], statement: _Statement) -> bool:
    head = new[statement.first]
    at = len(head) - len(head.lstrip(_CSS_BLANKS + _COMMENT_MARK))
    rest = slice(statement.first + 1, statement.last + 1)
    return (
        head[at : at + 1] == _BYTE_ORDER_MARK
        and head[:at] + head[at + 1 :] == old[statement.first]
        and old[rest] == new[rest]
    )


def _runs_on(written: str, delimiter: str) -> bool:
    """Whether a browser may read a statement as the start of the rule that follows it: only an
    at-rule ends at ``;``, and only ``@`` before a plain name is certainly one."""
    text = written.replace(_COMMENT_MARK, " ").strip(_CSS_BLANKS)
    return not (delimiter == ";" and _AT_RULE.match(text))


def _judge_statement(
    statement: _Statement,
    old: list[str],
    new: list[str],
    delimiters: list[str],
    apart: Set[int],
    found: _Findings,
    clock: _Clock,
) -> None:
    for index in range(statement.first, statement.last + 1):
        clock.tick()
        if index in apart:
            found.add(Target.PART, Reason.SPLIT)  # it may swallow the rules that follow
    for block in statement.blocks:
        clock.tick()
        _judge_block(block, old, new, found, clock)
    # inner before outer: what is nested in a style rule may apply to what that rule selects
    for block in reversed(statement.blocks):
        clock.tick()
        assert block.parent is not None  # noqa: S101
        if block.below and block.style_rule:
            targets = [(Target.SELECTORS, reason) for reason in block.below]
            _withhold_rule(old[block.prelude], new[block.prelude], targets, found, clock)
        if block.below or block.withholds:
            block.parent.below |= block.below | block.withholds
    index = statement.first
    # main drops a statement, whatever it says
    loose = not statement.blocks and old[index] != new[index]
    if loose and _runs_on(new[index], delimiters[index]):
        found.add(Target.PART, Reason.STATEMENT)


def _statement_keys(
    statement: _Statement, old: list[str], new: list[str], clock: _Clock
) -> frozenset[Key]:
    keys: set[Key] = set()
    for block in statement.blocks:
        keys.update(_main_keys(old[block.prelude], clock))
        keys.update(_raw_keys(new[block.prelude], clock)[0])
    return frozenset(keys)


def _judge_sheet(
    cleaned: str, raw: str, media_differs: bool, found: _Findings, clock: _Clock
) -> list[Rule]:
    old, delimiters, _, old_written = _split(cleaned, clock)
    new, raw_delimiters, ends, new_written = _split(raw, clock)
    if delimiters != raw_delimiters:
        found.add(Target.PART, Reason.SPLIT)
        return []
    old, new = _blanked(old), _blanked(new)
    blocks, statements = _blocks(delimiters, clock)
    read: list[str] = []
    for piece in old:
        clock.tick()
        read.append(normalize(piece.replace(_COMMENT_MARK, " ")))
    for block in reversed(blocks):
        clock.tick()
        block.schemed = block.schemed or any(_SCHEME_FEATURE in read[i] for i in block.pieces)
        block.colours = block.colours or any(_COLOR_SCHEME.search(read[i]) for i in block.pieces)
        if block.parent is not None:
            prelude = read[block.prelude]
            block.parent.schemed |= block.schemed or _SCHEME_FEATURE in prelude
            block.parent.colours |= block.colours or _COLOR_SCHEME.search(prelude) is not None
    if media_differs:
        blocks[0].inside = Reason.STYLE_MEDIA
        if any(_COLOR_SCHEME.search(piece) for piece in read):  # main admits it from anywhere
            found.add(Target.PART, Reason.COLOUR_SCHEME)
    apart = _apart(old, new, old_written, new_written, clock)
    if apart:  # what follows the last delimiter is in no statement
        found.add(Target.PART, Reason.SPLIT)
    rules: list[Rule] = []
    for statement in statements:
        own = _Findings()
        _judge_statement(statement, old, new, delimiters, apart, own, clock)
        found.merge(own)
        whole = slice(statement.first, statement.last + 1)
        if old[whole] != new[whole] or own:
            rules.append(
                Rule(
                    ends[statement.first - 1] if statement.first else 0,
                    ends[statement.last],
                    _statement_keys(statement, old, new, clock),
                    _leading_mark(old, new, statement),
                    own.verdicts(),
                )
            )
    return rules


def _judge_block(
    block: _Block, old: list[str], new: list[str], found: _Findings, clock: _Clock
) -> None:
    """One block, after the one around it."""
    assert block.parent is not None  # noqa: S101
    prelude, written = old[block.prelude], new[block.prelude]
    text = prelude.replace(_COMMENT_MARK, " ").strip()
    raw_text = written.replace(_COMMENT_MARK, " ").strip(_CSS_BLANKS)
    # as main tells them apart, and as the raw side does: a comment can make them disagree
    at_rule, raw_at_rule = text.startswith("@"), raw_text.startswith("@")
    differs = prelude != written
    block.inside = block.parent.inside
    if differs:
        if block.colours or _COLOR_SCHEME.search(normalize(text)):
            found.add(Target.PART, Reason.COLOUR_SCHEME)
        if at_rule or raw_at_rule:
            body = _SCHEME_FEATURE if block.schemed else ""
            named = _SCHEME_FEATURE in _ESCAPE.sub(_unescape_match, raw_text).translate(_LOWER)
            # main reads the block, or a browser names a scheme, or only a browser sees one
            if named or not at_rule or _reading(text, body) is not None:
                block.inside = block.inside or Reason.MEDIA
    own = False
    for index in block.pieces:
        clock.tick()
        if old[index] == new[index]:
            continue
        own = _judge_declaration(old[index], new[index], found) or own
        # in an at-rule, what ends before a rule may be a statement and not a declaration
        if (at_rule or raw_at_rule) and index < block.last_rule and _runs_on(new[index], ";"):
            found.add(Target.PART, Reason.STATEMENT)
    block.style_rule = not (at_rule and raw_at_rule)
    effect = (differs or block.inside is not None) and _has_effect(block, old)
    targets: list[tuple[Target, Reason]] = []
    if own:
        targets.append((Target.SELECTORS, Reason.DECLARATION))
    if differs and effect and block.style_rule:
        targets.append((Target.SELECTORS, Reason.SELECTOR))
    if block.inside is not None and effect:
        targets.append((Target.BLOCK, block.inside))
    if targets:
        block.withholds = frozenset(reason for _, reason in targets)
    if differs:  # what a style rule around it applies may change with it
        block.withholds |= {Reason.SELECTOR if block.style_rule else Reason.MEDIA}
    if targets and block.style_rule:
        _withhold_rule(prelude, written, targets, found, clock)


def _withhold_rule(
    prelude: str,
    written: str,
    targets: Iterable[tuple[Target, Reason]],
    found: _Findings,
    clock: _Clock,
) -> None:
    """Withhold what a style rule selects, in either reading of its prelude."""
    keys = _main_keys(prelude, clock)
    lost = False
    if prelude != written:
        written_keys, lost = _raw_keys(written, clock)
        keys |= written_keys
    for target, reason in targets:
        if lost:
            found.add(Target.PART, reason)
        elif keys:
            found.add(target, reason, keys=keys)


def _judge_style(cleaned: Element, raw: Element, clock: _Clock) -> Verdicts:
    found = _Findings()
    media_differs = other_differs = False
    for name, value in cleaned.attributes.items():
        clock.tick()
        if value == raw.attributes[name] or name in _EXEMPT_ATTRIBUTES:
            continue
        if name == "media":
            media_differs = True
        else:
            other_differs = True
            found.add(Target.PART, Reason.ATTRIBUTE)
    if media_differs or cleaned.text != raw.text:
        _judge_sheet(cleaned.text, raw.text, media_differs, found, clock)
    only_mark = not (media_differs or other_differs) and raw.text == _BYTE_ORDER_MARK + cleaned.text
    return found.verdicts(Reason.BYTE_ORDER_MARK if only_mark else None)
