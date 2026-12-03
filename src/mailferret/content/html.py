"""HTML to text with hidden content removed (T-04, T-18, A§2.4).

Pure: no I/O, no logging, no network. The tree is built by libxml2 through lxml with
``no_network`` set; this module never reads a URL, resolves an image or follows a link.
Hidden content (``<head>``, scripts, styles, comments, ``hidden``, closed ``<details>`` and
dialogs, inline and simple stylesheet rules) is skipped during one iterative walk, and every
format or invisible character is stripped from the text, including those produced by entity
decoding.

libxml2 closes some elements where an HTML5 parser nests (``<a>`` before ``<table>``, ``<b>``
before ``<p>``), which would leave their styling off what follows. Where an element is followed by
a sibling that libxml2 closes it for, and HTML5 would not, the styling is carried to that sibling
and every later one under the same parent.

Residual risk: only inline styles and single-class, single-id, single-tag or ``:root``
stylesheet rules are evaluated. Content hidden by a descendant selector, ``@media`` rule,
external stylesheet or the user agent's own colours is kept; a ``color-scheme`` in such a rule
only makes the document dark.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any, Final

from lxml import etree

from mailferret.content.charset import decode_text
from mailferret.content.css import (
    ALL_NAMES,
    CANVAS_TEXT,
    CURRENT,
    FILL_INITIAL,
    INHERITED,
    LINK_DEFAULT,
    UNKNOWN,
    VISITED_DEFAULT,
    WHITE,
    Backdrop,
    ColorValue,
    Declarations,
    Expired,
    Flag,
    Props,
    Scope,
    Sheet,
    Style,
    admits_dark,
    admits_only_dark,
    blend,
    custom_name_sets,
    custom_properties,
    empty_size,
    evaluate,
    is_system_text,
    legacy_color,
    light_text,
    normalize,
    parse_declarations,
    parse_stylesheet,
    svg_transform,
)
from mailferret.content.hoisting import BENIGN_CLOSE as _BENIGN_CLOSE
from mailferret.content.hoisting import KNOWN_TAGS as _KNOWN_TAGS
from mailferret.content.hoisting import early_closes, libxml2_closes
from mailferret.content.invisible import clean_text, strip_invisible
from mailferret.content.truncate import truncate_chars, truncate_text_bytes
from mailferret.limits import (
    CHECK_INTERVAL,
    HTML_ALT_CHARS,
    HTML_BUDGET_FACTOR,
    HTML_STYLE_CHARS,
    HTML_URL_CHARS,
    MAX_BACKDROP_COLOURS,
    Limits,
)

NOTE_HIDDEN: Final = "hidden_html_removed"
NOTE_STRUCTURE: Final = "html_script_style_head_removed"
NOTE_COMMENTS: Final = "html_comments_removed"
NOTE_FORMAT: Final = "format_controls_removed"
NOTE_PARSE_FAILED: Final = "html_parse_failed"
NOTE_LIMIT_PART: Final = "limit_exceeded:L-02"
NOTE_LIMIT_BODY: Final = "limit_exceeded:L-03"
NOTE_LIMIT_DEADLINE: Final = "limit_exceeded:L-13"
NOTE_NESTING: Final = "html_nesting_limit"

_DEFAULT_LIMITS: Final = Limits()
_LINK_SCHEMES: Final = ("http://", "https://", "mailto:")

# Skipped with their subtree and noted as script/style/head removal.
_STRUCTURAL: Final = frozenset({"head", "script", "style", "title", "meta", "link", "base"})
# Skipped with their subtree and noted as hidden: what the user agent style sheet does not render,
# and SVG that only others paint with. ``noscript`` and the fallback content of audio and video
# are shown: mail clients run no script and play no media.
_NEVER_SHOWN: Final = frozenset(
    {
        "template",
        "iframe",
        "object",
        "embed",
        "applet",
        "canvas",
        "noembed",
        "frameset",
        "datalist",
        "noframes",
        "rp",
        "annotation",
        "annotation-xml",
        "desc",
        "defs",
        "metadata",
        "symbol",
        "clippath",
        "mask",
        "marker",
        "pattern",
    }
)
# In SVG only these elements draw character data; foreignObject holds HTML again.
_SVG_TEXT: Final = frozenset({"text"})  # tspan and textPath draw only inside one
_SVG_PRESENTATION: Final = (
    "display",
    "visibility",
    "opacity",
    "fill",
    "fill-opacity",
    "font-size",
    "transform",
    "clip-path",
    "mask",
    "filter",
)
_SVG_CONDITIONAL: Final = ("systemlanguage", "requiredfeatures", "requiredextensions")
_SVG_VALUED: Final = (*_SVG_PRESENTATION, "width", "height", "viewbox")
_USER_UNITS: Final = re.compile(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)(?:px)?")
_BLOCK: Final = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "center",
        "dd",
        "details",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "header",
        "main",
        "nav",
        "section",
        "summary",
        "tr",
        "ul",
        "ol",
        "li",
    }
)
_PARAGRAPH: Final = frozenset({"p", "h1", "h2", "h3", "h4", "h5", "h6", "table", "pre", "hr"})

_MAX_CHAIN: Final = 256  # libxml2 does not nest deeper
_MAX_CONTEXTS: Final = 4  # contexts one element is judged in at once, beyond them it is hidden

_SPACES: Final = " \t\r\n\f\v" + "".join(
    map(chr, (0xA0, 0x1680, *range(0x2000, 0x200B), 0x2028, 0x2029, 0x202F, 0x205F, 0x3000))
)
_WHITESPACE: Final = re.compile(f"[{re.escape(_SPACES)}]+")


@dataclass(frozen=True, slots=True)
class HtmlText:
    text: str
    truncated: bool
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PlainText:
    text: str
    truncated: bool
    notes: tuple[str, ...]


def strip_body_text(text: str, limits: Limits = _DEFAULT_LIMITS) -> PlainText:
    """Clean a plain-text body: strip format controls and invisibles, then cap at L-03."""
    cleaned, removed = clean_text(text)
    cut = truncate_chars(cleaned, limits.max_body_chars)
    notes = ((NOTE_FORMAT,) if removed else ()) + ((NOTE_LIMIT_BODY,) if cut.truncated else ())
    return PlainText(cut.text, cut.truncated, notes)


# --- output ----------------------------------------------------------------------------------


class _Writer:
    """Collects collapsed text with pending breaks; stops accepting text over ``budget``."""

    def __init__(self, budget: int) -> None:
        self.parts: list[str] = []
        self.length = 0
        self.full = False
        self._budget = budget
        self._newlines = 0
        self._space = False
        self._line_start = True
        self._deferred = ""

    def _emit(self, text: str) -> None:
        if self.parts and self._newlines:
            self._push("\n" * min(self._newlines, 2))
            self._line_start = True
        elif self._space and not self._line_start:
            self._push(" ")
        self._newlines = 0
        self._space = False
        if self._deferred:
            self._push(self._deferred)
            self._deferred = ""
        room = self._budget - self.length
        if len(text) > room:
            text = text[: max(room, 0)]
            self.full = True
        if text:
            self._push(text)
            self._line_start = text.endswith("\n")
        if self.length >= self._budget:
            self.full = True

    def _push(self, text: str) -> None:
        self.parts.append(text)
        self.length += len(text)

    def text(self, raw: str) -> None:
        if not raw or self.full:
            return
        core = _WHITESPACE.sub(" ", raw)
        stripped = core.strip(" ")
        if not stripped:
            self._space = True
            return
        if core[0] == " ":
            self._space = True
        self._emit(stripped)
        self._space = core[-1] == " "

    def pre(self, raw: str) -> None:
        if not raw or self.full:
            return
        self._emit(raw.replace("\r\n", "\n").replace("\r", "\n"))

    def literal(self, text: str) -> None:
        if not self.full:
            self._emit(text)

    def defer(self, text: str) -> None:
        """Emit ``text`` before the next text, unless a block break comes first."""
        self._deferred = text

    def block(self, count: int) -> None:
        self._newlines = max(self._newlines, count)
        self._space = False
        self._deferred = ""

    def line_break(self) -> None:
        self._newlines = min(self._newlines + 1, 2)
        self._space = False


def _safe_url(href: str) -> str | None:
    cleaned, _ = strip_invisible("".join(href.split()))
    if len(cleaned) > HTML_URL_CHARS or not cleaned.lower().startswith(_LINK_SCHEMES):
        return None
    return cleaned


# --- tree walk -------------------------------------------------------------------------------

_ENTER, _EXIT, _TAIL = 0, 1, 2


_BLACK: Final = (0, 0, 0)
_LINK_TEXT: Final = LINK_DEFAULT  # the colours a browser paints a link in without a rule
_VISITED_TEXT: Final = VISITED_DEFAULT


def _camouflaged(
    color: ColorValue,
    background: ColorValue,
    dark: bool = False,
    dark_only: bool = False,
    canvas_dark: bool = False,
    canvas_may_be_dark: bool = False,
) -> bool:
    """Text colour equal to the background, an unset text colour being black and an unset
    background white.

    Where the scheme admits dark and no light (``dark_only``) an unset colour (and a link's
    default) is ``UNKNOWN`` over a declared backdrop, and over none unless the element shares the
    document's dark canvas (``canvas_dark``); a system colour is ``UNKNOWN`` over any. CanvasText
    is ``UNKNOWN`` wherever the scheme admits dark (``dark``). Over no backdrop where the canvas
    may be dark (``canvas_may_be_dark``), which is not white, every other colour is ``UNKNOWN``
    too. Fails closed: a colour declared but not evaluated, a backdrop that is ``currentcolor``,
    an image without a fallback or otherwise not evaluated, and translucent text over anything but
    a plain colour. Over several colours (gradient stops, a fallback) the text must differ from
    all.
    """
    if isinstance(color, frozenset):
        return any(
            _camouflaged(c, background, dark, dark_only, canvas_dark, canvas_may_be_dark)
            for c in color
        )
    if dark_only and (color is None or color in (LINK_DEFAULT, VISITED_DEFAULT)):
        return background is not None or not canvas_dark
    if is_system_text(color) and (dark_only or (dark and color == CANVAS_TEXT)):
        return True
    color = light_text(color)
    if background is None and (canvas_dark or canvas_may_be_dark):
        return True
    if isinstance(background, (str, Backdrop)) or color in ("transparent", UNKNOWN, INHERITED):
        return True
    text = _BLACK if color is None else color
    if text == CURRENT:
        return False
    if not isinstance(text, tuple):
        return True
    bases = background if isinstance(background, frozenset) else {background or WHITE}
    return any((blend(text, base) if len(text) == 4 else text) == base for base in bases)


@dataclass(frozen=True, slots=True)
class _State:
    """Inherited presentation: a child can override colour, size and visibility."""

    background: ColorValue = None
    color: ColorValue = None
    fill: ColorValue = None  # the SVG fill
    tiny: bool = False
    invisible: bool = False
    svg: bool = False  # inside <svg>, outside any foreignObject
    svg_text: bool = False  # inside <text>: the only place SVG draws character data
    scope: Scope | None = None  # the custom properties in effect
    text_fill: ColorValue = None  # -webkit-text-fill-color
    dark: bool = False  # a colour scheme that admits dark is declared here or above
    dark_only: bool = False  # ... one that admits no light
    canvas_dark: bool = False  # the root admits no light and no element since declared a scheme
    canvas_may_be_dark: bool = False  # a <meta>, the root or a rule not modelled admits no light
    own_layer: ColorValue = None  # the background this element paints, which a child may inherit
    alt: tuple[_State, ...] = ()  # other contexts this element may sit in; hidden in any is hidden

    def _camouflaged(self, color: ColorValue) -> bool:
        return _camouflaged(
            color,
            self.background,
            self.dark,
            self.dark_only,
            self.canvas_dark,
            self.canvas_may_be_dark,
        )

    @property
    def soft_hidden(self) -> bool:
        return self._soft or any(other._soft for other in self.alt)

    @property
    def _soft(self) -> bool:
        return (
            self.tiny
            or self.invisible
            or (self.svg and not self.svg_text)
            or self._camouflaged(self.color)
            or (  # SVG text without a fill is black
                (self.svg_text or self.fill is not None)
                and self._camouflaged(_BLACK if self.fill is None else self.fill)
            )
            or (self.text_fill is not None and self._camouflaged(self.text_fill))
        )


@dataclass(slots=True)
class _Flags:
    hidden: bool = False
    structure: bool = False
    nesting: bool = False
    expired: bool = False


@dataclass(frozen=True, slots=True)
class _Carry:
    """The context a sibling under the same parent may sit in, if libxml2 closed an element early
    that a browser keeps open."""

    state: _State
    hidden: bool  # the element's whole subtree is hidden, and so is all that follows it


@dataclass(slots=True)
class _Walk:
    sheet: Sheet
    writer: _Writer
    flags: _Flags
    link_colors: tuple[ColorValue, ...] = ()  # the <body> link, vlink and alink attributes
    pre_depth: int = 0
    lists: list[list[Any]] = field(default_factory=list)
    rows: list[list[int | None]] = field(default_factory=list)
    links: list[tuple[str | None, int, int]] = field(default_factory=list)
    carries: dict[Any, _Carry] = field(default_factory=dict)
    pending: dict[Any, _State] = field(default_factory=dict)  # may be hoisted at its end
    source: str = ""
    original: str | None = None
    root: Any = None
    expired: Callable[[], bool] | None = None
    early: dict[Any, list[Any]] | None = None  # closed early per the source; None: not known
    early_read: bool = False

    def text(self, raw: str, soft: bool) -> None:
        if not raw:
            return
        if soft:
            if raw.strip():
                self.flags.hidden = True
            return
        if self.pre_depth:
            self.writer.pre(raw)
        else:
            self.writer.text(raw)


def _attribute_style(el: Any) -> Style:
    """Presentation attributes (``bgcolor``, ``<font color>``, ``<body text>``), weaker than CSS."""
    attrs = el.attrib
    background = legacy_color(attrs.get("bgcolor", "")) if "bgcolor" in attrs else None
    color = None
    if el.tag == "font" and "color" in attrs:
        color = legacy_color(attrs.get("color", ""))
    elif el.tag == "body" and "text" in attrs:
        color = legacy_color(attrs.get("text", ""))
    return Style(
        normal=Props(
            color=color, background=background, image=bool(attrs.get("background", "").strip())
        )
    )


def _resolve(declared: Flag | None, inherited: bool) -> bool:
    """Only a recognised clearing value (``OFF``) drops an inherited hiding state."""
    if declared is None or declared is Flag.INHERIT:
        return inherited
    return declared is Flag.ON


def _resolve_backdrop(
    declared: ColorValue, inherited: ColorValue, canvas_may_be_dark: bool = False
) -> ColorValue:
    """The backdrop an element paints given the one behind it. What a gradient stop, a transparent
    layer or a translucent colour leaves open is that backdrop (an image is read as white only
    where it is painted); when it is not a plain colour or colours, the result is unknown."""
    if declared is None or declared == "transparent":
        return inherited
    if isinstance(declared, tuple) and len(declared) == 4:
        declared = Backdrop(overlays=frozenset({declared}))
    if not isinstance(declared, Backdrop):
        return declared
    colours = set(declared.opaque)
    if declared.overlays or declared.clear:
        if inherited is None and canvas_may_be_dark:
            return UNKNOWN  # what it leaves open is the user agent's canvas, not white
        if inherited is None:
            behind: set[tuple[int, ...]] = {WHITE}
        elif isinstance(inherited, tuple) and len(inherited) == 3:
            behind = {inherited}
        elif isinstance(inherited, frozenset):
            behind = set(inherited)
        else:
            return UNKNOWN
        if len(declared.overlays) * len(behind) > MAX_BACKDROP_COLOURS:
            return UNKNOWN
        colours.update(blend(overlay, base) for overlay in declared.overlays for base in behind)
        if declared.clear:
            colours.update(behind)  # type: ignore[arg-type]
    if len(colours) > MAX_BACKDROP_COLOURS:
        return UNKNOWN
    return next(iter(colours)) if len(colours) == 1 else frozenset(colours)


def _opaque_layer(layer: ColorValue) -> bool:
    """Whether a background layer, painted a second time, shows what the first showed."""
    if layer is None or layer == "transparent":
        return True
    if isinstance(layer, Backdrop):
        return not layer.overlays and not layer.clear
    if isinstance(layer, frozenset):
        return all(isinstance(c, tuple) and len(c) == 3 for c in layer)
    return isinstance(layer, tuple) and len(layer) == 3


def _link_color(inherited: ColorValue, body_links: tuple[ColorValue, ...]) -> ColorValue:
    """The text colour of a link with none of its own: whichever of the body's link colours and
    the browser's defaults its state paints, or the inherited colour."""
    members = inherited if isinstance(inherited, frozenset) else {inherited}
    candidates: set[Any] = set(members)
    candidates.update(c for c in (*body_links, _LINK_TEXT, _VISITED_TEXT) if c)
    return frozenset(candidates)


