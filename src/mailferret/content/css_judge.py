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
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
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
)
from mailferret.limits import CHECK_INTERVAL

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
    SHEET = enum.auto()  # cut into other rules, or differing outside them
    BYTE_ORDER_MARK = enum.auto()  # the only difference is one at the start of a sheet
    MARKUP = enum.auto()  # another tag or attribute name
    UNPAIRED = enum.auto()
    UNPARSED = enum.auto()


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
_NESTING: Final = re.compile(_SKIPPED + r"|[\[\]()]", re.DOTALL)
_OPENING: Final = {")": "(", "]": "["}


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


def selector_keys(
    cleaned_css: str, raw_css: str, expired: Callable[[], bool] | None = None
) -> frozenset[Key]:
    """Every selector key either reading of a sheet names, for ``judge_element``."""
    clock = _Clock(expired)
    keys: set[Key] = set()
    for css, raw in ((cleaned_css, False), (raw_css, True)):
        for piece, delimiter in zip(*_split(css, clock), strict=True):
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
    clock = _Clock(expired)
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
    """Whether a browser may end a piece elsewhere than ``css`` cuts it, which counts no ``[`` and
    takes the end of a longer name, as in ``\u200burl(``, for ``url(``."""
    text = piece.replace(_COMMENT_MARK, " ")
    open_brackets: list[str] = []
    for match in _NESTING.finditer(text):
        token = match.group()
        if token in ("(", "["):
            open_brackets.append(token)
        elif token in _OPENING:
            if not open_brackets or open_brackets.pop() != _OPENING[token]:
                return True
        else:  # what is left: an escape, a string or a ``url(``
            url = len(token) > 2 and token[0] not in "\"'"
            if url and match.start() and text[match.start() - 1] >= "\x80":
                return True
    return bool(open_brackets)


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


def _attribute_pieces(style: str, clock: _Clock) -> list[str]:
    """The declarations of a ``style`` attribute, cut as ``css`` cuts them; comments are marks."""
    marked, _ = _strip_comments(style, _COMMENT_MARK)
    pieces: list[str] = []
    depth = start = 0
    for match in _STRUCTURE.finditer(marked.replace(_COMMENT_MARK, " ")):
        clock.tick()
        symbol = match.group()
        if symbol == "(":
            depth += 1
        elif symbol == ")":
            depth = max(depth - 1, 0)
        elif symbol == ";" and depth == 0:
            pieces.append(marked[start : match.start()])
            start = match.end()
    pieces.append(marked[start:])
    return pieces


def _judge_style_attribute(cleaned: str, raw: str, found: _Findings, clock: _Clock) -> None:
    if cleaned == raw:
        return
    old, new = _attribute_pieces(cleaned, clock), _attribute_pieces(raw, clock)
    if len(old) == len(new):
        pairs = list(zip(old, new, strict=True))
    else:  # cut differently: every declaration of either side is in doubt
        found.add(Target.ELEMENT, Reason.DECLARATION)
        pairs = [(piece, "") for piece in old] + [("", piece) for piece in new]
    for first, second in pairs:
        clock.tick()
        if first == second:
            continue
        if _judge_declaration(first, second, found) or _unsure(first) or _unsure(second):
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


def _split(css: str, clock: _Clock) -> tuple[list[str], list[str]]:
    """The pieces of a sheet and the delimiter after each (``""`` after the last), cut as
    ``parse_stylesheet`` cuts them; comments are marks."""
    marked, _ = _strip_comments(css, _COMMENT_MARK)
    marked = marked.replace("<!--", " ").replace("-->", " ")
    pieces: list[str] = []
    delimiters: list[str] = []
    parens = start = 0
    for match in _STRUCTURE.finditer(marked.replace(_COMMENT_MARK, " ")):
        clock.tick()
        symbol = match.group()
        if symbol == "(":
            parens += 1
        elif symbol == ")":
            parens = max(parens - 1, 0)
        elif parens == 0 and symbol in ("{", "}", ";"):
            pieces.append(marked[start : match.start()])
            delimiters.append(symbol)
            start = match.end()
    pieces.append(marked[start:])
    delimiters.append("")
    return pieces, delimiters


