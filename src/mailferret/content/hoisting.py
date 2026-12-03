"""Elements libxml2 closes where an HTML5 parser keeps what follows inside them (#245).

Pure: no I/O, no network. libxml2 ends an open ``<a>`` when a ``<table>`` starts, and ``<b>`` when
a ``<p>`` starts; the tree then looks as if the element had its end tag. The two cannot be told
apart from the tree, so the source is tokenised alongside it: ``early_closes`` replays libxml2's
open-element stack over the start and end tags and names, for each start tag, the open elements
libxml2 closed that a browser keeps open. The replay is trusted only after it is checked against
the tree: every element's name and attributes, every parent and all character data must be what
the scan read. Anything else (a mismatch, an unmodelled construct, another libxml2, a limit) gives
None, and the caller falls back to reading every adjacent pair as an early close.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import cache
from html import unescape
from typing import Any, Final

from lxml import etree

from mailferret.content.css import Expired
from mailferret.limits import CHECK_INTERVAL


def _names(text: str) -> frozenset[str]:
    return frozenset(text.split())


HEADINGS: Final = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
TABLE_PARTS: Final = frozenset(
    {"caption", "col", "colgroup", "tbody", "td", "tfoot", "th", "thead", "tr"}
)
CLOSE_P: Final = frozenset(
    {
        *HEADINGS,
        "address",
        "article",
        "aside",
        "blockquote",
        "center",
        "dd",
        "details",
        "dialog",
        "dir",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "header",
        "hgroup",
        "hr",
        "li",
        "listing",
        "main",
        "menu",
        "nav",
        "ol",
        "p",
        "plaintext",
        "pre",
        "section",
        "summary",
        "table",  # in quirks mode a table nests in the paragraph; tracked in #14
        "ul",
        "xmp",
    }
)
# libxml2 closes an open element when one of these starts. A pair is benign where HTML5 closes it
# too; any other pair that the running libxml2 closes is a hoisting.
BENIGN_CLOSE: Final = {
    "p": CLOSE_P,
    "li": frozenset({"li"}),
    "dd": frozenset({"dd", "dt"}),
    "dt": frozenset({"dd", "dt"}),
    "option": frozenset({"option", "optgroup"}),
    "optgroup": frozenset({"optgroup"}),
    "a": frozenset({"a"}),
    **dict.fromkeys(HEADINGS, HEADINGS),
    **dict.fromkeys(TABLE_PARTS, TABLE_PARTS),
}
# HTML5 keeps these in a list of active formatting elements and opens a copy of each that was
# closed without its end tag at the next text or inline start tag; libxml2 does not.
FORMATTING: Final = _names("a b big code em font i nobr s small strike strong tt u")
# Closing one of these empties that list back to the point they opened it.
MARKERS: Final = _names("applet caption marquee object td template th")
# The tags worth asking libxml2 about; a name outside it is never closed or closing.
KNOWN_TAGS: Final = _names(
    """a abbr acronym address article aside audio b bdi bdo big blink blockquote button caption
    center cite code col colgroup data datalist dd del details dfn dialog dir div dl dt em
    fieldset figcaption figure font footer form h1 h2 h3 h4 h5 h6 header hgroup hr i ins kbd
    label legend li listing main mark marquee menu meter nav nobr noscript ol optgroup option
    output p pre progress q rp rt ruby s samp section select small span strike strong sub summary
    sup table tbody td textarea tfoot th thead time tr tt u ul var video xmp applet area base
    basefont br canvas embed frame frameset iframe img input isindex link map menuitem meta
    noembed noframes object param picture script slot source style template title track wbr svg
    math"""
)
VOID: Final = _names(
    """area base basefont br col embed frame hr img input isindex link meta param source track
    wbr"""
)
# Holding no children in any parser: raw text and void elements.
CHILDLESS: Final = VOID | _names("script style title textarea xmp iframe noembed noframes")
PROBE_CONTEXT: Final = {
    "td": "<table><tbody><tr>",
    "th": "<table><tbody><tr>",
    "tr": "<table><tbody>",
    **dict.fromkeys(("caption", "colgroup", "tbody", "tfoot", "thead"), "<table>"),
}
# An end tag does not close elements of a higher priority that are open inside its element.
END_PRIORITY: Final = {
    "div": 150,
    "td": 160,
    "th": 160,
    "tr": 170,
    "thead": 180,
    "tbody": 180,
    "tfoot": 180,
    "table": 190,
    "head": 200,
    "body": 200,
    "html": 220,
}
TRANSPARENT: Final = frozenset({"html", "head", "body"})  # libxml2 merges repeats and implies them
MAX_EVENTS: Final = 400_000
MAX_DEPTH: Final = 512
WORK_FACTOR: Final = 32  # stack steps per tag, beyond which the replay gives up
LIBXML2_MODELLED: Final = (2, 14)  # the libxml2 whose tokenizer and tree builder are modelled


@cache
def closes(parent: str, child: str) -> bool:
    """Whether the running libxml2 ends an open ``parent`` when ``child`` starts; true if unsure."""
    context = PROBE_CONTEXT.get(parent, "")
    probe = f"<html><body>{context}<{parent}>x<{child}>y".encode()
    try:
        root = etree.fromstring(probe, etree.HTMLParser(recover=True, no_network=True))
        outer = next(root.iter(parent))
        inner = list(root.iter(child))[-1]
        return not any(ancestor is outer for ancestor in inner.iterancestors())
    except Exception:  # an unexpected tree shape: assume the element was closed
        return True


def libxml2_closes(tag: str, other: str) -> bool:
    return tag in KNOWN_TAGS and other in KNOWN_TAGS and tag not in CHILDLESS and closes(tag, other)


# --- the tokenizer ---------------------------------------------------------------------------

_NAME: Final = re.compile(r"[A-Za-z][A-Za-z0-9:_.-]*")
_ATTRIBUTE: Final = re.compile(r"[A-Za-z_:][A-Za-z0-9_:.-]*")
_SPACE: Final = re.compile(r"[\t\n\f\r ]*")
_UNQUOTED: Final = re.compile(r"[^\t\n\f\r >]*")
_DOCTYPE: Final = re.compile(r"<!doctype[\t\n\f\r >]", re.IGNORECASE)
_BLANKS: Final = "\t\n\f\r "
_RAW: Final = frozenset({"script", "style"})
_RCDATA: Final = frozenset({"title", "textarea"})
_UNPARSED: Final = frozenset({"xmp", "iframe", "noembed", "noframes", "plaintext"})
_RAW_END: Final = {
    name: re.compile(rf"</{name}(?=[\t\n\f\r />])", re.IGNORECASE) for name in _RAW | _RCDATA
}
_Attributes = dict[str, str]


def _skip_blanks(source: str, position: int) -> int:
    found = _SPACE.match(source, position)
    return position if found is None else found.end()


class _Scan:
    """The start tags (name, attributes), end tags and character data of a source."""

    def __init__(self) -> None:
        self.tags: list[tuple[bool, str]] = []
        self.attributes: list[_Attributes] = []  # of the start tags that are not transparent
        self.text: list[str] = []
        self.raw: list[str] = []


def _tag(source: str, position: int) -> tuple[_Attributes, int] | None:
    """The attributes of the tag whose name ends at ``position`` and the index after its ``>``,
    read in the HTML5 states; None for anything outside the plain forms."""
    attributes: _Attributes = {}
    size = len(source)
    while True:
        position = _skip_blanks(source, position)
        if position >= size:
            return None
        char = source[position]
        if char == ">":
            return attributes, position + 1
        if char == "/":  # self-closing only before a ">"; no meaning for the elements read here
            position += 1
            continue
        name = _ATTRIBUTE.match(source, position)
        if name is None:
            return None
        position = _skip_blanks(source, name.end())
        value = ""
        if source.startswith("=", position):
            position = _skip_blanks(source, position + 1)
            if position >= size:
                return None
            if source[position] in "\"'":
                end = source.find(source[position], position + 1)
                if end < 0 or end + 1 >= size or source[end + 1] not in _BLANKS + "/>":
                    return None
                value = source[position + 1 : end]
                position = end + 1
            else:
                unquoted = _UNQUOTED.match(source, position)
                if unquoted is None:
                    return None
                value = unquoted.group()
                position = unquoted.end()
        attributes.setdefault(name.group().lower(), unescape(value) if "&" in value else value)


def _scan(source: str, expired: Callable[[], bool] | None) -> _Scan | None:
    """Tokenise ``source``; None where it holds anything but the plain forms read here: a bad
    name, a stray quote, a comment that tokenizers end differently, a CDATA section, an unparsed or
    escaped raw-text element, a limit. A declaration, a processing instruction and a ``<!`` that
    is not a comment are read as the comment both tokenizers make of them, to the first ``>``;
    where libxml2 reads one differently the tree and the scan disagree (see ``_agrees``)."""
    scan = _Scan()
    position = text_start = 0
    size = len(source)
    turn = 0
    while (start := source.find("<", position)) >= 0:
        turn += 1
        if expired is not None and turn % CHECK_INTERVAL == 0 and expired():
            raise Expired
        if len(scan.tags) > MAX_EVENTS:
            return None
        kind = source[start + 1 : start + 2]
        position = start + 1
        if kind == "!":
            if source.startswith("<!--", start):
                body = start + 4
                end = source.find("-->", body)
                if end < 0 or source.startswith((">", "->"), body):
                    return None
                if source.find("--!>", body, end) >= 0:
                    return None
                scan.text.append(source[text_start:start])
                position = text_start = end + 3
            elif _DOCTYPE.match(source, start):
                end = source.find(">", start)
                if end < 0:
                    return None
                scan.text.append(source[text_start:start])
                position = text_start = end + 1
            elif source.startswith("<![CDATA[", start):
                return None
            else:  # a bogus comment, as Word's conditional blocks are: it ends at the first ">"
                end = source.find(">", start)
                if end < 0:
                    return None
                scan.text.append(source[text_start:start])
                position = text_start = end + 1
            continue
        if kind == "?":  # a bogus comment too (an XML declaration)
            end = source.find(">", start)
            if end < 0:
                return None
            scan.text.append(source[text_start:start])
            position = text_start = end + 1
            continue
        ending = kind == "/"
        name = _NAME.match(source, start + 1 + ending)
        if name is None:
            if ending:
                return None
            continue  # a "<" that is character data
        # Unreachable while _tag holds its contract (the name is greedy, so a non-blank, non-"/>"
        # follower fails _ATTRIBUTE): a fail-closed backstop, kept in case either regex changes.
        read = _tag(source, name.end())
        if read is None or source[name.end()] not in _BLANKS + "/>":
            return None
        attributes, position = read
        scan.text.append(source[text_start:start])
        text_start = position
        tag = name.group().lower()
        if tag not in TRANSPARENT:
            scan.tags.append((not ending, tag))
            if not ending:
                scan.attributes.append(attributes)
        if ending:
            continue
        if tag in _UNPARSED:
            return None
        if tag in _RAW or tag in _RCDATA:
            found = _RAW_END[tag].search(source, position)
            stop = size if found is None else found.start()
            content = source[position:stop]
            if "<!--" in content and (
                tag != "style" and (tag != "script" or "<script" in content.lower())
            ):
                return None
            (scan.raw if tag in _RAW else scan.text).append(content)
            position = text_start = stop
    scan.text.append(source[text_start:])
    return scan


def _flat(text: str) -> str:
    return "".join(text.split())


def _agrees(scan: _Scan, tree: list[Any], root: Any) -> bool:
    """Whether the tree has the elements, attributes and character data the scan read."""
    starts = [name for start, name in scan.tags if start]
    if len(starts) != len(tree) or len(scan.attributes) != len(tree):
        return False
    for name, attributes, element in zip(starts, scan.attributes, tree, strict=True):
        if element.tag != name or dict(element.attrib) != attributes:
            return False
    return _text_agrees(scan, root)


def _text_agrees(scan: _Scan, root: Any) -> bool:
    text: list[str] = []
    raw: list[str] = []
    stack: list[tuple[Any, bool]] = [(root, False)]  # document order: a tail follows the subtree
    while stack:
        node, done = stack.pop()
        if done:
            if node is not root:
                text.append(node.tail or "")
            continue
        if isinstance(node.tag, str):
            (raw if node.tag in _RAW else text).append(node.text or "")
        stack.append((node, True))
        stack.extend((child, False) for child in reversed(node))
    return _flat("".join(raw)) == _flat("".join(scan.raw)) and _flat("".join(text)) == _flat(
        unescape("".join(scan.text))
    )


def closed_elements(
    source: str,
    root: Any,
    expired: Callable[[], bool] | None = None,
    original: str | None = None,
) -> frozenset[Any]:
    """The formatting elements of the tree that the tags of ``source`` close with their own end
    tag, with nothing but formatting elements left open inside them: those a browser does not
    open again at the end of their parent. Nothing is read as closed unless the scan of the
    source (and of ``original``, which a browser reads) provably describes the tree: the same
    formatting elements with the same attributes, in order, and the same character data."""
    scan = _scan(source, expired)
    if scan is None:
        return frozenset()
    if original is not None and original != source:
        before = _scan(original, expired)
        if before is None or (before.tags, [*map(list, before.attributes)]) != (
            scan.tags,
            [*map(list, scan.attributes)],
        ):
            return frozenset()
    starts = [name for start, name in scan.tags if start]
    if len(starts) != len(scan.attributes):
        return frozenset()
    seen = [
        (name, attributes)
        for name, attributes in zip(starts, scan.attributes, strict=True)
        if name in FORMATTING
    ]
    elements = [el for el in root.iter() if isinstance(el.tag, str) and el.tag in FORMATTING]
    if [(el.tag, dict(el.attrib)) for el in elements] != seen or not _text_agrees(scan, root):
        return frozenset()
    closed: set[int] = set()
    stack: list[tuple[str, int]] = []  # open elements; the number is -1 but for formatting ones
    open_at: dict[str, list[int]] = {}
    number = 0
    for turn, (start, name) in enumerate(scan.tags, 1):
        if expired is not None and turn % CHECK_INTERVAL == 0 and expired():
            raise Expired
        if start:
            index = -1
            if name in FORMATTING:
                index = number
                number += 1
            if name not in VOID:
                open_at.setdefault(name, []).append(len(stack))
                stack.append((name, index))
            continue
        positions = open_at.get(name)
        if not positions:
            continue
        top = positions[-1]
        if name in FORMATTING and all(other in FORMATTING for other, _ in stack[top + 1 :]):
            closed.add(stack[top][1])
        for other, _ in stack[top:]:
            open_at[other].pop()
        del stack[top:]
    return frozenset(el for index, el in enumerate(elements) if index in closed)


# --- the replay ------------------------------------------------------------------------------


def early_closes(
    source: str,
    root: Any,
    expired: Callable[[], bool] | None = None,
    original: str | None = None,
    reopened: dict[Any, list[Any]] | None = None,
) -> dict[Any, list[Any]] | None:
    """For each element libxml2 closed when a later start tag arrived, where a browser keeps it
    open: the chain of elements (it, then the last child open inside it, and so on) that stay
    open, keyed by the first. None unless the scan of ``source`` provably read what libxml2 did
    (see ``_agrees``) and every element has the parent the replay gives it. ``original`` is
    ``source`` before cleaning altered it: a browser reads its tags, so they must be the same.

    ``reopened`` is filled, where it is given, with the formatting elements that libxml2 and a
    browser both close without their end tag, which a browser opens again at the next text: per
    element whose end closed them, those below it, outermost first."""
    if etree.LIBXML_VERSION[:2] != LIBXML2_MODELLED:
        return None
    scan = _scan(source, expired)
    if scan is None:
        return None
    if original is not None and original != source:
        before = _scan(original, expired)
        if before is None or (before.tags, [*map(list, before.attributes)]) != (
            scan.tags,
            [*map(list, scan.attributes)],
        ):
            return None
    tree = [el for el in root.iter() if isinstance(el.tag, str) and el.tag not in TRANSPARENT]
    if not _agrees(scan, tree, root):
        return None
    stack: list[int] = []
    open_at: dict[str, list[int]] = {}  # per name, the stack depths of its open elements
    found: dict[Any, list[Any]] = {}
    held = _Held()  # formatting elements libxml2 closed that a browser did not
    index = 0
    budget = WORK_FACTOR * len(scan.tags) + 1000
    for turn, (start, name) in enumerate(scan.tags, 1):
        if expired is not None and turn % CHECK_INTERVAL == 0 and expired():
            raise Expired
        if len(stack) > MAX_DEPTH or budget < 0:
            return None
        if not start:
            held.end(name, open_at, stack, tree)
            budget = _end(stack, open_at, tree, name, budget, reopened, held)
            continue
        popped: list[int] = []
        while stack and libxml2_closes(tree[stack[-1]].tag, name):
            popped.append(stack.pop())
            open_at[tree[popped[-1]].tag].pop()
        budget -= len(popped)
        parent = tree[index].getparent()
        if stack:
            if parent is not tree[stack[-1]]:
                return None
        elif parent is not None and parent.tag not in TRANSPARENT:
            return None
        chain = [tree[i] for i in reversed(popped)]
        kept = 0
        while kept < len(chain) and name not in BENIGN_CLOSE.get(chain[kept].tag, ()):
            kept += 1
        if kept:
            found[chain[0]] = chain[:kept]
        if reopened is not None and kept < len(chain):
            _note_reopened(reopened, chain[kept], chain[kept + 1 :])
        if reopened is not None:
            if popped:  # a browser closes what they were in, too
                gone = held.below(len(stack))
                if gone:
                    _note_reopened(reopened, tree[popped[-1]], [tree[i] for i in sorted(gone)])
            for i in range(kept):
                if chain[i].tag in FORMATTING:
                    held.add(popped[-1 - i], len(stack), chain[i].tag)
        if name not in VOID:
            open_at.setdefault(name, []).append(len(stack))
            stack.append(index)
        index += 1
    return found


def _note_reopened(reopened: dict[Any, list[Any]], closed: Any, inside: list[Any]) -> None:
    """Record the formatting elements in ``inside`` (outermost first), closed with ``closed``,
    down to the first that opens a marker, whose end empties the list of them."""
    if closed.tag in MARKERS:
        return
    for element in inside:
        if element.tag in MARKERS:
            break
        if element.tag in FORMATTING:
            reopened.setdefault(closed, []).append(element)


class _Held:
    """Formatting elements libxml2 closed that a browser keeps open, each with the depth of the
    stack it was closed at: it stays open until the stack is shorter. The depths never fall, so
    the newest are the ones that go, and each element is handled a constant number of times."""

    def __init__(self) -> None:
        self.order: list[list[Any]] = []  # [tree index, depth, alive]
        self.by_name: dict[str, list[list[Any]]] = {}

    def add(self, index: int, depth: int, name: str) -> None:
        entry = [index, depth, True]
        self.order.append(entry)
        self.by_name.setdefault(name, []).append(entry)

    def below(self, depth: int) -> list[int]:
        """Take the elements a stack of ``depth`` closes: their tree indices."""
        gone: list[int] = []
        while self.order and self.order[-1][1] > depth:
            entry = self.order.pop()
            if entry[2]:
                entry[2] = False
                gone.append(entry[0])
        return gone

    def end(
        self, name: str, open_at: dict[str, list[int]], stack: list[int], tree: list[Any]
    ) -> None:
        """An end tag closes the newest element of its name in a browser: the held one, unless
        libxml2 has a newer one open."""
        mine = self.by_name.get(name)
        while mine and not mine[-1][2]:
            mine.pop()
        if not mine:
            return
        depths = open_at.get(name)
        if depths and stack[depths[-1]] > mine[-1][0]:
            return
        mine.pop()[2] = False


def _end(
    stack: list[int],
    open_at: dict[str, list[int]],
    tree: list[Any],
    name: str,
    budget: int,
    reopened: dict[Any, list[Any]] | None = None,
    held: _Held | None = None,
) -> int:
    """Close ``name`` and what is open inside it, unless an element there outranks it; the work
    left. An end tag whose name is not open costs nothing."""
    depths = open_at.get(name)
    if not depths:
        return budget
    depth = depths[-1]
    priority = END_PRIORITY.get(name, 100)
    budget -= len(stack) - depth
    if all(END_PRIORITY.get(tree[i].tag, 100) <= priority for i in stack[depth + 1 :]):
        if reopened is not None:
            inside = stack[depth + 1 :]
            if held is not None:  # a browser has them below the element that ends
                inside = sorted([*inside, *held.below(depth)])
            _note_reopened(reopened, tree[stack[depth]], [tree[i] for i in inside])
        for i in stack[depth:]:
            open_at[tree[i].tag].pop()
        del stack[depth:]
    return budget