def _classify(el: Any, walk: _Walk, inherited: _State) -> tuple[bool, bool, _State]:
    """Return (structural, subtree hidden, the element's own state), judged in every context the
    parent may be in."""
    structural, hidden, state = _classify_in(el, walk, inherited)
    if structural or not inherited.alt:
        return structural, hidden, state
    others = []
    for context in inherited.alt:
        _, other_hidden, other = _classify_in(el, walk, context)
        hidden = hidden or other_hidden
        others.append(other)
    return False, hidden, replace(state, alt=tuple(others))


def _classify_in(el: Any, walk: _Walk, inherited: _State) -> tuple[bool, bool, _State]:
    tag: str = el.tag
    if tag in _STRUCTURAL:
        return True, False, inherited
    attrs = el.attrib
    hidden = (
        tag in _NEVER_SHOWN
        or "hidden" in attrs
        or "popover" in attrs
        or (tag == "dialog" and "open" not in attrs)
        or (tag == "input" and attrs.get("type", "").lower() == "hidden")
    )
    raw_style = attrs.get("style", "")
    if len(raw_style) > HTML_STYLE_CHARS:
        return False, True, inherited
    in_svg = tag == "svg" or inherited.svg
    if in_svg and any(len(attrs[n]) > HTML_STYLE_CHARS for n in _SVG_VALUED if n in attrs):
        return False, True, inherited  # as an over-long inline style
    classes = [c.lower() for c in attrs.get("class", "").split()]
    ident = attrs.get("id")
    style = _attribute_style(el)
    if in_svg:
        hidden = hidden or any(name in attrs for name in _SVG_CONDITIONAL)
        presentation = [
            (
                n,
                svg_transform(normalize(attrs[n])) if n == "transform" else normalize(attrs[n]),
                False,
            )
            for n in _SVG_PRESENTATION
            if n in attrs
        ]
        style = style.merge(evaluate(presentation))
        hidden = hidden or _svg_box_hidden(tag, attrs, raw_style)
    ident = ident.lower() if ident else None
    declarations: Declarations = []
    if raw_style:
        declarations, unclosed = parse_declarations(raw_style)
        hidden = hidden or unclosed
    scope = inherited.scope
    if scope is not None:
        normal, important = custom_properties(declarations)
        scope = scope.child({**normal, **important})
    style = style.merge(walk.sheet.style_for(tag, classes, ident))
    if declarations:
        style = style.merge(evaluate(declarations, scope))
    hidden = hidden or style.hidden or (tag in ("svg", "foreignobject") and style.empty)
    dark = inherited.dark or style.dark
    dark_only = inherited.dark_only or style.dark_only
    if el.getparent() is None and style.scheme_set:  # the root's own scheme beats the <meta>
        canvas_dark = style.dark_only and not style.scheme_light and not walk.sheet.scheme
        may_be_dark = (
            style.dark_only
            or walk.sheet.dark_only
            or (inherited.canvas_may_be_dark and style.scheme_reset)
        )
    else:
        canvas_dark = inherited.canvas_dark and not style.scheme_set
        may_be_dark = inherited.canvas_may_be_dark
    declared = inherited.own_layer if style.background == INHERITED else style.background
    if style.background == INHERITED and _opaque_layer(declared):
        background = inherited.background  # painting the same colour again shows the same
    else:
        background = _resolve_backdrop(declared, inherited.background, may_be_dark)
    if may_be_dark and inherited.background is None and style.bare_image:
        background = UNKNOWN  # an unfetched image shows the canvas
    if dark_only and style.scheme_bg:
        background = UNKNOWN
    color = inherited.color if style.color in (None, INHERITED) else style.color
    if tag == "a" and "href" in attrs and style.color is None:
        color = _link_color(color, walk.link_colors)
    fill = inherited.fill if style.fill in (None, INHERITED) else style.fill
    if style.fill == FILL_INITIAL:
        fill = _BLACK if in_svg else inherited.fill
    text_fill = inherited.text_fill if style.text_fill in (None, INHERITED) else style.text_fill
    tiny = _resolve(style.tiny, inherited.tiny)
    invisible = _resolve(style.invisible, inherited.invisible)
    svg = in_svg and tag != "foreignobject"
    svg_text = svg and (inherited.svg_text or tag in _SVG_TEXT)
    return (
        False,
        hidden,
        _State(
            background,
            color,
            fill,
            tiny,
            invisible,
            svg,
            svg_text,
            scope,
            text_fill,
            dark,
            dark_only,
            canvas_dark,
            may_be_dark,
            declared,
        ),
    )