@dataclass(slots=True)
class _Block:
    parent: _Block | None
    prelude: int  # its piece
    pieces: list[int] = field(default_factory=list)  # its declarations
    nested: bool = False
    schemed: bool = False  # names prefers-color-scheme inside
    colours: bool = False  # declares color-scheme inside
    inside: Reason | None = None  # why every selector inside is withheld


def _blocks(delimiters: list[str], clock: _Clock) -> tuple[list[_Block], list[int]]:
    """The sheet as a block and those in it, in order of opening, and the pieces that end outside
    any block."""
    root = _Block(None, -1)
    blocks, stack, loose = [root], [root], []
    for index, delimiter in enumerate(delimiters):
        clock.tick()
        if delimiter == "{":
            stack[-1].nested = True
            block = _Block(stack[-1], index)
            blocks.append(block)
            stack.append(block)
        elif len(stack) > 1:
            stack[-1].pieces.append(index)
            if delimiter == "}":
                stack.pop()
        elif delimiter:
            loose.append(index)
    return blocks, loose


def _has_effect(block: _Block, pieces: list[str]) -> bool:
    """Whether main files the rule: it declares something, or holds a block."""
    if block.nested:
        return True
    body = ";".join(pieces[index] for index in block.pieces)
    return evaluate(_declarations(body)[0]) != Style()


def _judge_sheet(
    cleaned: str, raw: str, media_differs: bool, found: _Findings, clock: _Clock
) -> None:
    old, delimiters = _split(cleaned, clock)
    new, raw_delimiters = _split(raw, clock)
    if delimiters != raw_delimiters:
        found.add(Target.PART, Reason.SHEET)
        return
    for first, second in zip(old, new, strict=True):
        clock.tick()
        if first != second and (_unsure(first) or _unsure(second)):
            found.add(Target.PART, Reason.SHEET)  # it may swallow the rules that follow
    blocks, loose = _blocks(delimiters, clock)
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
    for index in loose:
        clock.tick()
        if old[index] == new[index]:
            continue
        # main drops a statement; a browser ends only an at-rule at ``;`` out here, and runs
        # anything else into the rule that follows.
        written = new[index].replace(_COMMENT_MARK, " ").strip(_CSS_BLANKS)
        if not (delimiters[index] == ";" and written.startswith("@")):
            found.add(Target.PART, Reason.SHEET)
    root = blocks[0]
    if media_differs:
        root.inside = Reason.STYLE_MEDIA
        if any(_COLOR_SCHEME.search(piece) for piece in read):  # main admits it from anywhere
            found.add(Target.PART, Reason.COLOUR_SCHEME)
    for block in blocks[1:]:
        clock.tick()
        _judge_block(block, old, new, found, clock)


def _judge_block(
    block: _Block, old: list[str], new: list[str], found: _Findings, clock: _Clock
) -> None:
    """One block, after the one around it."""
    assert block.parent is not None  # noqa: S101
    prelude, written = old[block.prelude], new[block.prelude]
    text = prelude.replace(_COMMENT_MARK, " ").strip()
    at_rule = text.startswith("@")  # as main tells them apart
    differs = prelude != written
    block.inside = block.parent.inside
    if differs:
        if block.colours or _COLOR_SCHEME.search(normalize(text)):
            found.add(Target.PART, Reason.COLOUR_SCHEME)
        body = _SCHEME_FEATURE if block.schemed else ""
        if at_rule and _reading(text, body) is not None:  # main reads the block
            block.inside = block.inside or Reason.MEDIA
    own = False
    for index in block.pieces:
        clock.tick()
        if old[index] != new[index]:
            own = _judge_declaration(old[index], new[index], found) or own
    if at_rule:
        return
    effect = (differs or block.inside is not None) and _has_effect(block, old)
    selector = differs and effect
    inside = block.inside if effect else None
    if not (own or selector or inside):
        return
    keys = _main_keys(prelude, clock)
    lost = False
    if differs:
        written_keys, lost = _raw_keys(written, clock)
        keys |= written_keys
    reasons = [
        (Target.SELECTORS, Reason.DECLARATION if own else None),
        (Target.SELECTORS, Reason.SELECTOR if selector else None),
        (Target.BLOCK, inside),
    ]
    for target, reason in reasons:
        if reason is None:
            continue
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
