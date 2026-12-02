"""Elements libxml2 closes where an HTML5 parser keeps what follows inside them (#245).

Pure: no I/O, no network. libxml2 ends an open ``<a>`` when a ``<table>`` starts, and ``<b>`` when
a ``<p>`` starts; the tree then looks as if the element had its end tag. The two cannot be told
apart from the tree, so the source is tokenised alongside it: ``early_closes`` replays libxml2's
open-element stack over the start and end tags and names, for each start tag, the open elements
libxml2 closed that a browser keeps open. Wherever the replay may differ from libxml2 (a tag
count or a parent that does not match the tree, an unusual construct, a limit) it returns None
and the caller falls back to reading every adjacent pair as an early close.
"""

from __future__ import annotations

import re
from functools import cache
from typing import Any, Final

from lxml import etree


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


@cache
def _self_closing_ends() -> bool:
    """Whether the running libxml2 ends an element written ``<b/>`` (releases before 2.14 do)."""
    try:
        root = etree.fromstring(b"<html><body><b/>x", etree.HTMLParser(recover=True))
        return next(root.iter("b")).text is None
    except Exception:
        return True


# --- the tokenizer ---------------------------------------------------------------------------

_TOKEN: Final = re.compile(r"<(?:(?P<comment>!--)|(?P<end>/)?(?P<name>[A-Za-z][^\s/>]*)|[!?/])")
_ATTRIBUTES: Final = re.compile(r"""(?:"[^"]*"|'[^']*'|[^>"'])*+""")
_COMMENT_END: Final = re.compile(r"--(!?)>")
_DOCTYPE: Final = re.compile(r"<!doctype[\s>]", re.IGNORECASE)
_MARKUP: Final = re.compile(r"<[A-Za-z/!?]")
_RAW: Final = frozenset({"script", "style"})
_RCDATA: Final = frozenset({"title", "textarea"})
_UNPARSED: Final = frozenset({"xmp", "iframe", "noembed", "noframes", "plaintext"})
_Event = tuple[bool, str]  # (start, lowercase name)


def _scan(source: str) -> list[_Event] | None:
    """The start and end tags of ``source`` in order, None where its tokens are in doubt.

    Not an HTML5 tokenizer: a construct that tokenizers read differently (a comment that ends
    early, a declaration, a bogus comment, an unterminated tag or quote, the text of an element
    that some parsers read as markup) is doubt, not a guess.
    """
    events: list[_Event] = []
    position = 0
    while (found := _TOKEN.search(source, position)) is not None:
        if len(events) > MAX_EVENTS:
            return None
        start = found.start()
        if found.group("comment"):
            body = start + 4
            if source.startswith((">", "->"), body):
                return None
            ending = _COMMENT_END.search(source, body)
            if ending is None:
                position = len(source)
            elif ending.group(1):
                return None
            else:
                position = ending.end()
            continue
        name = found.group("name")
        if name is None:
            if not _DOCTYPE.match(source, start):
                return None
            position = source.find(">", start) + 1 or len(source)
            continue
        attributes = _ATTRIBUTES.match(source, found.end())
        if attributes is None or attributes.end() >= len(source):
            return None
        closing = attributes.end()
        if source[closing] != ">":
            return None
        position = closing + 1
        name = name.lower()
        if name in TRANSPARENT:
            continue
        is_start = not found.group("end")
        events.append((is_start, name))
        if not is_start:
            continue
        if source[closing - 1] == "/" and (name in VOID or _self_closing_ends()):
            events.append((False, name))
        if name in _UNPARSED:
            return None
        if name in _RAW or name in _RCDATA:
            end = re.compile(rf"</{name}(?=[\s/>])", re.IGNORECASE).search(source, position)
            stop = len(source) if end is None else end.start()
            if name in _RCDATA and _MARKUP.search(source, position, stop):
                return None
            position = stop
    return events


# --- the replay ------------------------------------------------------------------------------


def early_closes(source: str, root: Any) -> dict[Any, list[Any]] | None:
    """For each element libxml2 closed when a later start tag arrived, where a browser keeps it
    open: the chain of elements (it, then the last child open inside it, and so on) that stay
    open, keyed by the first. None where the tags of ``source`` and the tree ``root`` do not
    agree on every element and parent."""
    events = _scan(source)
    if events is None:
        return None
    tree = [el for el in root.iter() if isinstance(el.tag, str) and el.tag not in TRANSPARENT]
    if sum(start for start, _ in events) != len(tree):
        return None
    stack: list[int] = []
    found: dict[Any, list[Any]] = {}
    index = 0
    for start, name in events:
        if len(stack) > MAX_DEPTH:
            return None
        if not start:
            _end(stack, tree, name)
            continue
        if tree[index].tag != name:
            return None
        popped: list[int] = []
        while stack and libxml2_closes(tree[stack[-1]].tag, name):
            popped.append(stack.pop())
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
        if name not in VOID:
            stack.append(index)
        index += 1
    return found


def _end(stack: list[int], tree: list[Any], name: str) -> None:
    """Close ``name`` and what is open inside it, unless an element there outranks it."""
    for depth in range(len(stack) - 1, -1, -1):
        if tree[stack[depth]].tag == name:
            priority = END_PRIORITY.get(name, 100)
            if all(END_PRIORITY.get(tree[i].tag, 100) <= priority for i in stack[depth + 1 :]):
                del stack[depth:]
            return
