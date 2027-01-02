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

libxml2 differs from HTML5 in three more ways, which are read as a browser does: a formatting
element closed without its end tag (``<p><b>x</p>``) is opened again at the next text
(``_activate``), a start tag that ends in ``/>`` leaves an HTML element open (``_html5_tags``), and
the attributes of an ``<html>`` or ``<body>`` tag that follows content go onto the element that is
there (``_adopt_attributes``).

Cleaning runs on the raw source, so a style sheet or attribute that holds a format character or
control can read otherwise than in a browser. Where cleaning changed the source, the uncleaned one
is parsed too, as a witness: its elements are paired with the tree's, and what the two readings may
hide differently is withheld (``css_judge``). The witness never shows anything.

A browser ignores an attribute whose name holds a cleaned character, a style declaration that holds
one where the property takes only words of its own, and a style statement a U+FEFF begins. Where
that is the only difference, the tree is walked a second time as a browser reads it,
and text, an image's ``alt`` and a link's address are shown only where both walks show them.

Text is judged on the light canvas and, where a ``color-scheme`` admits dark, on the dark one
too: hidden on either is hidden. A scheme not understood admits dark.

Residual risk: only inline styles and single-class, single-id, single-tag or ``:root`` stylesheet
rules are evaluated, those of an ``@media`` block as a second reading of the sheet where its
condition names ``prefers-color-scheme`` (``Sheet.views``): hidden in any reading is hidden. Content
hidden by a descendant selector, an at-rule or ``@media`` rule that names no colour scheme, external
stylesheet, the user agent's own colours or a client that forces dark mode is kept; a
``color-scheme`` in such a rule only makes the document dark. Contrast is judged on one exact
composite with one rounding, where a renderer rounds each layer: under many stacked translucent
layers the shown colour can sit a few 8-bit steps from it. Past a fixed grid a faded layer is
rounded outward onto it (its range only widens) and a blended colour onto it inside its 8-bit step,
so the work per element stays bounded. Two translucent colours over each other are composed to 8
bits. Sizes, scales and opacities are multiplied down the tree, ``all: inherit`` included, from each
number's nearest double and rounded down, and blurs are added up; offsets are not summed. A clipped
box or line is judged by its declared size alone, not against its font, and only where it is
declared; one sized in ``%`` is not judged.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Set
from dataclasses import dataclass, field, replace
from fractions import Fraction
from html import unescape
from html.entities import html5
from typing import Any, Final, NamedTuple

from lxml import etree