def _svg_box_hidden(tag: str, attrs: Any, raw_style: str) -> bool:
    """An ``svg`` with an empty size does not render, and a ``foreignObject`` (0 by 0 unless
    sized) clips its content to its width and height. A view box that is not 1:1 with the size
    (an offset, a different size, or no size to compare) scales every length in it by an unknown
    factor, so the box is not trusted."""
    if tag not in ("svg", "foreignobject"):
        return False
    sizes = {n: normalize(attrs[n]) for n in ("width", "height") if n in attrs}
    if raw_style:
        sizes.update(
            {n: v for n, v, _ in parse_declarations(raw_style)[0] if n in ("width", "height")}
        )
    if tag == "foreignobject":
        return len(sizes) < 2 or any(empty_size(v) or not v for v in sizes.values())
    if any(empty_size(v) for v in sizes.values()):
        return True
    box = attrs.get("viewbox")
    if box is None:
        return False
    numbers = [_number_of(part) for part in box.replace(",", " ").split()]
    if len(numbers) != 4 or None in numbers:
        return True
    x, y, width, height = (n or 0.0 for n in numbers)
    return (
        x != 0
        or y != 0
        or width <= 0
        or height <= 0
        or _user_units(sizes.get("width")) != width
        or _user_units(sizes.get("height")) != height
    )