from mailferret.content.charset import decode_text
from mailferret.content.css import (
    ALL_NAMES,
    BLUR_PX,
    BLURRED,
    CANVAS_TEXT,
    CURRENT,
    FILL_INITIAL,
    INHERITED,
    LINK_DEFAULT,
    MATH_VARS,
    MEDIUM,
    NO_FADE,
    NO_ZOOM,
    ONE,
    REVERT_SIZE,
    SMALLER,
    UNKNOWN,
    VISITED_DEFAULT,
    WHITE,
    Backdrop,
    Backdrops,
    ColorValue,
    Declarations,
    Exact,
    Expired,
    Fade,
    Flag,
    FontSize,
    Props,
    Scope,
    Shade,
    Sheet,
    Sized,
    Style,
    Zoom,
    admits_dark,
    admits_only_dark,
    backdrops,
    blend,
    custom_name_sets,
    custom_properties,
    empty_size,
    evaluate,
    has_unmarked_controls,
    is_system_text,
    legacy_color,
    light_text,
    mark_controls_in_math,
    media_attribute,
    normalize,
    parse_declarations,
    parse_media_stylesheet,
    parse_stylesheet,
    selects_dark,
    settle,
    sized,
    spaced_apart,
    spacing_px,
    svg_transform,
    too_small,
)
from mailferret.content.css_judge import (
    Element,
    Key,
    Target,
    Verdicts,
    browser_sheet,
    browser_style,
    judge_element,
    may_read_attributes,
    reads_alike,
    selector_keys,
)
from mailferret.content.hoisting import BENIGN_CLOSE as _BENIGN_CLOSE
from mailferret.content.hoisting import (
    FORMATTING,
    LIBXML2_MODELLED,
    MARKERS,
    VOID,
    closed_elements,
    early_closes,
    libxml2_closes,
)
from mailferret.content.hoisting import KNOWN_TAGS as _KNOWN_TAGS
from mailferret.content.invisible import clean_text, strip_invisible
from mailferret.content.truncate import truncate_chars, truncate_text_bytes
from mailferret.limits import (
    CHECK_INTERVAL,
    HTML_ALT_CHARS,
    HTML_BUDGET_FACTOR,
    HTML_STYLE_CHARS,
    HTML_URL_CHARS,
    MAX_BACKDROP_COLOURS,
    MAX_REOPEN_RUN,
    MAX_REOPENED,
    REOPEN_BASE,
    REOPEN_WORK,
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
_CLONE_CACHE: Final = 4096
_OVERFLOW: Final = object()
# A browser opens no reopened formatting element inside a table or its cells, nor around them.
_NO_REOPEN: Final = MARKERS | frozenset(
    {"table", "tbody", "thead", "tfoot", "tr", "colgroup", "col"}
)
# Attributes that give a formatting element no presentation of its own.
_INERT_ATTRS: Final = frozenset(
    {"name", "title", "lang", "dir", "face", "size", "target", "rel", "type"}
)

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
        self.inked = 0  # how many times text, or an image, was shown
        self.full = False
        # Muted text is written to ``parts`` as any other, and left out of ``shown``.
        self.muted = False
        self.shown: list[str] = []
        self.dropped = False
        self._gap = ""  # a muted separator, so that the text on either side is not joined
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
        if self._deferred and not self.muted:  # muted text does not use up a cell separator
            self._push(self._deferred)
            self._deferred = ""
        room = self._budget - self.length
        if len(text) > room:
            text = text[: max(room, 0)]
            self.full = True
        if text:
            self._push(text)
            self._line_start = text.endswith("\n")
            self.inked += not text.isspace()
        if self.length >= self._budget:
            self.full = True

    def _push(self, text: str) -> None:
        self.parts.append(text)
        self.length += len(text)
        if self.muted:
            if not text.isspace():
                self.dropped = True
            elif "\n" not in self._gap:
                self._gap = text
            return
        if self._gap:
            if self.shown and not (text[0].isspace() or self.shown[-1][-1].isspace()):
                self.shown.append(self._gap)
            self._gap = ""
        self.shown.append(text)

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


_ON_WHITE: Final = backdrops(((WHITE, WHITE),))


def _plain(background: ColorValue) -> Backdrops | None:
    """``Backdrops`` for none (white), a colour or a set of colours; ``None`` for anything else."""
    if background is None:
        return _ON_WHITE
    if isinstance(background, tuple) and len(background) == 3:
        colour = (background[0], background[1], background[2])
        return backdrops(((colour, colour),))
    if isinstance(background, frozenset):
        return backdrops((colour, colour) for colour in background)
    return None


def _camouflaged(
    color: ColorValue,
    background: ColorValue,
    dark: bool = False,
    dark_only: bool = False,
    canvas_dark: bool = False,
    canvas_may_be_dark: bool = False,
    *,
    fade: Exact = ONE,
    dimmed: Backdrops | str | None = None,
    dimmed_canvas: bool = False,
    judge: Backdrops | None = None,
) -> bool:
    """Text too faint on its backdrop to read (``faint``), an unset text colour being black and
    an unset background white. The text is composited first: its own alpha times ``fade``, the
    opacity of every group above it, over the backdrop; where a translucent group paints the
    backdrop, ``dimmed`` holds each backdrop colour as painted and as shown. ``judge`` is
    ``background`` built for judging, if the caller has it.

    Where the scheme admits dark and no light (``dark_only``) an unset colour (and a link's
    default) is ``UNKNOWN`` over a declared backdrop, and over none unless the element shares the
    document's dark canvas (``canvas_dark``) unfaded; a system colour is ``UNKNOWN`` over any.
    CanvasText is ``UNKNOWN`` wherever the scheme admits dark (``dark``). Over no backdrop where
    the canvas may be dark (``canvas_may_be_dark``), which is not white, every other colour is
    ``UNKNOWN`` too, as is a faded backdrop painted over it. Fails closed: a colour declared but
    not evaluated, a backdrop that is ``currentcolor``, an image without a fallback or otherwise
    not evaluated, and translucent text over anything but a plain colour. Over several colours
    (gradient stops, a fallback) the text must show on all.
    """
    if isinstance(color, frozenset):
        return any(
            _camouflaged(
                c,
                background,
                dark,
                dark_only,
                canvas_dark,
                canvas_may_be_dark,
                fade=fade,
                dimmed=dimmed,
                dimmed_canvas=dimmed_canvas,
                judge=judge,
            )
            for c in color
        )
    if dark_only and (color is None or color in (LINK_DEFAULT, VISITED_DEFAULT)):
        return background is not None or not canvas_dark or fade != 1 or dimmed is not None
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
    alpha = fade * Fraction(text[3], 255) if len(text) == 4 else fade
    table: Backdrops | None
    if dimmed is None:
        table = judge or _plain(background)  # a raw translucent backdrop is never judged
    elif isinstance(dimmed, str) or (dimmed_canvas and (canvas_dark or canvas_may_be_dark)):
        return True
    else:
        table = dimmed
    return table is None or table.faint((text[0], text[1], text[2]), alpha)


@dataclass(frozen=True, slots=True)
class _State:
    """Inherited presentation: a child can override colour, size and visibility."""

    background: ColorValue = None
    color: ColorValue = None
    fill: ColorValue = None  # the SVG fill
    tiny: bool = False
    invisible: bool = False
    size: Sized = MEDIUM  # the font size, from every size above multiplied in
    root_size: Sized = MEDIUM  # ... of the root, which ``rem`` reads
    scale: Fraction = ONE  # every scale above and at this element, multiplied
    own_zoom: Zoom = NO_ZOOM  # what this element declares, which ``inherit`` applies again
    small: bool = False  # ``size`` and ``scale`` together are too small to read
    clipping: bool = False  # this element or one above clips what overflows it
    leading: bool = False  # the line height is half an em or less
    indent: bool = False  # ``text-indent`` moves a line back
    letters: bool = False  # letter spacing overlaps glyphs or pushes them apart
    words: bool = False  # ... word spacing
    # the letter spacing in pixels, judged at each font size; ``None`` where not known
    letter_px: Fraction | None = Fraction(0)
    word_px: Fraction | None = Fraction(0)  # ... word spacing
    spaced: bool = False  # either is out of its range in ems at this font size
    svg: bool = False  # inside <svg>, outside any foreignObject
    svg_text: bool = False  # inside <text>: the only place SVG draws character data
    scope: Scope | None = None  # the custom properties in effect
    text_fill: ColorValue = None  # -webkit-text-fill-color
    dark: bool = False  # a colour scheme that admits dark is declared here or above
    dark_only: bool = False  # ... one that admits no light
    canvas_dark: bool = False  # the root admits no light and no element since declared a scheme
    canvas_may_be_dark: bool = False  # a <meta>, the root or a rule not modelled admits no light
    own_layer: ColorValue = None  # the background this element paints, which a child may inherit
    # Where dark is preferred, an element whose scheme admits dark (``dark``) uses it: the
    # canvas may be dark (``night_may_be_dark``), surely so and shared (``night_canvas_dark``),
    # and the backdrop may be unknown where it is known in light (``night_unknown``).
    night_canvas_dark: bool = False
    night_may_be_dark: bool = False
    night_unknown: bool = False
    fade: Fraction = (
        ONE  # the opacity of every group above and at this element, multiplied, settled
    )
    fill_fade: Fraction = ONE  # fill-opacity, multiplied down the tree
    own_fade: Fade = NO_FADE  # what this element declares, which ``inherit`` applies again
    blur: Fraction = Fraction(0)  # every ``filter`` blur above and at this element, added up
    dimmed: Backdrops | str | None = None  # once a faded group paints a backdrop
    dimmed_canvas: bool = False  # ... starting from the canvas
    dimmed_light: bool = False  # ... from a backdrop known only in light, so unknown at night
    judge: Backdrops | None = None  # ``background`` built for judging; built on demand if None
    alt: tuple[_State, ...] = ()  # other contexts this element may sit in; hidden in any is hidden
    # the same element read under each ``Sheet.views`` reading, in their order; hidden in any is
    # hidden
    views: tuple[_State, ...] = ()
    # ``soft_hidden`` once judged: every text node and tail under the element asks again
    verdict: list[bool] = field(default_factory=list, init=False, compare=False, repr=False)

    @property
    def soft_hidden(self) -> bool:
        if not self.verdict:
            self.verdict.append(any(other._soft for other in self._readings))
        return self.verdict[0]

    @property
    def _readings(self) -> tuple[_State, ...]:
        """This state, its other contexts, and each of those read under every reading."""
        contexts = (self, *self.alt)
        return (*contexts, *(view for context in contexts for view in context.views))

    @property
    def garbled(self) -> bool:
        """Its characters cannot be read, though an image or a link it holds can be seen."""
        return any(other._garbled for other in self._readings)

    @property
    def _garbled(self) -> bool:
        return self.letters or self.words or self.spaced or (self.clipping and self.leading)

    @property
    def _soft(self) -> bool:
        if self.tiny or self.invisible or (self.svg and not self.svg_text):
            return True
        if self.small or (self.clipping and self.indent) or self.blur > BLUR_PX:
            return True
        if self._faint(
            self.background,
            self.dark_only,
            self.canvas_dark,
            self.canvas_may_be_dark,
            self.dimmed,
        ):
            return True
        return self.dark and self._faint(
            UNKNOWN if self.night_unknown else self.background,
            True,
            self.night_canvas_dark,
            self.night_may_be_dark,
            UNKNOWN if self.dimmed_light and self.dimmed is not None else self.dimmed,
        )

    def _faint(
        self,
        background: ColorValue,
        dark_only: bool,
        canvas_dark: bool,
        may_be_dark: bool,
        dimmed: Backdrops | str | None = None,
    ) -> bool:
        """Whether some text colour is too faint to read, with the backdrop, faded backdrop and
        scheme of one preference (light, or dark)."""

        def judge(color: ColorValue, fade: Fraction) -> bool:
            return _camouflaged(
                color,
                background,
                self.dark,
                dark_only,
                canvas_dark,
                may_be_dark,
                fade=fade,
                dimmed=dimmed,
                dimmed_canvas=self.dimmed_canvas,
                judge=self.judge if background is self.background else None,
            )

        return (
            judge(self.color, self.fade)
            or (  # SVG text without a fill is black
                (self.svg_text or self.fill is not None)
                and judge(_BLACK if self.fill is None else self.fill, self.fade * self.fill_fade)
            )
            or (self.text_fill is not None and judge(self.text_fill, self.fade))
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
class _Reopened:
    """The formatting elements a browser opens again at the next text, as runs outermost first,
    each with the key that tells it from another run of the same elements."""

    runs: list[tuple[Any, tuple[Any, ...]]] = field(default_factory=list)
    full: bool = False  # more runs than can be followed: all that follows is hidden
    muted: bool = False  # a refused element that styles nothing else is opened again
    cache: dict[Any, tuple[tuple[Any, ...], bool, bool]] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.runs) or self.full


@dataclass(slots=True)
class _Walk:
    sheet: Sheet
    writer: _Writer
    flags: _Flags
    link_colors: tuple[ColorValue, ...] = ()  # the <body> link, vlink and alink attributes
    pre_depth: int = 0
    lists: list[list[Any]] = field(default_factory=list)
    rows: list[list[int | None]] = field(default_factory=list)
    links: list[tuple[str | None, int, int, bool, int, bool]] = field(default_factory=list)
    carries: dict[Any, _Carry] = field(default_factory=dict)
    pending: dict[Any, _State] = field(default_factory=dict)  # may be hoisted at its end
    source: str = ""
    original: str | None = None
    root: Any = None
    expired: Callable[[], bool] | None = None
    early: dict[Any, list[Any]] | None = None  # closed early per the source; None: not known
    early_read: bool = False
    reopen_map: dict[Any, list[Any]] | None = None  # closed without an end tag; None: not known
    closed: frozenset[Any] | None = None  # formatting elements the source closes, if read
    reopened: _Reopened = field(default_factory=_Reopened)
    shelved: dict[Any, _Reopened] = field(default_factory=dict)  # per open table cell and the like
    pending_reopen: dict[Any, tuple[Any, ...]] = field(default_factory=dict)
    # per parent, the formatting elements libxml2 closed early that a browser keeps open
    hoisted: dict[Any, list[Any]] = field(default_factory=dict)
    dangling: dict[Any, tuple[Any, ...]] = field(default_factory=dict)
    entered: int = 0
    reopen_work: int = 0
    clones: dict[tuple[Any, _State], tuple[bool, bool, _State]] = field(default_factory=dict)
    # A refused var() only mutes: all else is read and recorded as without it. So the refusal is
    # collected beside the classifications, never held in a ``_State``, which is compared.
    refused: bool = False
    muted: set[Any] = field(default_factory=set)  # elements that show nothing, nor what they hold
    muted_after: set[Any] = field(default_factory=set)  # parents whose later children show nothing
    withheld: Set[Any] = frozenset()  # elements the witness withholds, read as refused
    written: Mapping[Any, tuple[tuple[str, str], ...]] = field(default_factory=dict)  # _Judged
    # where the tree is walked twice: each element's place in it, what the walk of the browser's
    # reading records as shown, and what the other walk may show
    index: Mapping[Any, int] = field(default_factory=dict)
    record: dict[tuple[int, str], str] | None = None
    browser: Mapping[tuple[int, str], str] | None = None

    def unshown(self, el: Any, slot: str, value: str) -> bool:
        """Record that ``value`` is shown, or say that a browser's reading did not show it."""
        if self.record is not None and not self.writer.muted:
            self.record[(self.index[el], slot)] = value
        return self.browser is not None and self.browser.get((self.index[el], slot)) != value

    def text(
        self, raw: str, soft: bool, garbled: bool = False, at: tuple[Any, str] | None = None
    ) -> None:
        """Write character data; garbled whitespace still parts the words around it. ``at`` is
        the element and slot it comes from."""
        if not raw:
            return
        if soft or (garbled and raw.strip()):
            if raw.strip():
                self.flags.hidden = True
            return
        muted = self.writer.muted
        if at is not None and raw.strip() and self.unshown(*at, raw):
            self.writer.muted = True
        if self.pre_depth:
            self.writer.pre(raw)
        else:
            self.writer.text(raw)
        self.writer.muted = muted


# What the user agent's own sheet shrinks text by, below any presentation attribute.
_AGENT_SIZES: Final = {
    "small": FontSize(factor=SMALLER),
    "sub": FontSize(factor=SMALLER),
    "sup": FontSize(factor=SMALLER),
    "h5": FontSize(factor=Fraction(83, 100)),
    "h6": FontSize(factor=Fraction(67, 100)),
    "rt": FontSize(factor=Fraction(1, 2)),
}
_LEGACY_SIZE: Final = re.compile(r"[\t\n\f\r ]*([+-]?)(\d+)")
_LEGACY_PX: Final = (10, 13, 16, 18, 24, 32, 48)


def _legacy_size(value: str) -> FontSize | None:
    """A ``<font size>`` as HTML reads it: 1 to 7, or relative to 3."""
    match = _LEGACY_SIZE.match(value)
    if match is None:
        return None
    sign, digits = match.groups()
    number = int(digits) if len(digits) <= 2 else 99  # any larger number clamps the same
    if sign:
        number = 3 + number if sign == "+" else 3 - number
    return FontSize(px=Fraction(_LEGACY_PX[min(max(number, 1), 7) - 1]))


def _attribute_style(el: Any) -> Style:
    """Presentation attributes (``bgcolor``, ``<font color>``, ``<body text>``), weaker than CSS."""
    attrs = el.attrib
    background = legacy_color(attrs.get("bgcolor", "")) if "bgcolor" in attrs else None
    color = None
    if el.tag == "font" and "color" in attrs:
        color = legacy_color(attrs.get("color", ""))
    elif el.tag == "body" and "text" in attrs:
        color = legacy_color(attrs.get("text", ""))
    size = _AGENT_SIZES.get(el.tag)
    if el.tag == "font" and "size" in attrs:
        size = _legacy_size(attrs.get("size", "")) or size
    return Style(
        normal=Props(
            color=color,
            background=background,
            image=bool(attrs.get("background", "").strip()),
            size=size,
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
        behind: frozenset[Shade]
        if inherited is None:
            behind = frozenset({WHITE})
        elif isinstance(inherited, tuple) and len(inherited) == 3:
            behind = frozenset({(inherited[0], inherited[1], inherited[2])})
        elif isinstance(inherited, frozenset):
            behind = inherited
        else:
            return UNKNOWN
        if len(declared.overlays) * len(behind) > MAX_BACKDROP_COLOURS:
            return UNKNOWN
        colours.update(blend(overlay, base) for overlay in declared.overlays for base in behind)
        if declared.clear:
            colours.update(behind)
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
    """One context, read under the style sheet and under each of its readings."""
    structural, hidden, state = _classify_view(el, walk, inherited, walk.sheet)
    if structural or not inherited.views:
        return structural, hidden, state
    twins = []
    for view, twin in zip(walk.sheet.views.values(), inherited.views, strict=True):
        _, other_hidden, other = _classify_view(el, walk, twin, view)
        hidden = hidden or other_hidden
        twins.append(other)
    return False, hidden, replace(state, views=tuple(twins))


def _classify_view(
    el: Any, walk: _Walk, inherited: _State, sheet: Sheet
) -> tuple[bool, bool, _State]:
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
    style = style.merge(sheet.style_for(tag, classes, ident))
    if declarations:
        style = style.merge(evaluate(declarations, scope))
    walk.refused = walk.refused or style.refused or el in walk.withheld
    hidden = hidden or style.hidden or (tag in ("svg", "foreignobject") and style.empty)
    dark = inherited.dark or style.dark
    dark_only = inherited.dark_only or style.dark_only
    if el.getparent() is None and style.scheme_set:  # the root's own scheme beats the <meta>
        canvas_dark = style.dark_only and not style.scheme_light and not sheet.scheme
        may_be_dark = (
            style.dark_only
            or sheet.dark_only
            or (inherited.canvas_may_be_dark and style.scheme_reset)
        )
        night_canvas_dark = style.dark and not style.keeps_light and not sheet.scheme
        night_may_be_dark = (
            style.dark or sheet.admits_dark or (inherited.night_may_be_dark and style.scheme_reset)
        )
    else:
        canvas_dark = inherited.canvas_dark and not style.scheme_set
        may_be_dark = inherited.canvas_may_be_dark
        night_canvas_dark = inherited.night_canvas_dark and not style.scheme_set
        night_may_be_dark = inherited.night_may_be_dark
    declared = inherited.own_layer if style.background == INHERITED else style.background
    background = _backdrop(style, declared, inherited.background, may_be_dark, dark_only)
    night = background
    if inherited.night_unknown or (night_may_be_dark, dark) != (may_be_dark, dark_only):
        night = _backdrop(
            style,
            declared,
            UNKNOWN if inherited.night_unknown else inherited.background,
            night_may_be_dark,
            dark,
        )
    own_fade = style.fade.resolve(inherited.own_fade)
    fade, fill_fade = inherited.fade, inherited.fill_fade
    blur = inherited.blur
    if own_fade is not NO_FADE:
        fade, fill_fade = settle(fade * own_fade.group), settle(fill_fade * own_fade.fill)
        blur = min(blur + own_fade.blur, BLURRED)
    dimmed, dimmed_canvas = inherited.dimmed, inherited.dimmed_canvas
    dimmed_light = inherited.dimmed_light and dimmed is not None
    if fade != 1 and declared is not None and declared != "transparent":
        dimmed, dimmed_canvas = _dim(declared, inherited, fade)
        dimmed_light = dimmed_light or inherited.night_unknown
    color = inherited.color if style.color in (None, INHERITED) else style.color
    if tag == "a" and "href" in attrs and style.color is None:
        color = _link_color(color, walk.link_colors)
    fill = inherited.fill if style.fill in (None, INHERITED) else style.fill
    if style.fill == FILL_INITIAL:
        fill = _BLACK if in_svg else None  # unset is black for svg text below
    text_fill = inherited.text_fill if style.text_fill in (None, INHERITED) else style.text_fill
    tiny = _resolve(style.tiny, inherited.tiny)
    invisible = _resolve(style.invisible, inherited.invisible)
    declared_size = style.size
    if declared_size is REVERT_SIZE:
        declared_size = _AGENT_SIZES.get(tag)
    size = sized(declared_size, inherited.size, inherited.root_size)
    own_zoom = style.zoom.resolve(inherited.own_zoom)
    scale = inherited.scale
    if own_zoom is not NO_ZOOM:
        scale = settle(scale * own_zoom.group)
    small = inherited.small
    if size is not inherited.size or scale is not inherited.scale:
        small = too_small(size, scale)
    root_size = size if el.getparent() is None else inherited.root_size
    letter_px = spacing_px(style.letter_length, size[0], root_size[0], inherited.letter_px)
    word_px = spacing_px(style.word_length, size[0], root_size[0], inherited.word_px)
    spaced = inherited.spaced
    if (letter_px, word_px, size) != (inherited.letter_px, inherited.word_px, inherited.size):
        spaced = spaced_apart(letter_px, word_px, size[0])
    svg = in_svg and tag != "foreignobject"
    svg_text = svg and (inherited.svg_text or tag in _SVG_TEXT)
    return (
        False,
        hidden,
        _State(
            background=background,
            color=color,
            fill=fill,
            tiny=tiny,
            invisible=invisible,
            size=size,
            root_size=root_size,
            scale=scale,
            own_zoom=own_zoom,
            small=small,
            clipping=inherited.clipping or style.clipped,
            leading=_resolve(style.leading, inherited.leading),
            indent=_resolve(style.indent, inherited.indent),
            letters=_resolve(style.letters, inherited.letters),
            words=_resolve(style.words, inherited.words),
            letter_px=letter_px,
            word_px=word_px,
            spaced=spaced,
            svg=svg,
            svg_text=svg_text,
            scope=scope,
            text_fill=text_fill,
            dark=dark,
            dark_only=dark_only,
            canvas_dark=canvas_dark,
            canvas_may_be_dark=may_be_dark,
            own_layer=declared,
            night_canvas_dark=night_canvas_dark,
            night_may_be_dark=night_may_be_dark,
            night_unknown=night == UNKNOWN,
            fade=fade,
            fill_fade=fill_fade,
            own_fade=own_fade,
            blur=blur,
            dimmed=dimmed,
            dimmed_canvas=dimmed_canvas,
            dimmed_light=dimmed_light,
            judge=None
            if dimmed is not None
            else inherited.judge
            if background is inherited.background
            else _plain(background),
        ),
    )


def _backdrop(
    style: Style, declared: ColorValue, behind: ColorValue, may_be_dark: bool, dark_only: bool
) -> ColorValue:
    """The backdrop an element's text sits on, given the one ``behind`` it and one preference's
    canvas and scheme."""
    if style.background == INHERITED and _opaque_layer(declared):
        background = behind  # painting the same colour again shows the same
    else:
        background = _resolve_backdrop(declared, behind, may_be_dark)
    if may_be_dark and behind is None and style.bare_image:
        background = UNKNOWN  # an unfetched image shows the canvas
    if dark_only and style.scheme_bg:
        background = UNKNOWN
    return background


def _layers(declared: ColorValue) -> list[tuple[Shade, int] | None] | None:
    """A declared backdrop as its alternatives: a colour and its alpha in 255ths, or ``None``
    where it leaves what is behind; ``None`` for one that is not a plain colour or set of them."""
    if isinstance(declared, tuple):
        alpha = declared[3] if len(declared) == 4 else 255
        return [((declared[0], declared[1], declared[2]), alpha)]
    if isinstance(declared, frozenset):
        return [(colour, 255) for colour in declared]
    if isinstance(declared, Backdrop):
        layers: list[tuple[Shade, int] | None] = [(c, 255) for c in declared.opaque]
        layers += [((r, g, b), a) for r, g, b, a in declared.overlays]
        return [*layers, None] if declared.clear else layers
    return None


def _dim(declared: ColorValue, inherited: _State, fade: Fraction) -> tuple[Backdrops | str, bool]:
    """The backdrop a layer painted inside translucent groups (``fade``) leaves, each colour as
    painted and as shown (``Backdrops.under``). ``UNKNOWN`` where the layer or what is behind is
    not a plain colour, or past L-46."""
    on_canvas = inherited.dimmed_canvas
    if isinstance(inherited.dimmed, str):
        return UNKNOWN, on_canvas
    below = inherited.dimmed
    if below is None:
        on_canvas = inherited.background is None
        below = inherited.judge or _plain(inherited.background)
        if below is None:
            return UNKNOWN, on_canvas
    layers = _layers(declared)
    if layers is None or len(below.layers) * len(layers) > MAX_BACKDROP_COLOURS:
        return UNKNOWN, on_canvas
    return below.under(layers, fade), on_canvas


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
    _read_early(walk)
    return chain if walk.early is None else walk.early.get(el)


def _read_early(walk: _Walk) -> None:
    if walk.early_read:
        return
    reopened: dict[Any, list[Any]] = {}
    walk.early = early_closes(walk.source, walk.root, walk.expired, walk.original, reopened)
    walk.reopen_map = None if walk.early is None else reopened
    walk.early_read = True


def _closed_in(
    source: str, root: Any, expired: Callable[[], bool] | None, original: str | None
) -> frozenset[Any]:
    try:
        return closed_elements(source, root, expired, original)
    except Expired:
        raise
    except Exception:
        return frozenset()


class _Replay(NamedTuple):
    """What ``_Walk`` reads of the source's tags, read ahead."""

    early: dict[Any, list[Any]] | None
    reopen_map: dict[Any, list[Any]] | None
    closed: frozenset[Any]


def _replay(
    source: str, root: Any, expired: Callable[[], bool] | None, original: str | None
) -> _Replay:
    reopened: dict[Any, list[Any]] = {}
    early = early_closes(source, root, expired, original, reopened)
    closed = _closed_in(source, root, expired, original)
    return _Replay(early, None if early is None else reopened, closed)


def _dangling(el: Any, walk: _Walk) -> tuple[Any, ...]:
    """The formatting elements below ``el`` that the tree shows open at its end, outermost first:
    those on its last-child chain with nothing after them, down to a table cell or the like: the
    ones a browser may open again, if the replay says they had no end tag. A run past
    ``MAX_REOPEN_RUN`` ends in ``_OVERFLOW``."""
    if el.tag in MARKERS or not len(el):
        return ()
    memo = walk.dangling
    path = [el]
    while path[-1] not in memo:
        node = path[-1]
        last = node[-1] if len(node) else None
        if (
            last is None
            or not isinstance(last.tag, str)
            or last.tail
            or last.tag in MARKERS
            or len(path) >= _MAX_CHAIN
        ):
            memo[node] = ()
            break
        path.append(last)
    for index in range(len(path) - 2, -1, -1):
        last, below = path[index + 1], memo[path[index + 1]]
        if last.tag not in FORMATTING:
            memo[path[index]] = below
        elif len(below) < MAX_REOPEN_RUN:
            memo[path[index]] = (last, *below)
        else:
            memo[path[index]] = (last, *below[: MAX_REOPEN_RUN - 1], _OVERFLOW)
    return memo[el]


def _inert(el: Any, walk: _Walk) -> bool:
    """A formatting element that styles nothing."""
    attrs = el.attrib
    if el.tag == "a" and "href" in attrs:
        return False
    if any(name not in _INERT_ATTRS and name not in ("class", "id") for name in attrs):
        return False
    classes = [c.lower() for c in attrs.get("class", "").split()]
    ident = attrs.get("id")
    name = ident.lower() if ident else None
    return all(
        sheet.style_for(el.tag, classes, name) == Style()
        for sheet in (walk.sheet, *walk.sheet.views.values())
    )


def _unclosed(walk: _Walk, candidates: Iterable[Any]) -> tuple[Any, ...]:
    """Of formatting elements a browser may open again, those the source does not show closed;
    all of them where it cannot be read."""
    if walk.closed is None:
        walk.closed = _closed_in(walk.source, walk.root, walk.expired, walk.original)
    return tuple(e for e in candidates if e not in walk.closed)


def _activate(el: Any, walk: _Walk, candidates: tuple[Any, ...]) -> None:
    """``el`` has ended: the formatting elements in it that a browser closed without their end
    tag are opened again at the next text, in every context but a table cell. Only the source
    replay tells that from an end tag; where it is not trusted, each of them is read as opened."""
    _read_early(walk)
    if _OVERFLOW in candidates:
        walk.reopened.full = True
        return
    if walk.reopen_map is None:
        _register(walk, _unclosed(walk, candidates))
        return
    _register(walk, tuple(e for e in walk.reopen_map.get(el, ()) if e in candidates))


def _sheet_refuses(el: Any, walk: _Walk) -> bool:
    classes = [c.lower() for c in el.attrib.get("class", "").split()]
    ident = el.attrib.get("id")
    style = walk.sheet.style_for(el.tag, classes, ident.lower() if ident else None)
    return style.refused or el in walk.withheld


def _register(walk: _Walk, run: tuple[Any, ...]) -> None:
    kept = []
    for element in run:
        if not _inert(element, walk):
            kept.append(element)
        elif _sheet_refuses(element, walk):
            walk.reopened.muted = True
    run = tuple(kept)
    if not run:
        return
    key = tuple(
        (e.tag, tuple(sorted(e.attrib.items())), walk.written.get(e), e in walk.withheld)
        for e in run
    )
    reopened = walk.reopened
    if any(key == other for other, _ in reopened.runs):
        return
    if len(reopened.runs) >= MAX_REOPENED:
        reopened.full = True
        return
    reopened.runs.append((key, run))
    reopened.cache.clear()


def _clone(walk: _Walk, run: tuple[Any, ...], key: Any, state: _State) -> tuple[bool, bool, _State]:
    """Where a run of reopened elements puts what follows: (hidden, refused, the state inside the
    last)."""
    cached = walk.clones.get((key, state))
    if cached is not None:
        return cached
    inside = state
    hidden = False
    walk.refused = False
    walk.reopen_work += len(run)
    for node in run:
        structural, hidden, inner = _classify(node, walk, inside)
        if hidden:
            break
        inside = inside if structural else inner
    if len(walk.clones) >= _CLONE_CACHE:
        walk.clones.clear()
    walk.clones[(key, state)] = result = hidden, walk.refused, inside
    return result


def _over_budget(walk: _Walk) -> bool:
    return walk.reopen_work > REOPEN_WORK * walk.entered + REOPEN_BASE


def _inject(walk: _Walk, inherited: _State) -> tuple[tuple[_State, ...], bool, bool]:
    """The contexts the reopened elements put an element in, besides its parent's: inside each run
    alone and inside all of them, as a later end tag may close any. Then whether one of them
    hides, and whether one is refused."""
    reopened = walk.reopened
    if _over_budget(walk):
        reopened.full = True
    if reopened.full:
        return (), True, False
    found = reopened.cache.get(inherited)
    if found is not None:
        return found
    primary = replace(inherited, alt=())
    contexts: list[_State] = []
    whole = primary
    forced = refused = False
    for key, run in reopened.runs:
        hidden, alone, inside = _clone(walk, run, key, primary)
        more, together, whole = _clone(walk, run, key, whole)
        refused = refused or alone or together
        if hidden or more:
            forced = True
            break
        contexts.append(replace(inside, alt=()))
    if not forced:
        contexts.append(replace(whole, alt=()))
    unique = tuple(dict.fromkeys(c for c in contexts if c != primary))
    result = ((), True, refused) if forced else (unique, False, refused)
    reopened.cache[inherited] = result
    return result


def _release(el: Any, walk: _Walk) -> None:
    """``el`` and what it holds are skipped: the formatting elements in it that libxml2 closed
    early, and a browser keeps open until ``el`` ends, are opened again after it."""
    if el.tag in MARKERS or not len(el):
        return
    _read_early(walk)
    if walk.reopen_map is not None:  # the end of any element in it closes some of them
        for node in el.iter():
            if closed := walk.reopen_map.get(node):
                _register(walk, tuple(dict.fromkeys(closed)))
    elif found := [e for e in el.iterdescendants(*FORMATTING)]:
        _register(walk, _unclosed(walk, found))


def _schedule(el: Any, walk: _Walk, skipped: bool) -> None:
    if skipped:
        _release(el, walk)
    candidates = _dangling(el, walk)
    if not candidates:
        return
    if skipped:
        _activate(el, walk, candidates)
    else:
        walk.pending_reopen[el] = candidates


def _muted(el: Any, walk: _Walk) -> bool:
    """Whether ``el``, and the text after it, sit where a refusal reaches."""
    if not (walk.muted or walk.muted_after):
        return False
    parent = el.getparent()
    return parent in walk.muted or parent in walk.muted_after


def _enter(el: Any, walk: _Walk, stack: list[tuple[int, Any, _State]], inherited: _State) -> None:
    walk.entered += 1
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
    tag: str = el.tag
    muted = _muted(el, walk)
    if carry is not None and carry.hidden:
        walk.flags.hidden = True
        _schedule(el, walk, True)
        return
    extra: tuple[_State, ...] = ()
    refused = False
    if walk.reopened and tag not in _NO_REOPEN:
        extra, forced, refused = _inject(walk, inherited)
        if forced:  # a browser has it inside a reopened element that hides
            walk.flags.hidden = True
            _schedule(el, walk, True)
            return
    walk.refused = False
    structural, hidden, state = _classify(el, walk, inherited)
    reopened_soft = reopened_garbled = False
    if not structural:
        walk.reopen_work += len(extra)
        for context in extra:  # the element and what it holds, inside the reopened elements
            _, other_hidden, other = _classify(el, walk, context)
            hidden = hidden or other_hidden
            reopened_soft = reopened_soft or other.soft_hidden
            reopened_garbled = reopened_garbled or other.garbled
    refused = refused or walk.refused or (walk.reopened.muted and tag not in _NO_REOPEN)
    if not structural:
        if hidden:
            if (chain := _chain(el, walk)) is not None:
                walk.carries[el.getparent()] = _Carry(state, True)
                _hold(el, walk, chain)
        elif el.getnext() is not None and not el.tail:
            walk.pending[el] = state
    if structural or hidden:
        if structural:
            walk.flags.structure = True
        else:
            walk.flags.hidden = True
        _schedule(el, walk, True)
        return
    if muted or refused:
        walk.muted.add(el)
        walk.flags.hidden = True
    _schedule(el, walk, False)
    if tag in MARKERS:
        walk.shelved[el] = walk.reopened
        walk.reopened = _Reopened()
    garbled = state.garbled or reopened_garbled
    inside: tuple[_State, ...] = ()
    forced = refused = False
    if walk.reopened:  # what the element holds sits inside the reopened elements too
        inside, forced, refused = _inject(walk, state)
        garbled = garbled or any(c.garbled for c in inside)
    quiet = el in walk.muted or refused or walk.reopened.muted  # its text, link and image
    # judged only where the element itself shows text, a link or an image
    soft = (bool(el.text) or tag in ("a", "img")) and (
        reopened_soft or forced or state.soft_hidden or any(c.soft_hidden for c in inside)
    )
    if tag == "details" and "open" not in el.attrib:
        _collapse_details(el, walk.flags)
    elif tag == "select":
        _collapse_select(el, walk.flags)
    elif tag == "switch" and state.svg:
        _collapse_switch(el, walk.flags)
    writer = walk.writer
    writer.muted = el in walk.muted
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
        walk.links.append((url, writer.length, len(writer.parts), garbled, writer.inked, quiet))
    elif tag == "img":
        writer.inked += not soft
        writer.muted = quiet
        alt = _WHITESPACE.sub(" ", el.get("alt", "")).strip()[:HTML_ALT_CHARS]
        if alt:
            walk.text(f" [image: {alt}] ", soft, at=(el, "alt"))
    writer.muted = quiet
    walk.text(el.text or "", soft, garbled, (el, "text"))
    stack.append((_EXIT, el, state))
    for child in reversed(el):
        stack.append((_ENTER, child, state))


def _hold(el: Any, walk: _Walk, chain: list[Any]) -> None:
    held = [e for e in chain if e.tag in FORMATTING]
    if held:
        walk.hoisted.setdefault(el.getparent(), []).extend(held)


def _carry_on(el: Any, walk: _Walk, state: _State) -> None:
    """Judge what libxml2 closed early under ``el`` as a browser would have it still open: the
    state of the innermost such element, hidden if it or any element above it is."""
    chain = _chain(el, walk)
    if chain is None:
        return
    hidden = False
    walk.refused = False
    for node in chain[1:]:
        structural, hidden, inner = _classify(node, walk, state)
        if hidden:
            break
        state = state if structural else inner
    walk.carries[el.getparent()] = _Carry(state, hidden)
    if walk.refused or el in walk.muted:
        walk.muted_after.add(el.getparent())
    _hold(el, walk, chain)


def _exit(el: Any, walk: _Walk) -> None:
    tag: str = el.tag
    writer = walk.writer
    if walk.carries:
        walk.carries.pop(el, None)
    state = walk.pending.pop(el, None)
    if state is not None:
        _carry_on(el, walk, state)
    if walk.shelved and el in walk.shelved:
        walk.reopened = walk.shelved.pop(el)
    if walk.pending_reopen:
        found = walk.pending_reopen.pop(el, None)
        if found is not None:
            _activate(el, walk, found)
    if walk.hoisted and el in walk.hoisted:  # kept open by a browser, closed with el
        held = walk.hoisted.pop(el)
        if tag not in MARKERS:
            if walk.reopen_map is None:
                _register(walk, _unclosed(walk, dict.fromkeys(held)))
            elif closed := walk.reopen_map.get(el):
                _register(walk, tuple(dict.fromkeys(closed)))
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
        url, start, index, garbled, inked, writer.muted = walk.links.pop()
        if url is None or (garbled and writer.inked == inked):
            return  # a link whose text cannot be read keeps its address for what else it shows
        label = "".join(writer.parts[index:]) if writer.length - start <= HTML_URL_CHARS else ""
        if walk.unshown(el, "url", url):  # recorded and compared whatever the label says
            walk.flags.hidden = True
            return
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
    withheld: Set[Any] = frozenset(),
    index: Mapping[Any, int] | None = None,
    record: dict[tuple[int, str], str] | None = None,
    browser: Mapping[tuple[int, str], str] | None = None,
    replayed: _Replay | None = None,
    written: Mapping[Any, tuple[tuple[str, str], ...]] | None = None,
) -> tuple[str, _Flags, bool]:
    """``replayed``: the source replay of this tree, read before the tree was changed."""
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
        withheld=withheld,
        index=index or {},
        record=record,
        browser=browser,
        written=written or {},
    )
    if replayed is not None:
        walk.early, walk.reopen_map, walk.closed = replayed
        walk.early_read = True
    schemes = [_meta_scheme(meta) for meta in root.iter("meta")]
    meta_dark_only = any(admits_only_dark(scheme) for scheme in schemes)
    meta_dark = any(admits_dark(scheme) for scheme in schemes)
    declared = [scheme for scheme in schemes if scheme.split()]
    first = _State(
        scope=Scope.root(blocked),
        dark=sheet.admits_dark or meta_dark,
        dark_only=sheet.dark_only or meta_dark_only,
        canvas_dark=meta_dark_only and not sheet.scheme,
        canvas_may_be_dark=meta_dark_only or sheet.dark_only,
        night_canvas_dark=bool(declared) and all(map(selects_dark, declared)) and not sheet.scheme,
        night_may_be_dark=meta_dark or sheet.admits_dark,
    )
    first = replace(first, views=(first,) * len(sheet.views))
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
            soft, garbled = state.soft_hidden, state.garbled
            quiet = _muted(el, walk)
            if walk.reopened:
                extra, forced, refused = _inject(walk, state)
                quiet = quiet or refused
                soft = soft or forced or any(c.soft_hidden for c in extra)
                garbled = garbled or any(c.garbled for c in extra)
            walk.writer.muted = quiet or walk.reopened.muted
            walk.text(el.tail or "", soft, garbled, (el, "tail"))
    walk.flags.hidden = walk.flags.hidden or walk.writer.dropped
    return "".join(walk.writer.shown), walk.flags, walk.writer.full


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
        prelude = media_attribute(style.get("media") or "")
        if prelude is None:
            parse_stylesheet(style.text or "", sheet.scope, expired, into=sheet)
        else:  # read as the block it is, not as part of the base
            parse_media_stylesheet(style.text or "", prelude, sheet.scope, expired, sheet)
    sheet.build_views(expired)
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
_ROOT_TAG: Final = re.compile(r"<(html|body)(?=[\t\n\f\r />])", re.IGNORECASE)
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


def _names(text: str) -> frozenset[str]:
    return frozenset(text.split())


_OPEN, _SELF_CLOSING, _DOUBTFUL = range(3)
_FOREIGN_ROOTS: Final = frozenset({"svg", "math"})
# Elements of svg and math whose children are HTML again.
_INTEGRATION: Final = frozenset(
    {"foreignobject", "desc", "title", "mi", "mo", "mn", "ms", "mtext", "annotation-xml"}
)
# HTML start tags that end svg or math (HTML5 13.2.6.5), and the end tags that do.
_BREAKOUT: Final = _names(
    """b big blockquote body br center code dd div dl dt em embed h1 h2 h3 h4 h5 h6 head hr i img
    li listing menu meta nobr ol p pre ruby s small span strong strike sub sup table tt u ul var
    font"""
)
_BREAKOUT_ENDS: Final = frozenset({"p", "br"})
_VOID_HTML5: Final = VOID | {"keygen", "image"}


def _rename(text: str) -> str:
    return _PAGE_END.sub("</x-", text)


def _tag_span(source: str, position: int) -> tuple[int, int, int]:
    """The index after the ``>`` of the tag whose name ends at ``position`` (the end of ``source``
    if it has none), read in the HTML5 states, how it ends, and where the blanks and slashes
    before the ``>`` begin: a ``/`` right before the ``>`` that no value holds closes the element
    itself; a ``/`` and blanks before it might, in a reading that differs from that of a
    browser."""
    while True:
        step = _TAG_STEP.match(source, position)
        if step is None or step.end() == position:
            return len(source), _OPEN, len(source)
        before = position
        position = step.end()
        if step.group(2):
            leading = step.group(1)
            if leading.endswith("/"):
                return position, _SELF_CLOSING, before
            return position, _DOUBTFUL if _SLASH_THEN_BLANKS.search(leading) else _OPEN, before


def _tag_end(source: str, position: int) -> tuple[int, int]:
    end, closing, _ = _tag_span(source, position)
    return end, closing


_COMMENT_END: Final = re.compile(r"--!?>")


def _comment_end(source: str, body: int) -> int:
    """The index after the comment whose text starts at ``body``, as HTML5 ends it: at ``>`` or
    ``->`` right there, else at ``-->`` or ``--!>``."""
    if source.startswith(">", body):
        return body + 1
    if source.startswith("->", body):
        return body + 2
    found = _COMMENT_END.search(source, body)
    return len(source) if found is None else found.end()


def _pieces(
    source: str, expired: Callable[[], bool] | None = None
) -> Iterator[tuple[str, bool, str, bool, int]]:
    """``source`` cut into pieces that join back to it, each with whether the page-end renaming
    covers it (a gap, a comment, a declaration, the text of a script or style, an end tag) and,
    for a tag, its name (else empty), whether it ends and how it closes. What a browser reads as
    the value of an attribute or as the text of a ``textarea`` or ``xmp`` is not a tag and is
    left whole; comments, declarations and anything not read as a plain tag are renamed
    throughout, as is the text of an element that a ``/`` and blanks before the ``>`` may close.
    A text element closed by a ``/`` right before the ``>`` starts no text.
    """
    position = 0
    size = len(source)
    turn = 0
    while position < size:
        turn += 1
        if expired is not None and turn % CHECK_INTERVAL == 0 and expired():
            raise Expired
        start = source.find("<", position)
        if start < 0:
            yield source[position:], True, "", False, _OPEN
            return
        yield source[position:start], True, "", False, _OPEN
        kind = source[start + 1 : start + 2]
        ending = kind == "/"
        name = _TAG_NAME.match(source, start + 1 + ending) if kind not in ("!", "?") else None
        if name is None:
            if kind == "!" and source.startswith("<!--", start):
                end = _comment_end(source, start + 4)
            elif kind in ("!", "?", "/"):
                stop = source.find(">", start)
                end = size if stop < 0 else stop + 1
            else:
                end = start + 1  # a "<" that is character data
            yield source[start:end], True, "", False, _OPEN
            position = end
            continue
        position, closing = _tag_end(source, name.end())
        lower = name.group().lower()
        yield source[start:position], ending or "<" in name.group(), lower, ending, closing
        if not ending and lower in _TEXT_ELEMENTS and closing != _SELF_CLOSING:
            found = _TEXT_ELEMENTS[lower].search(source, position)
            stop = size if found is None else found.start()
            doubtful = lower in _NOT_SHOWN or closing == _DOUBTFUL
            yield source[position:stop], doubtful, "", False, _OPEN
            position = stop


def _unend(source: str, expired: Callable[[], bool] | None = None) -> str:
    """Rename every ``</body`` and ``</html`` end tag, so libxml2 ignores it.

    libxml2 honours them wherever they stand: it closes every open element and moves what follows
    out of them, where a browser ignores them for the open elements and keeps a hidden one
    hidden. Ending the page at its end changes nothing, and the renamed tags cannot join with
    their neighbours into an end tag again. What a piece is read as is told in ``_pieces``.
    """
    if _PAGE_END.search(source) is None:
        return source
    return "".join(
        _rename(text) if rename else text for text, rename, *_ in _pieces(source, expired)
    )


def _without_slash(tag: str) -> str:
    """A start tag without the slashes and blanks that no attribute holds before its ``>``."""
    name = _TAG_NAME.match(tag, 1)
    if name is None:
        return tag
    _, closing, leading = _tag_span(tag, name.end())
    return tag[:leading] + ">" if closing == _SELF_CLOSING else tag


class _Foreign:
    """Where a start tag sits in a browser: in svg or math, or in HTML. A doubt reads as HTML."""

    def __init__(self) -> None:
        self.stack: list[str] = []  # open elements in svg or math, and the HTML integration points
        self.count: dict[str, int] = {}

    def __bool__(self) -> bool:
        return bool(self.stack)

    def clear(self) -> None:
        self.stack.clear()
        self.count.clear()

    def end(self, name: str, *, reset_on_doubt: bool = True) -> None:
        """An end tag. One that matches no open foreign element ends foreign content where the
        reading errs toward HTML; a reading that errs toward doubt keeps it open."""
        if name in _BREAKOUT_ENDS:
            self.clear()
        elif self.count.get(name):
            while self.stack:
                popped = self.stack.pop()
                self.count[popped] -= 1
                if popped == name:
                    break
        elif reset_on_doubt:  # it ends an HTML element below the foreign content, or is a doubt
            self.clear()

    def start(self, name: str, self_closing: bool) -> bool:
        """Whether the element is HTML; opens it if it holds foreign content or sits in it."""
        stack = self.stack
        if stack and stack[-1] not in _INTEGRATION and name in _BREAKOUT:
            self.clear()
        html = not stack or stack[-1] in _INTEGRATION
        if not self_closing and ((html and name in _FOREIGN_ROOTS) or not html):
            stack.append(name)
            self.count[name] = self.count.get(name, 0) + 1
        return html


def _html5_tags(source: str, expired: Callable[[], bool] | None = None) -> str:
    """Drop the ``/`` of a start tag that ends in ``/>`` where it does not close the element in a
    browser: every HTML element but the void ones (``<br/>``, ``<img/>``), which HTML5 reads as an
    open start tag. libxml2 closes it at once, so what follows would sit outside an element that
    hides or restyles it in a browser. Inside ``svg`` and ``math`` the ``/>`` is honoured by both;
    a tag that leaves them (``<p>``, ``<div>``) or an element that holds HTML again
    (``foreignObject``) ends that reading, as does an end tag that matches no open foreign
    element, and a doubt is read as HTML."""
    if "/>" not in source:
        return source
    out: list[str] = []
    foreign = _Foreign()
    for text, _, name, ending, closing in _pieces(source, expired):
        if not name:
            out.append(text)
        elif ending:
            foreign.end(name)
            out.append(text)
        else:
            self_closing = closing == _SELF_CLOSING
            html = foreign.start(name, self_closing)
            strip = self_closing and html and name not in _VOID_HTML5 and name not in _FOREIGN_ROOTS
            out.append(_without_slash(text) if strip else text)
    return "".join(out)


_ROOT_ATTRIBUTE: Final = re.compile(
    r"[\t\n\f\r /]*(?:(>)|([^\t\n\f\r />][^\t\n\f\r />=]*)"
    r"(?:[\t\n\f\r ]*=[\t\n\f\r ]*(?:\"([^\"]*)\"?|'([^']*)'?|([^\t\n\f\r >]*)))?)?"
)
# What the walk reads of an element, which ``<html>`` and ``<body>`` tags may add to the root's.
_ADOPTED: Final = frozenset(
    {
        "style",
        "class",
        "id",
        "hidden",
        "popover",
        "bgcolor",
        "background",
        "text",
        "link",
        "vlink",
        "alink",
    }
)
_REFERENCE: Final = re.compile(
    r"&(#[0-9]+;|#[xX][0-9A-Fa-f]+;|[A-Za-z][A-Za-z0-9]*;|(?=[\t\n\f\r ]|$))"
)


def _loose_ampersand(value: str) -> bool:
    """Whether ``value`` holds an ampersand that is neither a complete character reference of a
    name that exists nor followed by a blank or the end, where parsers differ on what it reads as
    (``&quotb;`` is text in a browser)."""
    index = 0
    while (index := value.find("&", index)) >= 0:
        found = _REFERENCE.match(value, index)
        if found is None:
            return True
        name = found.group(1)
        if name[:1] not in ("#", "") and name not in html5:
            return True
        index = found.end()
    return False


def _in_the_tree(source: str, matches: list[re.Match[str]], root: Any) -> bool:
    """Whether the one ``<html>`` and the one ``<body>`` tag the source seems to hold have every
    attribute the walk reads set on the tree's element, and so need nothing added."""
    for match in matches:
        element = root if match.group(1).lower() == "html" else next(root.iter("body"), None)
        end, _ = _tag_end(source, match.end(1))
        if element is None or end - match.start() > HTML_STYLE_CHARS:
            return False
        tag = source[match.start() : end]
        for key, value in _attributes(tag, match.end(1) - match.start()):
            if key in _ADOPTED and element.get(key) != value:
                return False
    return True


def _attributes(tag: str, position: int) -> list[tuple[str, str]]:
    """The attributes of a start tag in the HTML5 states, the first of a name only."""
    found: dict[str, str] = {}
    while (step := _ROOT_ATTRIBUTE.match(tag, position)) is not None and step.end() > position:
        position = step.end()
        if step.group(1):
            break
        if step.group(2) is None:
            continue
        key = step.group(2).lower()
        if key not in _ADOPTED:
            continue
        value = next((g for g in step.groups()[2:] if g is not None), "")
        if key == "background":  # the walk reads only whether there is one
            found.setdefault(key, value)
        elif _loose_ampersand(value):
            found.setdefault("hidden", "")
        else:
            found.setdefault(key, unescape(value))
    return list(found.items())


def _adopt_attributes(root: Any, source: str, expired: Callable[[], bool] | None = None) -> None:
    """Set on ``<html>`` and ``<body>`` what the later tags of the page add to them.

    A browser adds the attributes of such a tag that follows content to the element that is
    already there, where they are not set; libxml2 drops them. Where the source seems to hold one
    tag of each, whose attributes the tree has, nothing is read again. A value with an ampersand
    that is not a complete character reference is read differently by parsers, so it becomes
    ``hidden``: the page is.
    """
    matches = list(_ROOT_TAG.finditer(source))
    names = [m.group(1).lower() for m in matches]
    if len(set(names)) == len(names) and _in_the_tree(source, matches, root):
        return
    foreign = _Foreign()
    template = select = 0
    for text, _, name, ending, closing in _pieces(source, expired):
        if ending:
            foreign.end(name, reset_on_doubt=False)
            template = max(template - (name == "template"), 0)
            select = max(select - (name == "select"), 0)
            continue
        if name not in ("html", "body"):
            foreign.start(name, closing == _SELF_CLOSING)
            template += name == "template"
            select += name == "select"
            continue
        doubt = bool(foreign) or template > 0 or select > 0
        foreign.start(name, closing == _SELF_CLOSING)
        element = root if name == "html" else next(root.iter("body"), None)
        if element is None or element.tag != name:
            continue
        if doubt:  # a browser ignores the tag, or reads it as another element
            element.set("hidden", "")
            continue
        for key, value in _attributes(text, 1 + len(name)):
            if key in _ADOPTED and key not in element.attrib:
                element.set(key, value)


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


# --- witness ---------------------------------------------------------------------------------

# libxml2 opens these where the first text stands, so they are paired by name and not by nesting.
_ROOTS: Final = ("html", "head", "body")
# Their text is not shown; that of a style sheet is judged.
_UNCOMPARED: Final = ("script", "style")


def _read_as_main(value: str) -> str:
    """What the reading of the tree makes of ``value``."""
    return clean_text(mark_controls_in_math(value))[0]


def _needs_witness(written: str, cleaned: str) -> bool:
    """Equal sources give equal trees, which withhold nothing."""
    return written != cleaned


_ATTRIBUTES: Final = etree.XPath("@*")


def _read_attributes(el: Any) -> dict[str, str]:
    """``el``'s attributes, each read once: ``attrib.items()`` looks every value up by name,
    which is quadratic, and fails on a name with a brace in ``dict(el.attrib)``."""
    return {value.attrname: str(value) for value in _ATTRIBUTES(el)}


def _bare(text: str) -> str:
    """``text`` without what cleaning may change in it: blanks, cleaned characters and the U+FFFD
    that stands for a NUL or a marked control."""
    kept = "".join(clean_text(text)[0].split())
    return kept.replace("\ufe0f", "").replace("\ufffd", "")


def _unmodelled() -> bool:
    return bool(etree.LIBXML_VERSION[:2] != LIBXML2_MODELLED)


def _outline(
    root: Any, expired: Callable[[], bool] | None, spare: Set[Any] = frozenset()
) -> tuple[list[tuple[str, str]], list[Any], list[list[Any]]]:
    """The nesting and text of a tree, its elements and comments in document order, and its root
    elements by name; the elements of ``spare`` are left out."""
    shape: list[tuple[str, str]] = []
    nodes: list[Any] = []
    roots: list[list[Any]] = [[] for _ in _ROOTS]
    pending: list[str] = []

    def note(kind: str, name: str = "") -> None:
        if text := "".join(pending):
            shape.append(("text", text))
        pending.clear()
        shape.append((kind, name))

    events = etree.iterwalk(root, events=("start", "end", "comment", "pi"))
    for turn, (event, el) in enumerate(events):
        if expired is not None and turn % CHECK_INTERVAL == 0 and expired():
            raise Expired
        dropped = el in spare
        if event == "start":
            if el.tag in _ROOTS:
                roots[_ROOTS.index(el.tag)].append(el)
            elif not dropped:
                note("start", el.tag)
                nodes.append(el)
            if el.tag not in _UNCOMPARED:
                pending.append(_bare(el.text or ""))
            continue
        if event == "end":
            if el.tag not in _ROOTS and not dropped:
                note("end")
        else:
            note(event)
            nodes.append(el)
        if el is not root:
            pending.append(_bare(el.tail or ""))
    note("end")
    return shape, nodes, roots


def _blank_p(el: Any) -> bool:
    return el.tag == "p" and not el.attrib and not len(el) and not _bare(el.text or "")


def _implied(nodes: list[Any], others: list[Any]) -> set[Any]:
    """The witness's blank ``p`` elements that the tree has no counterpart of."""
    spare: set[Any] = set()
    mine = iter(nodes)
    node = next(mine, None)
    for twin in others:
        blank = _blank_p(twin)
        if node is not None and node.tag == twin.tag and (not blank or _blank_p(node)):
            node = next(mine, None)
        elif blank:
            spare.add(twin)
        else:
            break
    return spare


def _pair(
    root: Any, witness: Any, expired: Callable[[], bool] | None
) -> list[tuple[Any, Any]] | None:
    """Each element of the tree with the witness's, or ``None`` where nesting or text differ."""
    shape, nodes, roots = _outline(root, expired)
    other_shape, other_nodes, other_roots = _outline(witness, expired)
    if shape != other_shape and etree.LIBXML_VERSION[:2] < LIBXML2_MODELLED:
        # an older libxml2 puts a ``p`` of its own round a stray cleaned character
        spare = _implied(nodes, other_nodes)
        other_shape, other_nodes, other_roots = _outline(witness, expired, spare)
    if shape != other_shape:
        return None
    pairs = list(zip(nodes, other_nodes, strict=True))
    for name, mine, theirs in zip(_ROOTS, roots, other_roots, strict=True):
        # a browser opens a head of its own; the parse leaves it out where the body starts first
        if name == "head" and not theirs and not any(el.attrib for el in mine):
            continue
        if len(mine) != len(theirs):
            return None
        pairs += zip(mine, theirs, strict=True)
    return [(el, twin) for el, twin in pairs if isinstance(el.tag, str)]


@dataclass(slots=True)
class _Judged:
    """What the witness withholds."""

    part: bool = False
    readers: bool = False  # a custom property differs: whatever reads var() is withheld
    elements: set[Any] = field(default_factory=set)
    keys: set[Key] = field(default_factory=set)  # selectors, matched against the tree walked
    # elements a browser reads otherwise than the tree: their attributes, and a sheet's text
    changes: list[tuple[Any, dict[str, str], str | None]] = field(default_factory=list)
    # formatting elements the source writes otherwise than the tree has them: as written
    written: dict[Any, tuple[tuple[str, str], ...]] = field(default_factory=dict)

    def add(self, el: Any, verdicts: Verdicts) -> None:
        for verdict in verdicts:
            if verdict.target is Target.PART:
                self.part = True
            elif verdict.target is Target.ELEMENT:
                self.elements.add(el)
            elif verdict.target is Target.READERS:
                self.readers = True
            else:
                self.keys |= verdict.keys

    def reached(self, root: Any, expired: Callable[[], bool] | None) -> set[Any]:
        """The elements of the tree that are withheld. A ``var()`` in a style sheet may be read by
        anything, which sets ``part``."""
        if self.readers and any(
            "var(" in normalize(style.text or "") for style in root.iter("style")
        ):
            self.part = True
        found = set(self.elements)
        if self.part or not (self.keys or self.readers):
            return found
        for turn, el in enumerate(root.iter()):
            if expired is not None and turn % CHECK_INTERVAL == 0 and expired():
                raise Expired
            if isinstance(el.tag, str) and (
                (self.keys and not self.keys.isdisjoint(_keys_of(el)))
                or (
                    self.readers
                    and any("var(" in normalize(v) for v in _read_attributes(el).values())
                )
            ):
                found.add(el)
        return found


def _keys_of(el: Any) -> list[Key]:
    """The selector keys ``el`` is matched by."""
    tag: str = el.tag
    keys: list[Key] = [("t", tag)]
    for name in el.get("class", "").split():
        keys += [("c", name.lower()), ("tc", f"{tag}.{name.lower()}")]
    if ident := el.get("id", "").lower():
        keys += [("i", ident), ("ti", f"{tag}#{ident}")]
    if el.getparent() is None:
        keys.append(("r", ":root"))
    return keys


def _all_keys(pairs: list[tuple[Any, Any]], expired: Callable[[], bool] | None) -> set[Key] | None:
    keys: set[Key] = set()
    for el, twin in pairs:
        if el.tag == "style":
            found = selector_keys(el.text or "", twin.text or "", expired)
            if found is None:
                return None
            keys |= found
    return keys


def _browsers_attributes(
    attrs: dict[str, str], written: dict[str, str]
) -> tuple[dict[str, str], dict[str, str]] | None:
    """The attributes a browser reads, as the tree's reading takes them and as written, without
    those whose names hold a cleaned character; ``None`` where that does not explain the names."""
    dirty = {name for name in written if clean_text(name)[1]}
    if not dirty:
        return attrs, written
    if _unmodelled():  # it may cut such a name, or lose it
        return None
    kept = {name: value for name, value in written.items() if name not in dirty}
    cleaned = {part for name in dirty for part in clean_text(name)[0].split(" ") if part}
    if cleaned | kept.keys() != attrs.keys():
        return None
    return {
        name: attrs[name] if attrs[name] == value else _read_as_main(value)
        for name, value in kept.items()
    }, kept


def _reads_attributes(root: Any, expired: Callable[[], bool] | None) -> bool:
    """Whether a style sheet or ``style`` attribute of ``root`` may read an attribute."""
    for turn, el in enumerate(root.iter()):
        if expired is not None and turn % CHECK_INTERVAL == 0 and expired():
            raise Expired
        if not isinstance(el.tag, str):
            continue
        if el.tag == "style" and may_read_attributes(el.text or ""):
            return True
        for name, value in _read_attributes(el).items():
            if clean_text(name)[0] == "style" and may_read_attributes(value):
                return True
    return False


def _judge(
    pairs: list[tuple[Any, Any]], readable: bool, expired: Callable[[], bool] | None
) -> _Judged:
    """``readable``: whether a style of the part may read an attribute."""
    judged = _Judged()
    keys: set[Key] | None = None
    looked = 0
    for turn, (el, twin) in enumerate(pairs):
        if expired is not None and turn % CHECK_INTERVAL == 0 and expired():
            raise Expired
        tag: str = el.tag
        attrs, other = _read_attributes(el), _read_attributes(twin)
        text, other_text = (el.text or "", twin.text or "") if tag == "style" else ("", "")
        if attrs == other and text == other_text:
            continue
        # a browser counts formatting elements by their attributes as written, ``a`` and
        # ``nobr`` aside, and the walk reads equal ones once: one written otherwise is withheld
        if tag in FORMATTING and attrs != other:
            judged.written[el] = tuple(sorted(other.items()))
            if tag not in ("a", "nobr"):
                judged.elements.add(el)
        browsers = _browsers_attributes(attrs, other)
        if browsers is None:
            return _Judged(part=True)
        world, other = dict(browsers[0]), dict(browsers[1])
        style = other.get("style", "")
        if style != world.get("style", "") and (kept := browser_style(style, expired)) != style:
            other["style"], world["style"] = kept, _read_as_main(kept)
        changed = world != attrs
        for name, value in other.items():
            if expired is not None and looked % CHECK_INTERVAL == 0 and expired():
                raise Expired
            looked += 1
            seen = world.get(name, value)
            if seen != value and not readable and reads_alike(tag, name, seen, value):
                other[name] = seen
        if text != other_text:
            # an older libxml2 drops controls from a sheet: what is left is not what main reads,
            # and a narrowed sheet would be judged against itself
            sheet: str | None = other_text
            if _read_as_main(other_text) == text:
                sheet = browser_sheet(other_text, expired)
            if sheet is None:
                return _Judged(part=True)
            if sheet != other_text:
                other_text = sheet
                read = _read_as_main(sheet)
                changed, text = changed or read != text, read
        if changed:
            judged.changes.append((el, world, text if tag == "style" else None))
        attrs = world
        if keys is None and any(attrs.get(name) != other.get(name) for name in ("class", "id")):
            keys = _all_keys(pairs, expired)
            if keys is None:
                return _Judged(part=True)
        if tag in _ROOTS:
            # a browser keeps what a later ``<html>`` or ``<body>`` tag adds; the parse drops it,
            # and ``_adopt_attributes`` restores only what the walk reads
            attrs = {k: v for k, v in attrs.items() if k in other or k in _ADOPTED}
        cleaned, raw = Element(tag, attrs, text), Element(tag, other, other_text)
        judged.add(el, judge_element(cleaned, raw, keys or frozenset(), expired))
        if judged.part:
            break
    return judged


def _read_witness(root: Any, source: str, expired: Callable[[], bool] | None) -> _Judged:
    """Parse the uncleaned source as the tree was, and judge it against the tree."""
    witness, _ = _parse(source)
    if expired is not None and expired():
        raise Expired
    if witness is None:
        return _Judged(part=True)
    try:
        _adopt_attributes(witness, source, expired)
    except ValueError:  # lxml sets no control character
        return _Judged(part=True)
    readable = _reads_attributes(witness, expired)
    _drop_after_body(witness)
    pairs = _pair(root, witness, expired)
    return _Judged(part=True) if pairs is None else _judge(pairs, readable, expired)


def _browser_tree(
    root: Any,
    source: str,
    judged: _Judged,
    expired: Callable[[], bool] | None,
    original: str | None,
) -> tuple[Any, _Replay]:
    """The tree as a browser reads it: parsed again from ``source``, and changed. The source
    replay compares the tree's attributes with the tags, so it is read before the change."""
    if expired is not None and expired():
        raise Expired
    world, _ = _parse(source)
    _adopt_attributes(world, source, expired)
    _drop_after_body(world)
    replayed = _replay(source, world, expired, original)
    twins = dict(zip(root.iter(), world.iter(), strict=True))
    turn = 0
    for el, attrs, text in judged.changes:
        node = twins[el]
        current = _read_attributes(node)
        # lxml takes a leading brace for a namespace; no name the walk reads has one. In the
        # tree's order, so that a name to remove is found at the start
        for name in dict.fromkeys((*current, *attrs)):
            if expired is not None and turn % CHECK_INTERVAL == 0 and expired():
                raise Expired
            turn += 1
            if name.startswith("{") or current.get(name) == attrs.get(name):
                continue
            if name in attrs:
                node.set(name, attrs[name])
            else:
                del node.attrib[name]
        if text is not None:
            node.text = text
    judged.elements = {twins[el] for el in judged.elements}
    judged.written = {twins[el]: written for el, written in judged.written.items()}
    return world, replayed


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
        written = source
        source = mark_controls_in_math(source)
        unmarked = has_unmarked_controls(source)
        original = marked = source
        source, removed = clean_text(source)
        witness = source if _needs_witness(written, source) else None
        unended = _unend(source, expired)
        same = original == source
        original = unended if same else _unend(original, expired)
        source = _html5_tags(unended, expired)
        original = source if same else _html5_tags(original, expired)
        if witness is not None:
            witness = (
                original if written == marked else _html5_tags(_unend(written, expired), expired)
            )
        if removed:
            notes.append(NOTE_FORMAT)
        if "<!--" in source:
            notes.append(NOTE_COMMENTS)
        text, flags, full = _extract(
            source,
            HTML_BUDGET_FACTOR * limits.max_body_chars + 3,
            nul,
            expired,
            original,
            unmarked,
            witness,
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
    unmarked: bool = False,
    witness: str | None = None,
) -> tuple[str, _Flags, bool]:
    """``original``: the text before cleaning, whose tags a browser reads. ``unmarked``: the
    source holds a control outside every math function (``has_unmarked_controls``). ``witness``:
    the uncleaned source, where it differs."""
    root, limited = _parse(source)
    if root is None:
        return "", _Flags(nesting=limited), False
    _adopt_attributes(root, source, expired)
    if expired is not None and expired():
        raise Expired
    stray = _drop_after_body(root)
    judged = _Judged() if witness is None else _read_witness(root, witness, expired)
    if judged.part:
        return "", _Flags(hidden=True, nesting=limited), False
    browsers = replayed = None
    if judged.changes or judged.written:
        browsers, replayed = _browser_tree(root, source, judged, expired, original)
    withheld = judged.reached(root if browsers is None else browsers, expired)
    if judged.part:
        return "", _Flags(hidden=True, nesting=limited), False
    trees = [root] if browsers is None else [browsers, root]
    # Both sheets are read before either walk, which the deadline may end.
    sheets = [_sheet_of(tree, nul, unmarked, expired) for tree in trees]
    if browsers is None:
        ((sheet, blocked),) = sheets
        text, flags, full = _walk(root, sheet, blocked, budget, expired, source, original, withheld)
    else:
        index, other = ({el: n for n, el in enumerate(tree.iter())} for tree in (root, browsers))
        record: dict[tuple[int, str], str] = {}
        (sheet, blocked), (mine, mine_blocked) = sheets
        _, seen, cut = _walk(
            browsers,
            sheet,
            blocked,
            budget,
            expired,
            source,
            original,
            withheld,
            other,
            record,
            replayed=replayed,
            written=judged.written,
        )
        text, flags, full = _walk(
            root, mine, mine_blocked, budget, expired, source, original, index=index, browser=record
        )
        flags.hidden = flags.hidden or seen.hidden
        flags.expired = flags.expired or seen.expired
        full = full or cut
    flags.nesting = limited
    flags.hidden = flags.hidden or stray
    return text, flags, full


def _sheet_of(
    root: Any, nul: bool, unmarked: bool, expired: Callable[[], bool] | None
) -> tuple[Sheet, frozenset[str]]:
    """The style sheet of a tree, and the custom properties its walk must not resolve."""
    in_sheets, declared = _custom_names(root)
    if nul:  # a NUL may sit in any custom property name
        in_sheets, declared = in_sheets | {ALL_NAMES}, declared | {ALL_NAMES}
    if unmarked:  # cleaning turned it into a space, which a custom property may hold
        in_sheets, declared = in_sheets | {MATH_VARS}, declared | {MATH_VARS}
    return _collect_sheet(root, declared, expired), in_sheets