def _user_units(size: str | None) -> float | None:
    """A width or height in user units: a bare number or pixels."""
    match = _USER_UNITS.fullmatch(size or "")
    return None if match is None else _number_of(match.group(1))


def _number_of(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def _keep_only(el: Any, keep: Any, flags: _Flags) -> None:
    """Drop all of ``el``'s content but the child ``keep``: its own text, the other children and
    the text after each. ``remove`` takes a child's tail with it."""
    if (el.text or "").strip():
        flags.hidden = True
    el.text = None
    for child in list(el):
        tail = child.tail or ""
        if child is keep:
            child.tail = None
            flags.hidden = flags.hidden or bool(tail.strip())
        else:
            flags.hidden = flags.hidden or isinstance(child.tag, str) or bool(tail.strip())
            el.remove(child)


def _collapse_details(el: Any, flags: _Flags) -> None:
    """A closed ``<details>`` renders only its first ``<summary>`` child."""
    _keep_only(el, next((child for child in el if child.tag == "summary"), None), flags)


def _collapse_switch(el: Any, flags: _Flags) -> None:
    """An SVG ``<switch>`` renders its first child without a condition; any with one is not
    evaluated and does not render."""
    unconditional = (
        child
        for child in el
        if isinstance(child.tag, str) and not any(a in child.attrib for a in _SVG_CONDITIONAL)
    )
    _keep_only(el, next(unconditional, None), flags)


def _collapse_select(el: Any, flags: _Flags) -> None:
    """A closed dropdown shows one option: the last ``selected`` one, else the first, or its
    ``label`` where it has one. Everything else in the select, text included, is dropped."""
    nested = [inner for inner in el.iter("select") if inner is not el]
    for inner in nested:  # no parser nests one, and each would be scanned again below
        flags.hidden = True
        parent = inner.getparent()
        if parent is not None:
            parent.remove(inner)
    options = list(el.iter("option"))
    selected = [o for o in options if "selected" in o.attrib]
    keep: Any = selected[-1] if selected else (options[0] if options else None)
    shown = "" if keep is None else "".join(keep.itertext())
    if len(options) > 1 or "".join(el.itertext()).split() != shown.split():
        flags.hidden = True
    if keep is not None:
        keep.getparent().remove(keep)
    for child in list(el):
        el.remove(child)
    el.text = None
    if keep is not None:
        label = (keep.get("label") or "").strip()
        if label:
            keep.text = label
            for child in list(keep):
                keep.remove(child)
        keep.tail = None
        el.append(keep)


def _hoisted_chain(el: Any) -> list[Any] | None:
    """The open elements, from ``el`` down, that libxml2 closed early where an HTML5 parser keeps
    what follows inside: ``el`` and the last children below it, down to the innermost one that
    libxml2 closes for the sibling after ``el`` and HTML5 does not; None if there is none.

    The tree shows no difference between an element closed by the next tag and one closed by its
    own end tag, except that nothing, not even a comment or a space, can sit between ``el`` and
    a sibling that closed it, or after a last child inside it. Fails closed: both are read as
    the early close.
    """
    following = el.getnext()
    if el.tail or following is None or following.tag not in _KNOWN_TAGS:
        return None
    other = following.tag
    chain = [el]
    node = el
    while len(chain) < _MAX_CHAIN and len(node):
        last = node[-1]
        if not isinstance(last.tag, str) or last.tail:
            break
        chain.append(last)
        node = last
    closing = 0  # libxml2 ends every element above the one it closes first, so they all close
    while closing < len(chain) and libxml2_closes(chain[closing].tag, other):
        closing += 1
    kept = 0  # HTML5 closes an element it closes for, and with it every element inside
    while kept < closing and other not in _BENIGN_CLOSE.get(chain[kept].tag, ()):
        kept += 1
    return chain[:kept] or None


def _chain(el: Any, walk: _Walk) -> list[Any] | None:
    """The elements libxml2 closed early under ``el``, that a browser keeps open: by the source
    where its tags agree with the tree, else by the tree alone."""
    chain = _hoisted_chain(el)
    if chain is None:
        return None
    if not walk.early_read:
        walk.early, walk.early_read = (
            early_closes(walk.source, walk.root, walk.expired, walk.original),
            True,
        )
    return chain if walk.early is None else walk.early.get(el)


def _enter(el: Any, walk: _Walk, stack: list[tuple[int, Any, _State]], inherited: _State) -> None:
    carry = walk.carries.get(el.getparent()) if walk.carries else None
    if carry is not None:
        contexts = (*inherited.alt, replace(carry.state, alt=()), *carry.state.alt)
        unique = tuple(dict.fromkeys(contexts))
        if len(unique) > _MAX_CONTEXTS:
            carry = _Carry(carry.state, True)  # more than can be followed: as if hidden
        else:
            inherited = replace(inherited, alt=unique)
        if carry.hidden:
            inherited = replace(inherited, invisible=True, alt=())
    stack.append((_TAIL, el, inherited))
    if not isinstance(el.tag, str):
        return
    if carry is not None and carry.hidden:
        walk.flags.hidden = True
        return
    structural, hidden, state = _classify(el, walk, inherited)
    if not structural:
        if hidden:
            if _chain(el, walk) is not None:
                walk.carries[el.getparent()] = _Carry(state, True)
        elif el.getnext() is not None and not el.tail:
            walk.pending[el] = state
    if structural or hidden:
        if structural:
            walk.flags.structure = True
        else:
            walk.flags.hidden = True
        return
    soft = state.soft_hidden
    tag: str = el.tag
    if tag == "details" and "open" not in el.attrib:
        _collapse_details(el, walk.flags)
    elif tag == "select":
        _collapse_select(el, walk.flags)
    elif tag == "switch" and state.svg:
        _collapse_switch(el, walk.flags)
    writer = walk.writer
    if tag in _PARAGRAPH:
        writer.block(2)
    elif tag in _BLOCK:
        writer.block(1)
    if tag == "br":
        writer.line_break()
    elif tag == "hr":
        writer.literal("---")
    elif tag == "pre":
        walk.pre_depth += 1
    elif tag in ("ul", "ol"):
        walk.lists.append([tag == "ol", 0])
    elif tag == "li":
        if walk.lists:
            info = walk.lists[-1]
            info[1] += 1
            marker = f"{info[1]}. " if info[0] else "- "
            writer.literal("  " * (len(walk.lists) - 1) + marker)
        else:
            writer.literal("- ")
    elif tag == "tr":
        walk.rows.append([None])
    elif tag in ("td", "th") and walk.rows:
        previous = walk.rows[-1][0]
        if previous is not None and writer.length > previous:
            writer.defer(" | ")
        walk.rows[-1][0] = writer.length
    elif tag == "a":
        url = None if soft else _safe_url(el.get("href", ""))
        walk.links.append((url, writer.length, len(writer.parts)))
    elif tag == "img":
        alt = _WHITESPACE.sub(" ", el.get("alt", "")).strip()[:HTML_ALT_CHARS]
        if alt:
            walk.text(f" [image: {alt}] ", soft)
    walk.text(el.text or "", soft)
    stack.append((_EXIT, el, state))
    for child in reversed(el):
        stack.append((_ENTER, child, state))


def _carry_on(el: Any, walk: _Walk, state: _State) -> None:
    """Judge what libxml2 closed early under ``el`` as a browser would have it still open: the
    state of the innermost such element, hidden if it or any element above it is."""
    chain = _chain(el, walk)
    if chain is None:
        return
    hidden = False
    for node in chain[1:]:
        structural, hidden, inner = _classify(node, walk, state)
        if hidden:
            break
        state = state if structural else inner
    walk.carries[el.getparent()] = _Carry(state, hidden)


def _exit(el: Any, walk: _Walk) -> None:
    tag: str = el.tag
    writer = walk.writer
    if walk.carries:
        walk.carries.pop(el, None)
    state = walk.pending.pop(el, None)
    if state is not None:
        _carry_on(el, walk, state)
    if tag in _PARAGRAPH:
        writer.block(2)
    elif tag in _BLOCK:
        writer.block(1)
    if tag == "pre":
        walk.pre_depth = max(walk.pre_depth - 1, 0)
    elif tag in ("ul", "ol") and walk.lists:
        walk.lists.pop()
    elif tag == "tr" and walk.rows:
        walk.rows.pop()
    elif tag == "a" and walk.links:
        url, start, index = walk.links.pop()
        if url is None:
            return
        label = "".join(writer.parts[index:]) if writer.length - start <= HTML_URL_CHARS else ""
        if label.strip() in (url, url.split(":", 1)[1].lstrip("/")):
            return
        writer.text(f" ({url})" if label.strip() else f" {url}")


def _meta_scheme(meta: Any) -> str:
    """The content of a ``<meta name=color-scheme>`` (or the older ``supported-color-schemes``)."""
    name = (meta.get("name") or "").strip().lower()
    if name not in ("color-scheme", "supported-color-schemes"):
        return ""
    return str(meta.get("content") or "").lower()


def _walk(
    root: Any,
    sheet: Sheet,
    blocked: frozenset[str],
    budget: int,
    expired: Callable[[], bool] | None = None,
    source: str = "",
    original: str | None = None,
) -> tuple[str, _Flags, bool]:
    body = next(root.iter("body"), None)
    links = (
        tuple(
            legacy_color(body.get(name, ""))
            for name in ("link", "vlink", "alink")
            if name in body.attrib
        )
        if body is not None
        else ()
    )
    walk = _Walk(
        sheet,
        _Writer(budget),
        _Flags(),
        links,
        source=source,
        original=original,
        root=root,
        expired=expired,
    )
    schemes = [_meta_scheme(meta) for meta in root.iter("meta")]
    meta_dark_only = any(admits_only_dark(scheme) for scheme in schemes)
    first = _State(
        scope=Scope.root(blocked),
        dark=sheet.admits_dark or any(admits_dark(scheme) for scheme in schemes),
        dark_only=sheet.dark_only or meta_dark_only,
        canvas_dark=meta_dark_only and not sheet.scheme,
        canvas_may_be_dark=meta_dark_only or sheet.dark_only,
    )
    stack: list[tuple[int, Any, _State]] = [(_ENTER, root, first)]
    turn = 0
    while stack and not walk.writer.full:
        turn += 1
        if expired is not None and turn % CHECK_INTERVAL == 0 and expired():
            walk.flags.expired = True
            break
        kind, el, state = stack.pop()
        if kind == _ENTER:
            _enter(el, walk, stack, state)
        elif kind == _EXIT:
            _exit(el, walk)
        elif el is not root:
            walk.text(el.tail or "", state.soft_hidden)
    return "".join(walk.writer.parts), walk.flags, walk.writer.full


def _custom_names(root: Any) -> tuple[frozenset[str], frozenset[str]]:
    """The custom properties named in style sheets, and in sheets or style attributes."""
    sheets = [style.text or "" for style in root.iter("style")]
    inline = [el.get("style") for el in root.iter() if isinstance(el.tag, str) and el.get("style")]
    return custom_name_sets(sheets, inline)


def _collect_sheet(
    root: Any, blocked: frozenset[str], expired: Callable[[], bool] | None = None
) -> Sheet:
    sheet = Sheet(Scope.root(blocked))
    for style in root.iter("style"):
        if expired is not None and expired():
            raise Expired
        parse_stylesheet(style.text or "", sheet.scope, expired, into=sheet)
    return sheet


def _is_depth_limit(entry: Any) -> bool:
    """Whether a libxml2 error is the nesting limit.

    Releases before 2.12 (the Windows wheels) report it as an internal error, so the message is
    checked too.
    """
    return entry.type_name == "ERR_RESOURCE_LIMIT" or "excessive depth" in entry.message.lower()


def _parse(source: str) -> tuple[Any, bool]:
    """Parse to a tree; the flag is set when libxml2 stopped at its nesting limit."""
    parser = etree.HTMLParser(
        encoding="utf-8",
        recover=True,
        no_network=True,
        huge_tree=False,
        remove_comments=False,
        remove_pis=False,
        collect_ids=False,
    )
    root = etree.fromstring(source.encode("utf-8", errors="replace"), parser)
    limited = any(_is_depth_limit(entry) for entry in parser.error_log)
    return root, limited


_NEWLINES: Final = re.compile(r"\n{3,}")
_PAGE_END: Final = re.compile(r"</(?=body|html)", re.IGNORECASE | re.ASCII)
_TAG_NAME: Final = re.compile(r"[A-Za-z][^\t\n\f\r />]*")
_TAG_STEP: Final = re.compile(
    r"([\t\n\f\r /]*)(?:(>)|[^\t\n\f\r />][^\t\n\f\r />=]*"
    r"(?:[\t\n\f\r ]*=[\t\n\f\r ]*(?:\"[^\"]*\"?|'[^']*'?|[^\t\n\f\r >]*))?)?"
)
_TEXT_ELEMENTS: Final = {
    name: re.compile(rf"</{name}(?=[\t\n\f\r />])", re.IGNORECASE)
    for name in (
        "script",
        "style",
        "textarea",
        "title",
        "xmp",
        "iframe",
        "noembed",
        "noframes",
    )
}
_NOT_SHOWN: Final = ("script", "style")
_SLASH_THEN_BLANKS: Final = re.compile(r"/[\t\n\f\r ]+\Z")
_OPEN, _SELF_CLOSING, _DOUBTFUL = range(3)


def _rename(text: str) -> str:
    return _PAGE_END.sub("</x-", text)


def _tag_end(source: str, position: int) -> tuple[int, int]:
    """The index after the ``>`` of the tag whose name ends at ``position`` (the end of ``source``
    if it has none), read in the HTML5 states, and how it ends: a ``/`` right before the ``>``
    that no value holds closes the element itself; a ``/`` and blanks before it might, in a
    reading that differs from that of a browser."""
    while True:
        step = _TAG_STEP.match(source, position)
        if step is None or step.end() == position:
            return len(source), _OPEN
        position = step.end()
        if step.group(2):
            leading = step.group(1)
            if leading.endswith("/"):
                return position, _SELF_CLOSING
            return position, _DOUBTFUL if _SLASH_THEN_BLANKS.search(leading) else _OPEN


def _unend(source: str, expired: Callable[[], bool] | None = None) -> str:
    """Rename every ``</body`` and ``</html`` end tag, so libxml2 ignores it.

    libxml2 honours them wherever they stand: it closes every open element and moves what follows
    out of them, where a browser ignores them for the open elements and keeps a hidden one
    hidden. Ending the page at its end changes nothing, and the renamed tags cannot join with
    their neighbours into an end tag again. What a browser reads as the value of an attribute or
    as the text of a ``textarea`` or ``xmp`` is not a tag and is left as it is; comments,
    declarations and anything this does not read as a plain tag are renamed throughout, as is the
    text of an element that a ``/`` and blanks before the ``>`` may close. A text element closed
    by a ``/`` right before the ``>`` starts no text.
    """
    if _PAGE_END.search(source) is None:
        return source
    parts: list[str] = []
    position = 0
    size = len(source)
    turn = 0
    while position < size:
        turn += 1
        if expired is not None and turn % CHECK_INTERVAL == 0 and expired():
            raise Expired
        start = source.find("<", position)
        if start < 0:
            parts.append(_rename(source[position:]))
            break
        parts.append(_rename(source[position:start]))
        kind = source[start + 1 : start + 2]
        ending = kind == "/"
        name = _TAG_NAME.match(source, start + 1 + ending) if kind not in ("!", "?") else None
        if name is None:
            if kind == "!" and source.startswith("<!--", start):
                stop = source.find("-->", start + 4)
                end = size if stop < 0 else stop + 3
            elif kind in ("!", "?", "/"):
                stop = source.find(">", start)
                end = size if stop < 0 else stop + 1
            else:
                end = start + 1  # a "<" that is character data
            parts.append(_rename(source[start:end]))
            position = end
            continue
        position, closing = _tag_end(source, name.end())
        tag = source[start:position]
        parts.append(_rename(tag) if ending or "<" in name.group() else tag)
        lower = name.group().lower()
        if not ending and lower in _TEXT_ELEMENTS and closing != _SELF_CLOSING:
            found = _TEXT_ELEMENTS[lower].search(source, position)
            stop = size if found is None else found.start()
            content = source[position:stop]
            doubtful = lower in _NOT_SHOWN or closing == _DOUBTFUL
            parts.append(_rename(content) if doubtful else content)
            position = stop
    return "".join(parts)


def _drop_after_body(root: Any) -> bool:
    """Remove what libxml2 put after ``<body>``, where a browser may keep it inside a hidden
    element; True if something was there. Nothing is once ``_unend`` has run, so this is the
    net for an end tag form a libxml2 reads that it does not. Style sheets and metas stay: they
    show nothing and hide or restyle what comes before them."""
    body = next(root.iter("body"), None)
    if body is None:
        return False
    found = bool((body.tail or "").strip())
    body.tail = None
    kept = []
    node = body.getnext()
    while node is not None:
        following = node.getnext()
        found = found or isinstance(node.tag, str)
        if isinstance(node.tag, str):
            kept += [el for el in node.iter("style", "meta", "link")]
        node.getparent().remove(node)
        node = following
    for el in kept:
        el.tail = None
        for child in list(el):
            el.remove(child)
        root.append(el)
    return found


def _tidy(text: str) -> str:
    """Trailing blanks off every line, runs of blank lines to one, the ends stripped."""
    lines = "\n".join(line.rstrip(" \t") for line in text.split("\n"))
    return _NEWLINES.sub("\n\n", lines).strip()


def html_to_text(
    html: bytes | str,
    charset: str | bytes | None = None,
    *,
    partial: bool = False,
    limits: Limits = _DEFAULT_LIMITS,
    expired: Callable[[], bool] | None = None,
) -> HtmlText:
    """Convert an HTML part to bounded plain text; never raises, never touches the network.

    Input over ``max_part_bytes`` (L-02) is cut; output over ``max_body_chars`` (L-03) is cut on
    a codepoint boundary. ``notes`` is a fixed vocabulary that never repeats mail content.

    ``expired`` is the caller's L-13 deadline, asked between steps and every ``CHECK_INTERVAL``
    nodes. Once true during the walk the text so far is returned, truncated; before the walk (the
    style sheets are not all read) nothing is, as text a later rule hides would show.
    """
    notes: list[str] = []
    try:
        if expired is not None and expired():
            raise Expired
        if isinstance(html, bytes):
            decoded = decode_text(html, charset, partial=partial, limits=limits)
            source, cut = decoded.text, decoded.truncated
        else:
            clipped = truncate_text_bytes(html, limits.max_part_bytes)
            source, cut = clipped.text, clipped.truncated
        if cut:
            notes.append(NOTE_LIMIT_PART)
        nul = "\x00" in source  # cleaning turns it into a space; a browser reads U+FFFD
        original = source
        source, removed = clean_text(source)
        unended = _unend(source, expired)
        original = unended if original == source else _unend(original, expired)
        source = unended
        if removed:
            notes.append(NOTE_FORMAT)
        if "<!--" in source:
            notes.append(NOTE_COMMENTS)
        text, flags, full = _extract(
            source, HTML_BUDGET_FACTOR * limits.max_body_chars + 3, nul, expired, original
        )
    except Expired:
        return HtmlText("", True, (*notes, NOTE_LIMIT_DEADLINE))
    except Exception:  # lxml and libxml2 can fail outside their documented errors
        return HtmlText("", False, (*notes, NOTE_PARSE_FAILED))
    text, late = clean_text(text)
    if late and NOTE_FORMAT not in notes:
        notes.append(NOTE_FORMAT)
    if flags.hidden:
        notes.append(NOTE_HIDDEN)
    if flags.structure:
        notes.append(NOTE_STRUCTURE)
    if flags.nesting:
        notes.append(NOTE_NESTING)
    result = truncate_chars(_tidy(text), limits.max_body_chars)
    over = result.truncated or full
    if over:
        notes.append(NOTE_LIMIT_BODY)
    if flags.expired:
        notes.append(NOTE_LIMIT_DEADLINE)
    return HtmlText(result.text, over or flags.nesting or flags.expired or cut, tuple(notes))


def _extract(
    source: str,
    budget: int,
    nul: bool = False,
    expired: Callable[[], bool] | None = None,
    original: str | None = None,
) -> tuple[str, _Flags, bool]:
    """``original``: the text before cleaning, whose tags a browser reads."""
    root, limited = _parse(source)
    if root is None:
        return "", _Flags(nesting=limited), False
    if expired is not None and expired():
        raise Expired
    stray = _drop_after_body(root)
    in_sheets, declared = _custom_names(root)
    if nul:  # a NUL may sit in any custom property name
        in_sheets, declared = in_sheets | {ALL_NAMES}, declared | {ALL_NAMES}
    sheet = _collect_sheet(root, declared, expired)
    text, flags, full = _walk(root, sheet, in_sheets, budget, expired, source, original)
    flags.nesting = limited
    flags.hidden = flags.hidden or stray
    return text, flags, full
