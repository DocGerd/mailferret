"""The small CSS subset that decides whether mail text is shown (T-04).

Pure and linear in the input: comments, strings and escapes are scanned once with regexes whose
alternatives cannot overlap, and no value is skipped for being long. Only what hides text is
understood: ``display``, ``visibility``, ``opacity``, ``filter``, blend modes, font size, text
and background colour, clipping, zero-size boxes, offsets (``left``, ``margin``, ``inset``,
``translate``), ``transform`` and ``zoom``, plus single tag, class, id or ``tag.class`` rules from
stylesheets. Everything else is ignored.

Offsets, ``clip``, ``clip-path``, ``mask``, ``contain``, ``transform``, ``scale``, ``rotate``,
``zoom``, ``filter``, ``backdrop-filter`` and the blend modes are an allowlist: a value is kept
only when it is on a short list of benign forms (zero, a keyword, a length within a hundred pixels
(a margin reaches further ahead), a relative length within its tier, one plain rotation, a scale
between half and double; a filter of at most one each of ``opacity()``, a blur within a pixel
(nested blurs add up to it) and ``drop-shadow()``; the blend mode ``normal``); anything else,
functions included, hides. A colour
filter (``brightness()``, ``grayscale()`` and the rest) changes text and backdrop apart, which is
not modelled, so it hides too.
Nothing estimates a box, a viewport or a composed transform.

Cascade: for the inherited properties an ``!important`` declaration beats a normal one from any
origin, otherwise the later wins; ``display`` and the other subtree-hiding properties are an OR,
so a conflict hides. An unquoted ``url(`` is one token (CSS Syntax 4.3.6); a quote inside it, or an
unclosed comment, or an escape inside a function name, makes the caller treat the element as
hidden. Input is preprocessed first (CR, CRLF and FF become LF). A background is the set of opaque
colours it paints (the fallback colour, every gradient stop, translucent ones blended over what is
behind). Text is hidden where its WCAG contrast with any of them is below ``_MIN_CONTRAST``, once
its alpha and every group's ``opacity`` and ``filter: opacity()`` are composited over it; blends
are exact, and a channel between two 8-bit steps may round either way. A translucent colour over
an image and any colour not evaluated make the backdrop ``UNKNOWN``, which hides; an image without
a fallback colour counts as white.

Hiding states inherit through a ``Flag`` allowlist: only a recognised value (an absolute size above
one point, a size keyword, ``visible``, ``initial``) clears an inherited state. Relative sizes,
``inherit``, functions, garbage and the whole ``font`` shorthand never do.

A ``var()`` in an inline style resolves from the custom properties set in inline styles on the
element and its ancestors (names are case-sensitive, the nearest wins); one in a style sheet rule
never reads a custom property. Either takes its fallback when the name is undeclared (a name
declared anywhere in a style sheet, or in any inline style for a sheet rule, is not). With no
fallback, a name that is blocked or written with an escape, a CSS-wide keyword value, a value or
fallback that reads var() itself, or past the length, scan and tracking limits (L-34 to L-36),
the declaration fails closed (hidden), as does every ``env()``.

Colours: ``rgb()``, ``hsl()``, ``hwb()``, hex and the named colours are evaluated. A colour that is
declared but not evaluated (``oklch()``, ``color-mix()``, ``light-dark()``, the system colours not
listed, garbage, a variable that does not resolve) is ``UNKNOWN`` and fails closed; it is never
read as undeclared.

System colours (``canvastext``, ``windowtext``, ``window``, ``linktext`` and the rest that are
evaluated) read differently per colour scheme. In a text property one is a marker; in a
background the flag ``scheme_bg`` is set. The caller resolves them with the scheme of the
element that paints them: their light value, ``UNKNOWN`` where the scheme admits dark and no
light (``admits_only_dark``: ``color-scheme`` on the element or an ancestor, a ``<meta>``, or a
rule the sheet does not model); CanvasText is ``UNKNOWN`` wherever the scheme admits dark
(``admits_dark``). The system colours not listed are ``UNKNOWN`` in every scheme.

CSS-wide keywords are declared values too. For ``color``: ``inherit``, ``unset`` and
``currentcolor`` take the parent's colour (and override an earlier declaration), ``initial`` is
CanvasText, ``revert`` and ``revert-layer`` are ``UNKNOWN``. For a backdrop: all but ``inherit``
and ``revert-layer`` leave the parent's showing, ``inherit`` paints the parent's own layer again
(``INHERITED``, resolved by the caller). In a ``background`` a keyword is valid only as the whole
value, so beside anything else it is ``UNKNOWN``; one that comes out of a ``var()`` fallback fails
closed, in every property read. ``all`` is read as the properties it resets (visibility, font
size, colours); a value other than a CSS-wide keyword is read as ``revert-layer``.
"""

from __future__ import annotations

import bisect
import enum
import functools
import math
import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Any, Final, NamedTuple

from mailferret.limits import (
    CHECK_INTERVAL,
    COLOUR_TEXT_CHARS,
    MAX_BACKDROP_COLOURS,
    MAX_MATH_DEPTH,
    MAX_RESOLVED_SELECTORS,
    MAX_SIZED_CONDITIONS,
    MAX_VAR_CUSTOM_PROPERTIES,
    MAX_VAR_SCAN_CHARS,
    MAX_VAR_VALUE_CHARS,
)

Color = tuple[int, int, int]
Exact = Fraction | int
Shade = tuple[Exact, Exact, Exact]  # a colour as painted, channels 0..255, never rounded
Translucent = tuple[int, int, int, int]  # red, green, blue and an 8-bit alpha below near-opaque
ONE: Final = Fraction(1)
# None: not declared. "transparent": fully transparent. A frozenset: a backdrop that is any of
# several opaque colours (gradient stops, a fallback). UNKNOWN: declared but not evaluated, or an
# image without a fallback colour, so it fails closed. CURRENT: ``currentcolor``. INHERITED: a
# text colour that is the parent's (``inherit``, ``unset``): declared, so it overrides an earlier
# colour, and resolved by the caller before it can be compared.


@dataclass(frozen=True, slots=True)
class Backdrop:
    """What a background paints, as alternatives: any of the ``opaque`` colours, any of the
    ``overlays`` over whatever is behind the element, or (``clear``) that backdrop itself."""

    opaque: frozenset[Shade] = frozenset()
    overlays: frozenset[Translucent] = frozenset()
    clear: bool = False


class Expired(Exception):
    """The caller's deadline passed while a long loop ran (L-13)."""


ColorValue = Shade | Translucent | frozenset[Shade] | str | Backdrop | None
UNKNOWN: Final = "unknown"
CURRENT: Final = "currentcolor"
INHERITED: Final = "inherited"
# A system colour reads differently per colour scheme, so a text value holds it as a marker that
# the caller resolves against the scheme of the element it paints (``light_text`` or unknown).
SYSTEM_PREFIX: Final = "system:"
CANVAS_TEXT: Final = SYSTEM_PREFIX + "canvastext"
FILL_INITIAL: Final = "fill-initial"  # ``all: initial`` on the fill: black, for SVG text below
_BLACK_TEXT: Final = (0, 0, 0)

_ESCAPE: Final = re.compile(r"\\([0-9a-fA-F]{1,6})[ \t\n]?|\\(.)", re.DOTALL)
# An unquoted ``url(`` (the name may be escaped) runs to ``)``; quotes inside are not strings
# (CSS Syntax 4.3.6). Without this a quote inside it would hide the declarations that follow.
_URL: Final = (
    r"(?:[uU]|\\0{0,4}[57]5[ \t\n]?)(?:[rR]|\\0{0,4}[57]2[ \t\n]?)"
    r"(?:[lL]|\\0{0,4}[46][cC][ \t\n]?)\((?![ \t\r\n\f]*[\"'])[^)\\]*+(?:\\.[^)\\]*+)*+\)?"
)
# Loops are possessive and unrolled: ``(?:a|b)*`` keeps a backtrack frame per character, so a
# long token would cost about a hundred bytes of regex stack per input character.
_SKIPPED: Final = (
    _URL + r"""|\\.|"[^"\\\n]*+(?:\\.[^"\\\n]*+)*+"?|'[^'\\\n]*+(?:\\.[^'\\\n]*+)*+'?"""
)
_IDENT_RUN: Final = re.compile(r"(?:[\w-]++|\\(?:[0-9a-fA-F]{1,6}[ \t\n]?|.))++", re.DOTALL)
_URL_BODY: Final = re.compile(r"url\((?![ \t\r\n\f]*[\"'])([^)]*)\)?")
_COMMENT_SCAN: Final = re.compile(_SKIPPED + r"|/\*", re.DOTALL)
_STRUCTURE: Final = re.compile(_SKIPPED + r"|[(){};]", re.DOTALL)
_NUMBER: Final = re.compile(r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)([a-z%]*)")
_SIMPLE_SELECTOR: Final = re.compile(r"([a-z][a-z0-9]*)?(?:([.#])([a-z_][\w-]*))?")
_HEX_COLOR: Final = re.compile(r"#([0-9a-f]{3,8})")
_COLOR_CALL: Final = re.compile(r"(rgba?|hsla?|hwb)\(([^()]*)\)")
_NAMED_COLOR_DATA: Final = (
    "aliceblue f0f8ff antiquewhite faebd7 aqua 00ffff aquamarine 7fffd4 azure f0ffff beige f5f5dc "
    "bisque ffe4c4 black 000000 blanchedalmond ffebcd blue 0000ff blueviolet 8a2be2 brown a52a2a "
    "burlywood deb887 cadetblue 5f9ea0 chartreuse 7fff00 chocolate d2691e coral ff7f50 "
    "cornflowerblue 6495ed cornsilk fff8dc crimson dc143c cyan 00ffff darkblue 00008b "
    "darkcyan 008b8b darkgoldenrod b8860b darkgray a9a9a9 darkgreen 006400 darkgrey a9a9a9 "
    "darkkhaki bdb76b darkmagenta 8b008b darkolivegreen 556b2f darkorange ff8c00 "
    "darkorchid 9932cc darkred 8b0000 darksalmon e9967a darkseagreen 8fbc8f darkslateblue 483d8b "
    "darkslategray 2f4f4f darkslategrey 2f4f4f darkturquoise 00ced1 darkviolet 9400d3 "
    "deeppink ff1493 deepskyblue 00bfff dimgray 696969 dimgrey 696969 dodgerblue 1e90ff "
    "firebrick b22222 floralwhite fffaf0 forestgreen 228b22 fuchsia ff00ff gainsboro dcdcdc "
    "ghostwhite f8f8ff gold ffd700 goldenrod daa520 gray 808080 green 008000 greenyellow adff2f "
    "grey 808080 honeydew f0fff0 hotpink ff69b4 indianred cd5c5c indigo 4b0082 ivory fffff0 "
    "khaki f0e68c lavender e6e6fa lavenderblush fff0f5 lawngreen 7cfc00 lemonchiffon fffacd "
    "lightblue add8e6 lightcoral f08080 lightcyan e0ffff lightgoldenrodyellow fafad2 "
    "lightgray d3d3d3 lightgreen 90ee90 lightgrey d3d3d3 lightpink ffb6c1 lightsalmon ffa07a "
    "lightseagreen 20b2aa lightskyblue 87cefa lightslategray 778899 lightslategrey 778899 "
    "lightsteelblue b0c4de lightyellow ffffe0 lime 00ff00 limegreen 32cd32 linen faf0e6 "
    "magenta ff00ff maroon 800000 mediumaquamarine 66cdaa mediumblue 0000cd mediumorchid ba55d3 "
    "mediumpurple 9370db mediumseagreen 3cb371 mediumslateblue 7b68ee mediumspringgreen 00fa9a "
    "mediumturquoise 48d1cc mediumvioletred c71585 midnightblue 191970 mintcream f5fffa "
    "mistyrose ffe4e1 moccasin ffe4b5 navajowhite ffdead navy 000080 oldlace fdf5e6 olive 808000 "
    "olivedrab 6b8e23 orange ffa500 orangered ff4500 orchid da70d6 palegoldenrod eee8aa "
    "palegreen 98fb98 paleturquoise afeeee palevioletred db7093 papayawhip ffefd5 "
    "peachpuff ffdab9 peru cd853f pink ffc0cb plum dda0dd powderblue b0e0e6 purple 800080 "
    "rebeccapurple 663399 red ff0000 rosybrown bc8f8f royalblue 4169e1 saddlebrown 8b4513 "
    "salmon fa8072 sandybrown f4a460 seagreen 2e8b57 seashell fff5ee sienna a0522d silver c0c0c0 "
    "skyblue 87ceeb slateblue 6a5acd slategray 708090 slategrey 708090 snow fffafa "
    "springgreen 00ff7f steelblue 4682b4 tan d2b48c teal 008080 thistle d8bfd8 tomato ff6347 "
    "turquoise 40e0d0 violet ee82ee wheat f5deb3 white ffffff whitesmoke f5f5f5 yellow ffff00 "
    "yellowgreen 9acd32"
)
_NAMED_COLORS: Final = {
    name: (int(code[0:2], 16), int(code[2:4], 16), int(code[4:6], 16))
    for name, code in zip(
        _NAMED_COLOR_DATA.split()[0::2], _NAMED_COLOR_DATA.split()[1::2], strict=True
    )
}
# Light-scheme values of the system colours that mail uses (``windowtext`` is all over Outlook
# markup); every other system colour stays unevaluated.
_SYSTEM_COLORS: Final = {
    **dict.fromkeys(
        ("windowtext", "canvastext", "buttontext", "fieldtext", "infotext", "menutext"), (0, 0, 0)
    ),
    **dict.fromkeys(("captiontext", "marktext"), (0, 0, 0)),
    **dict.fromkeys(("window", "canvas", "field"), (255, 255, 255)),
    **dict.fromkeys(("linktext", "-webkit-link"), (0, 0, 238)),
    "visitedtext": (85, 26, 139),
    **dict.fromkeys(("activetext", "-webkit-activelink"), (255, 0, 0)),
}
# What a browser paints a link in without a rule: read like an unset colour, never declared.
LINK_DEFAULT: Final = SYSTEM_PREFIX + "link-default"
VISITED_DEFAULT: Final = SYSTEM_PREFIX + "visited-default"
_SYSTEM_MARKERS: Final = {
    **{SYSTEM_PREFIX + name: rgb for name, rgb in _SYSTEM_COLORS.items()},
    LINK_DEFAULT: (0, 0, 238),
    VISITED_DEFAULT: (85, 26, 139),
}


def is_system_text(color: ColorValue) -> bool:
    return isinstance(color, str) and color in _SYSTEM_MARKERS


def light_text(color: ColorValue) -> ColorValue:
    """A system-colour marker as its light-scheme colour; any other value as it is."""
    return _SYSTEM_MARKERS[color] if isinstance(color, str) and color in _SYSTEM_MARKERS else color


def _names_system_color(value: str) -> bool:
    """Whether a background value names a system colour anywhere, in a gradient stop included."""
    return any(
        match.group() in _SYSTEM_COLORS for match in _IDENT_RUN.finditer(_URL_BODY.sub(" ", value))
    )


_LIGHT_SCHEMES: Final = frozenset({"light", "normal", "only"})
# These take the parent's scheme or the initial one (normal), never dark of their own.
_SCHEME_RESETS: Final = frozenset({"inherit", "unset", "initial", "revert"})


def admits_only_dark(value: str) -> bool:
    """Whether a ``color-scheme`` or ``<meta>`` value admits dark and no light: ``dark``, ``only
    dark``, or anything unreadable (which fails closed)."""
    return admits_dark(value) and "light" not in value.split()


def selects_dark(value: str) -> bool:
    """Whether a ``color-scheme`` or ``<meta>`` value surely selects dark where dark is
    preferred: it names dark and nothing but ``light`` and ``only`` beside it."""
    words = set(value.split())
    return "dark" in words and words <= {"light", "dark", "only"}


def admits_dark(value: str) -> bool:
    """Whether a ``color-scheme`` or ``<meta>`` value may select dark: anything but the
    ``light``, ``normal`` and ``only`` words, so a ``var()`` or an odd spelling counts."""
    words = value.split()
    if len(words) == 1 and words[0] in _SCHEME_RESETS:
        return False
    return bool(words) and not set(words) <= _LIGHT_SCHEMES


# An 8-bit alpha within this many steps of opaque counts as opaque.
_CAMOUFLAGE: Final = 3
# Absolute lengths in px. Every other unit (em, %, ex, ch, rem, vw, ...) is relative to something
# that may itself be zero, so it can never clear an inherited tiny size.
_ABSOLUTE_UNITS: Final = {
    "px": 1.0,
    "pt": 4 / 3,
    "pc": 16.0,
    "cm": 96 / 2.54,
    "mm": 96 / 25.4,
    "in": 96.0,
    "q": 96 / 101.6,
}
_TINY_PX: Final = 4 / 3  # one point
_EM_PX: Final = 16.0  # an em, to compare em and rem with the absolute bounds below
_ALPHA_STEP: Final = 1 / 255
# A font size under these (in its own unit) is tiny; any other relative unit is tiny under 1.
_RELATIVE_FLOORS: Final = {"em": 0.1, "rem": 0.1, "%": 10.0, "ex": 0.2, "ch": 0.2}
# An offset, margin or inset is visible when it is no more than this far behind its place...
_NEAR_PX: Final = 100.0
# ... and no more than this far ahead (a margin of a few hundred pixels is ordinary spacing).
_FAR_PX: Final = 2000.0
_MAX_EM: Final = 100.0
_MIN_SCALE: Final = 0.5  # a transform scale that keeps text readable...
_MAX_SCALE: Final = 2.0  # ... and that keeps it on screen
_OFFSET_PROPERTIES: Final = frozenset(
    {
        "left",
        "right",
        "top",
        "bottom",
        "text-indent",
        "translate",
        *(f"margin{side}" for side in ("", "-left", "-right", "-top", "-bottom")),
        *(f"margin-{axis}{end}" for axis in ("inline", "block") for end in ("", "-start", "-end")),
        *(f"inset{side}" for side in ("", "-inline", "-block")),
        *(f"inset-{axis}-{end}" for axis in ("inline", "block") for end in ("start", "end")),
    }
)
_SIZE_PROPERTIES: Final = frozenset(
    {"height", "max-height", "width", "max-width"}
    | {f"{prefix}{axis}-size" for prefix in ("", "max-") for axis in ("block", "inline")}
)
_UNCLIPPED: Final = frozenset({"visible", "initial", "unset", "revert", "revert-layer"})

Declarations = list[tuple[str, str, bool]]  # name, value, !important


class Flag(enum.Enum):
    """A hiding state a declaration sets, clears or leaves to the parent; ``None``: no declaration.

    Only a positively recognised value is ``OFF``. Anything else that is not a hiding value
    (relative sizes, ``inherit``, functions, garbage) is ``INHERIT``, so it never clears a state.
    """

    ON = "on"
    OFF = "off"
    INHERIT = "inherit"


def override(base: Flag | None, top: Flag | None) -> Flag | None:
    """The state once ``top`` is applied over ``base``; an unrecognised value cannot clear ON."""
    if top is None:
        return base
    if top is Flag.INHERIT and base is Flag.ON:
        return Flag.ON
    return top


@dataclass(frozen=True, slots=True)
class Props:
    """Inherited properties of one importance level; ``None`` means not declared."""

    tiny: Flag | None = None  # the text is too small to read
    invisible: Flag | None = None  # visibility is hidden or collapse
    color: ColorValue = None  # text colour
    background: ColorValue = None  # the known (fallback) colour, never "transparent"
    image: bool = False  # a background image or gradient
    fill: ColorValue = None  # the SVG ``fill``
    text_fill: ColorValue = None  # -webkit-text-fill-color, which paints text over ``color``
    dark: bool = False  # a ``color-scheme`` that admits dark
    scheme_bg: bool = False  # ``background`` names a system colour, which dark reads differently
    bare_image: bool = False  # a ``url()`` image with no opaque colour under it
    scheme_set: bool = False  # some ``color-scheme`` is declared
    scheme_light: bool = False  # a declared ``color-scheme`` admits light
    dark_only: bool = False  # a declared ``color-scheme`` admits dark and no light
    scheme_reset: bool = False  # a declared ``color-scheme`` is ``normal`` or a CSS-wide keyword
    keeps_light: bool = False  # a declared ``color-scheme`` may keep light where dark is preferred
    size: FontSize | None = None  # the font size, which ``tiny`` judges alone
    leading: Flag | None = None  # the line height is half an em or less
    letters: Flag | None = None  # letter spacing overlaps glyphs or pushes them apart
    words: Flag | None = None  # ... word spacing
    indent: Flag | None = None  # ``text-indent`` moves a line back
    letter_length: Length | None = None  # the letter spacing, judged again at each font size
    word_length: Length | None = None  # ... word spacing

    def merge(self, later: Props) -> Props:
        return Props(
            override(self.tiny, later.tiny),
            override(self.invisible, later.invisible),
            self.color if later.color is None else later.color,
            self.background if later.background is None else later.background,
            self.image or later.image,
            self.fill if later.fill is None else later.fill,
            self.text_fill if later.text_fill is None else later.text_fill,
            self.dark or later.dark,
            self.scheme_bg if later.background is None else later.scheme_bg,
            self.bare_image if later.background is None else later.bare_image,
            self.scheme_set or later.scheme_set,
            self.scheme_light or later.scheme_light,
            self.dark_only or later.dark_only,
            self.scheme_reset or later.scheme_reset,
            self.keeps_light or later.keeps_light,
            self.size if later.size is None else later.size,
            override(self.leading, later.leading),
            override(self.letters, later.letters),
            override(self.words, later.words),
            override(self.indent, later.indent),
            self.letter_length if later.letter_length is None else later.letter_length,
            self.word_length if later.word_length is None else later.word_length,
        )


@dataclass(frozen=True, slots=True)
class Fade:
    """What an element's own declarations multiply its opacity by, per property, each read to an
    8-bit step, and the radius in pixels its ``filter`` blurs by (``blur``, which nested blurs
    add to). Declarations that disagree take the lower opacity and the larger blur; ``inherits``
    names those declared ``inherit``, which apply the parent's own value again. ``fill``
    (``fill-opacity``) fades the SVG fill only."""

    opacity: Fraction = ONE
    filter: Fraction = ONE
    fill: Fraction = ONE
    inherits: frozenset[str] = frozenset()
    blur: Fraction = Fraction(0)

    def merge(self, later: Fade) -> Fade:
        if later is NO_FADE:
            return self
        if self is NO_FADE:
            return later
        return Fade(
            min(self.opacity, later.opacity),
            min(self.filter, later.filter),
            min(self.fill, later.fill),
            self.inherits | later.inherits,
            max(self.blur, later.blur),
        )

    def resolve(self, parent: Fade) -> Fade:
        """This element's own fade, ``inherit`` read from the parent's own."""
        if not self.inherits:
            return self
        opacity = min(self.opacity, parent.opacity) if "opacity" in self.inherits else self.opacity
        filtered, blur = self.filter, self.blur
        if "filter" in self.inherits:
            filtered, blur = min(filtered, parent.filter), max(blur, parent.blur)
        return Fade(opacity, filtered, self.fill, blur=blur)

    @property
    def group(self) -> Fraction:
        """What the element and all it paints are composited with."""
        return self.opacity * self.filter


NO_FADE: Final = Fade()


@dataclass(frozen=True, slots=True)
class FontSize:
    """A declared font size: ``px``, or ``factor`` times the parent's (the root's where
    ``root``), or the parent's but at most ``cap`` pixels, or a math function ``relative`` to the
    parent's or the root's; none of them where not evaluated; or ``kept``: a size not known (a
    viewport or container unit) that keeps the shrink above it, as only an absolute length or a
    keyword resets it."""

    px: Fraction | None = None
    factor: Fraction | None = None
    root: bool = False
    cap: Fraction | None = None
    relative: str | None = None
    kept: bool = False


KEEP_SIZE: Final = FontSize(factor=ONE)
UNKNOWN_SIZE: Final = FontSize()
KEPT_SIZE: Final = FontSize(kept=True)  # a size not known, under the shrink so far
REVERT_SIZE: Final = FontSize(root=True)  # the user agent's size for the element


def _lower(first: Fraction | None, second: Fraction | None) -> Fraction | None:
    return second if first is None else first if second is None else min(first, second)


@dataclass(frozen=True, slots=True)
class Zoom:
    """How much an element's own declarations scale it and all it holds, per property (``None``
    where not declared): the smaller axis, so that a product never overstates what is left.
    Declarations that disagree take the lower; ``inherits`` names those declared ``inherit``,
    which apply the parent's own value again."""

    transform: Fraction | None = None
    scale: Fraction | None = None
    zoom: Fraction | None = None
    inherits: frozenset[str] = frozenset()

    def merge(self, later: Zoom) -> Zoom:
        if later is NO_ZOOM:
            return self
        if self is NO_ZOOM:
            return later
        return Zoom(
            _lower(self.transform, later.transform),
            _lower(self.scale, later.scale),
            _lower(self.zoom, later.zoom),
            self.inherits | later.inherits,
        )

    def resolve(self, parent: Zoom) -> Zoom:
        """This element's own scale, ``inherit`` read from the parent's own."""
        if not self.inherits:
            return self
        return Zoom(
            _lower(self.transform, parent.transform if "transform" in self.inherits else None),
            _lower(self.scale, parent.scale if "scale" in self.inherits else None),
            _lower(self.zoom, parent.zoom if "zoom" in self.inherits else None),
        )

    @property
    def group(self) -> Fraction:
        product = ONE
        for factor in (self.transform, self.scale, self.zoom):
            if factor is not None:
                product *= factor
        return product


NO_ZOOM: Final = Zoom()


@dataclass(frozen=True, slots=True)
class Style:
    """What declarations say about visibility; an important value beats a normal one.

    ``hidden`` is an OR over every origin and importance, so a conflict hides rather than
    shows. The inherited properties follow the cascade: important first, then the later one.
    """

    direct: bool = False  # display, opacity, off-screen, ...: the subtree is gone
    clipped: bool = False  # overflow clips
    empty: bool = False  # a zero-size box
    normal: Props = Props()
    important: Props = Props()
    fade: Fade = NO_FADE  # not inherited: the caller multiplies it down the tree
    narrow: bool = False  # a box of half an em or less
    zoom: Zoom = NO_ZOOM  # like ``fade``
    # a var() was refused: the reader shows nothing of it, and reads it in all else as if not
    refused: bool = field(default=False, compare=False)

    @property
    def hidden(self) -> bool:
        """The whole subtree is gone, whatever its children declare."""
        return self.direct or (self.clipped and (self.empty or self.narrow))

    def merge(self, later: Style) -> Style:
        return Style(
            self.direct or later.direct,
            self.clipped or later.clipped,
            self.empty or later.empty,
            self.normal.merge(later.normal),
            self.important.merge(later.important),
            self.fade.merge(later.fade),
            self.narrow or later.narrow,
            self.zoom.merge(later.zoom),
            self.refused or later.refused,
        )

    @property
    def size(self) -> FontSize | None:
        return self.normal.size if self.important.size is None else self.important.size

    @property
    def leading(self) -> Flag | None:
        return override(self.normal.leading, self.important.leading)

    @property
    def letters(self) -> Flag | None:
        return override(self.normal.letters, self.important.letters)

    @property
    def words(self) -> Flag | None:
        return override(self.normal.words, self.important.words)

    @property
    def letter_length(self) -> Length | None:
        important = self.important.letter_length
        return self.normal.letter_length if important is None else important

    @property
    def word_length(self) -> Length | None:
        important = self.important.word_length
        return self.normal.word_length if important is None else important

    @property
    def indent(self) -> Flag | None:
        return override(self.normal.indent, self.important.indent)

    @property
    def tiny(self) -> Flag | None:
        return override(self.normal.tiny, self.important.tiny)

    @property
    def invisible(self) -> Flag | None:
        return override(self.normal.invisible, self.important.invisible)

    @property
    def color(self) -> ColorValue:
        return self.normal.color if self.important.color is None else self.important.color

    @property
    def fill(self) -> ColorValue:
        return self.normal.fill if self.important.fill is None else self.important.fill

    @property
    def text_fill(self) -> ColorValue:
        return (
            self.normal.text_fill if self.important.text_fill is None else self.important.text_fill
        )

    @property
    def dark(self) -> bool:
        return self.normal.dark or self.important.dark

    @property
    def bare_image(self) -> bool:
        """A ``url()`` image, declared or from a legacy ``background`` attribute, with no colour
        under it."""
        known = (
            self.normal.background
            if self.important.background is None
            else self.important.background
        )
        if known is None and (self.normal.image or self.important.image):
            return True
        return (
            self.normal.bare_image
            if self.important.background is None
            else self.important.bare_image
        )

    @property
    def scheme_set(self) -> bool:
        return self.normal.scheme_set or self.important.scheme_set

    @property
    def scheme_reset(self) -> bool:
        return self.normal.scheme_reset or self.important.scheme_reset

    @property
    def dark_only(self) -> bool:
        return self.normal.dark_only or self.important.dark_only

    @property
    def scheme_light(self) -> bool:
        return self.normal.scheme_light or self.important.scheme_light

    @property
    def keeps_light(self) -> bool:
        return self.normal.keeps_light or self.important.keeps_light

    @property
    def scheme_bg(self) -> bool:
        return (
            self.normal.scheme_bg if self.important.background is None else self.important.scheme_bg
        )

    @property
    def background(self) -> ColorValue:
        """The backdrop colour if one is known, white for an image without one, else ``None``."""
        known = (
            self.normal.background
            if self.important.background is None
            else self.important.background
        )
        if known is None and (self.normal.image or self.important.image):
            return (255, 255, 255)
        return known


def _unescape_match(match: re.Match[str]) -> str:
    hexa, char = match.group(1), match.group(2)
    if char is not None:
        return str(char)
    code = int(hexa, 16)
    return chr(code) if 0 < code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else ""


def preprocess(text: str) -> str:
    """CSS input preprocessing (CSS Syntax 3.3): CR, CRLF and FF become LF, NUL becomes U+FFFD."""
    if "\r" in text or "\f" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "\n")
    return text.replace("\x00", chr(0xFFFD))


def normalize(text: str) -> str:
    """Decode CSS escapes, lower-case and collapse whitespace."""
    return " ".join(_ESCAPE.sub(_unescape_match, preprocess(text)).lower().split())


# A custom property name is case-sensitive; everything else in CSS is not.
_CUSTOM_NAME: Final = re.compile(r"--[^\s,()/;:!'\"]*+")


def normalize_declaration(text: str) -> str:
    """``normalize`` that keeps the case of custom property names (``--Name``)."""
    decoded = _ESCAPE.sub(_unescape_match, preprocess(text))
    parts: list[str] = []
    last = 0
    for match in _CUSTOM_NAME.finditer(decoded):
        parts.append(decoded[last : match.start()].lower())
        parts.append(match.group())
        last = match.end()
    parts.append(decoded[last:].lower())
    return " ".join("".join(parts).split())


def strip_comments(text: str) -> tuple[str, bool]:
    """Replace comments with a space; ``/*`` inside a string or after ``\\`` starts none.

    The second value is true when a comment is never closed (the rest is dropped).
    """
    return _strip_comments(text, " ")


# ``preprocess`` leaves no NUL, so one in stripped text stands for a comment.
_COMMENT_MARK: Final = "\x00"


def _strip_comments(text: str, filler: str) -> tuple[str, bool]:
    text = preprocess(text)
    parts: list[str] = []
    index = last = 0
    while True:
        match = _COMMENT_SCAN.search(text, index)
        if match is None:
            break
        if match.group() != "/*":
            index = match.end()
            continue
        parts.append(text[last : match.start()])
        parts.append(filler)
        end = text.find("*/", match.end())
        if end < 0:
            return "".join(parts), True
        index = last = end + 2
    parts.append(text[last:])
    return "".join(parts), False


def _split_important(value: str) -> tuple[str, bool]:
    stripped = value.rstrip()
    if stripped.endswith("important"):
        head = stripped[: -len("important")].rstrip()
        if head.endswith("!"):
            return head[:-1].rstrip(), True
    return stripped, False


def _quote_in_url(text: str) -> bool:
    """Whether an unquoted ``url(`` holds a quote: browsers read it as a bad url, others may not."""
    unescaped = _ESCAPE.sub(_unescape_match, text).lower()
    return any('"' in m.group(1) or "'" in m.group(1) for m in _URL_BODY.finditer(unescaped))


def _escaped_function_name(text: str) -> bool:
    """Whether an identifier written with an escape names a function, as in ``\\75rl(``."""
    return any(
        "\\" in run.group() and text[run.end() : run.end() + 1] == "("
        for run in _IDENT_RUN.finditer(text)
    )


_MATH_CALL: Final = re.compile(r"(?<![\w-])(?:-(?:webkit|moz)-)?(?:calc|min|max|clamp)\(", re.I)
_NOT_CSS_SPACE: Final = re.compile(r"[\x00-\x08\x0e-\x1f\x7f-\x9f\ufffe\uffff\\]|(?![ \t\n])\s")
# What a custom property value may not hold: ``_NOT_CSS_SPACE`` less the comment mark, plus
# U+FFFD (what ``mark_controls_in_math`` leaves for a control).
_UNREADABLE_VALUE: Final = re.compile(
    r"[\x01-\x08\x0e-\x1f\x7f-\x9f\ufffd\ufffe\uffff\\]|(?![ \t\n])\s"
)
_SIGN: Final = re.compile(r"[+-]")


def _math_spans(raw: str) -> Iterator[tuple[int, int]]:
    """The outermost math functions in a value, each to its closing parenthesis (or the end)."""
    position = 0
    while (call := _MATH_CALL.search(raw, position)) is not None:
        depth = 0
        end = len(raw)
        for index in range(call.end() - 1, len(raw)):
            depth += (raw[index] == "(") - (raw[index] == ")")
            if depth == 0:
                end = index + 1
                break
        yield call.start(), end
        position = end


# A ``)`` inside a string or a block closes no function, which counting parentheses does not see.
_STRING_OR_BLOCK: Final = re.compile(r"""["'\[{]""")


def _math_reach(value: str) -> list[tuple[int, int]]:
    """``_math_spans``, where one that holds a quote or a bracket runs to the end of the value."""
    spans: list[tuple[int, int]] = []
    for begin, end in _math_spans(value):
        if _STRING_OR_BLOCK.search(value, begin, end):
            return [*spans, (begin, len(value))]
        spans.append((begin, end))
    return spans


def _within(spans: list[tuple[int, int]], index: int) -> bool:
    """Whether ``index`` lies in one of ``spans``, which are sorted and disjoint."""
    after = bisect.bisect_right(spans, index, key=lambda span: span[0])
    return after > 0 and index < spans[after - 1][1]


def _math_unspaced(raw: str) -> bool:
    """Whether a math function in a value holds a comment, a backslash or a space character that
    CSS does not count as whitespace. A browser sees no whitespace there, but ``strip_comments``
    and ``normalize`` leave a space, which would satisfy the check on a sign between operands."""
    return any(_NOT_CSS_SPACE.search(raw, begin, end) for begin, end in _math_spans(raw))


_CONTROL: Final = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f\ufffe\uffff]")
_CONTROL_REFERENCE: Final = re.compile(r"&#(?:[xX]0*([0-9a-fA-F]+)|0*([0-9]+));?")


def _control_reference(match: re.Match[str]) -> str:
    """U+FFFD for a reference to a control character, a surrogate or past the code space (which
    a browser reads as U+FFFD; a libxml2 may read it as anything), else the reference."""
    hexa, decimal = match.group(1), match.group(2)
    digits = hexa or decimal
    if len(digits) > (6 if hexa else 7):
        return chr(0xFFFD)
    code = int(digits, 16 if hexa else 10)
    if code > 0x10FFFF or 0xD800 <= code <= 0xDFFF or _CONTROL.fullmatch(chr(code)):
        return chr(0xFFFD)
    return match.group()


def mark_controls_in_math(text: str) -> str:
    """U+FFFD for each control character, or numeric reference to one, inside a math function: a
    browser does not read one as whitespace, but the cleaner of the source (and, by the libxml2
    in some wheels, the parser) leaves a space."""
    if _CONTROL.search(text) is None and "&#" not in text:
        return text
    parts: list[str] = []
    last = 0
    for begin, end in _math_spans(text):
        span = _CONTROL_REFERENCE.sub(_control_reference, text[begin:end])
        parts += (text[last:begin], _CONTROL.sub(chr(0xFFFD), span))
        last = end
    parts.append(text[last:])
    return "".join(parts)


# Ends the stored value of a custom property for which ``_unreadable_value`` is true. No cleaned
# value holds a NUL. ``_expand`` reads it.
_UNREADABLE_MARK: Final = "\x00u"


def _unreadable_value(raw: str) -> bool:
    """Whether a custom property value holds what a browser does not read as whitespace where
    ``strip_comments`` and ``normalize`` leave a space: a space character CSS does not count, a
    control or a backslash (whatever the sign), or a comment beside a sign. Substituted into
    math it would pass the whitespace check there."""
    return _UNREADABLE_VALUE.search(raw) is not None or (
        _COMMENT_MARK in raw and _SIGN.search(raw) is not None
    )


# What ``clean_text`` makes a space and a browser does not read as one, less U+0080 to U+009F,
# which stay readable text (cp1252 punctuation) and are caught in a custom property value by
# ``_UNREADABLE_VALUE`` where the parser keeps them.
_LOST_CONTROL: Final = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f\ufffe\uffff]")


def _lost_reference(match: re.Match[str]) -> bool:
    digits = match.group(1) or match.group(2)
    if len(digits) > (6 if match.group(1) else 7):
        return True
    code = int(digits, 16 if match.group(1) else 10)
    return (
        code > 0x10FFFF
        or 0xD800 <= code <= 0xDFFF
        or _LOST_CONTROL.fullmatch(chr(code)) is not None
    )


def has_unmarked_controls(text: str) -> bool:
    """Whether text holds a C0 control (NUL included), DEL, U+FFFE or U+FFFF, or a numeric
    reference to one, to a surrogate or to a code point past the code space, that
    ``mark_controls_in_math`` left: one outside every math function, where it may sit in a custom
    property value that is substituted into one."""
    return _LOST_CONTROL.search(text) is not None or any(
        _lost_reference(m) for m in _CONTROL_REFERENCE.finditer(text)
    )


def parse_declarations(text: str) -> tuple[Declarations, bool]:
    """Split a declaration list; the flag asks the caller to fail closed.

    It is set for an unclosed comment and for a quote inside an unquoted ``url(``, which parsers
    disagree about.
    """
    return _declarations(*_strip_comments(text, _COMMENT_MARK))


def _declarations(marked: str, unclosed: bool = False) -> tuple[Declarations, bool]:
    """``parse_declarations`` of text in which ``_COMMENT_MARK`` stands for each comment."""
    text = marked.replace(_COMMENT_MARK, " ")
    unsafe = unclosed or _quote_in_url(text) or _escaped_function_name(text)
    spans: list[tuple[int, int]] = []
    depth = start = 0
    for match in _STRUCTURE.finditer(text):
        sym = match.group()
        if sym == "(":
            depth += 1
        elif sym == ")":
            depth = max(depth - 1, 0)
        elif sym == ";" and depth == 0:
            spans.append((start, match.start()))
            start = match.end()
    spans.append((start, len(text)))
    result: Declarations = []
    for begin, end in spans:
        name, sep, value = text[begin:end].partition(":")
        if sep:
            cleaned, important = _split_important(normalize_declaration(value))
            cname = normalize_declaration(name)
            if cname.startswith("--"):
                if "\\" in name:
                    cleaned = _ESCAPED_NAME  # `--\78` is `--x`, spelt so a name match misses it
            elif "\\" in value and "var(" in cleaned:
                cleaned = _FAILED  # the name in var() may be spelt with an escape
            raw = marked[begin:end].partition(":")[2]
            if _math_unspaced(raw):
                cleaned = _FAILED
            elif cname.startswith("--") and cleaned != _ESCAPED_NAME and _unreadable_value(raw):
                cleaned += _UNREADABLE_MARK
            result.append((cname, cleaned, important))
    return result, unsafe


# --- values ----------------------------------------------------------------------------------


def _number(value: str) -> tuple[float, str] | None:
    match = _NUMBER.fullmatch(value)
    if match is None:
        return None
    try:
        return float(match.group(1)), match.group(2)
    except (ValueError, OverflowError):
        return None


def _tiny(number: float, unit: str) -> bool:
    return number * _ABSOLUTE_UNITS[unit] <= _TINY_PX


WHITE: Final = (255, 255, 255)


def _ratio(numerator: int, denominator: int) -> Exact:
    whole, rest = divmod(numerator, denominator)
    return whole if rest == 0 else Fraction(numerator, denominator)


def blend(top: tuple[int, ...], base: Shade) -> Shade:
    """A translucent colour (red, green, blue, alpha) over an opaque one, exactly: the rounding a
    browser does is left to ``faint``. A channel that needs a denominator past the grid is moved
    onto it inside its 8-bit step (``_kept``)."""
    alpha = top[3]
    rest = 255 - alpha
    under_red, under_green, under_blue = base
    if type(under_red) is int and type(under_green) is int and type(under_blue) is int:
        return (
            _ratio(top[0] * alpha + under_red * rest, 255),
            _ratio(top[1] * alpha + under_green * rest, 255),
            _ratio(top[2] * alpha + under_blue * rest, 255),
        )
    red, green, blue = (
        _kept(t * alpha * b.denominator + b.numerator * rest, 255 * b.denominator)
        for t, b in zip(top[:3], base, strict=True)
    )
    return red, green, blue


def _kept(numerator: int, denominator: int) -> Exact:
    """``numerator / denominator``, on the grid where the denominator is past it: rounded down but
    never out of its 8-bit step, so that either rounding of it stays what it was."""
    if denominator <= _GRID:
        return _ratio(numerator, denominator)
    step, rest = divmod(numerator, denominator)
    if rest == 0:
        return step
    return Fraction(max(numerator * _GRID // denominator, step * _GRID + 1), _GRID)


# --- contrast ------------------------------------------------------------------------------------

# Text is hidden below this WCAG contrast ratio with its backdrop: black at 5% opacity on white is
# under it, #eee on white over it.
_MIN_CONTRAST: Final = Fraction(9, 8)
_LUMINANCE_SCALE: Final = 10**9
_WEIGHTS: Final = (2126, 7152, 722)  # WCAG relative luminance, in ten-thousandths; also inlined
_FLARE: Final = 500 * _LUMINANCE_SCALE  # the 0.05 of the WCAG ratio, in the same units


def _linear(channel: int) -> int:
    value = channel / 255
    linear = value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
    return round(linear * _LUMINANCE_SCALE)


# Integers, so a comparison is exact for the table: equal colours compare equal.
_LINEAR: Final = tuple(_linear(channel) for channel in range(256))


def _channel(value: int) -> int:
    return _LINEAR[min(max(value, 0), 255)]


def _luminance_bounds(shade: Shade) -> tuple[int, int]:
    """The luminance of ``shade`` with every channel rounded down, and rounded up."""
    red, green, blue = shade
    if type(red) is int and type(green) is int and type(blue) is int:
        exact = 2126 * _channel(red) + 7152 * _channel(green) + 722 * _channel(blue)
        return exact, exact
    low = high = 0
    for weight, channel in zip(_WEIGHTS, shade, strict=True):
        numerator, denominator = channel.numerator, channel.denominator
        low += weight * _channel(numerator // denominator)
        high += weight * _channel(-(-numerator // denominator))
    return low, high


_ABOVE: Final = _MIN_CONTRAST.numerator
_BELOW: Final = _MIN_CONTRAST.denominator


def _span(low: int, high: int) -> tuple[int, int]:
    """Text luminance bounds, in the units of ``_zone``."""
    return _ABOVE * _BELOW * (low + _FLARE), _ABOVE * _BELOW * (high + _FLARE)


def _zone(backdrop: Shade) -> tuple[int, int]:
    """The open range, in the units of ``_span``, that text luminance is faint in on
    ``backdrop``: under the ratio from below its darkest rounding to above its lightest."""
    low, high = _luminance_bounds(backdrop)
    return _BELOW * _BELOW * (low + _FLARE), _ABOVE * _ABOVE * (high + _FLARE)


def faint(text: Shade, backdrop: Shade) -> bool:
    """Whether text painted ``text`` over ``backdrop`` is below the contrast that shows. Each
    channel may round either way; if any rounding is faint, so is the text."""
    low, high = _span(*_luminance_bounds(text))
    start, end = _zone(backdrop)
    return high > start and low < end


def painted(text: Shade, alpha: Exact, under: Shade, seen: Shade) -> Shade:
    """Text at ``alpha`` (its own times every group opacity above it) as shown over a backdrop
    that a translucent group turned from ``under`` into ``seen``; ``under`` is ``seen`` where no
    group fades a backdrop."""
    if alpha == 1 and under == seen:
        return text
    share, whole = alpha.numerator, alpha.denominator
    red, green, blue = (
        _ratio(
            s.numerator * whole * t.denominator * u.denominator
            + share * (t.numerator * u.denominator - u.numerator * t.denominator) * s.denominator,
            s.denominator * whole * t.denominator * u.denominator,
        )
        for t, u, s in zip(text, under, seen, strict=True)
    )
    return red, green, blue


# A colour as shown and as painted, as numerators over one denominator, each channel up to a
# width above (``_settled``): denominator, shown red, green, blue, painted red, green, blue, and
# the widths of the shown and the painted channels.
_Layer = tuple[int, int, int, int, int, int, int, int, int]
_Row = tuple[int, int, int, int, int, int, int, int]
_UNITS: Final = _ABOVE * _BELOW
_ALPHAS_KEPT: Final = 64  # text alphas a ``Backdrops`` keeps its rows for; a cache, not a limit
# Layers stay exact up to this denominator and are rounded outward onto it past it, so their
# integers stay small however many faded groups paint them.
_LAYER_GRID: Final = 1 << 96


def _layer(under: Shade, seen: Shade) -> _Layer:
    """A colour as painted and as shown, as numerators over one denominator."""
    denominator = math.lcm(*(channel.denominator for channel in (*under, *seen)))
    shown_red, shown_green, shown_blue = _integers(seen, denominator)
    under_red, under_green, under_blue = _integers(under, denominator)
    return _settled(
        (denominator, shown_red, shown_green, shown_blue, under_red, under_green, under_blue, 0, 0)
    )


def _settled(layer: _Layer) -> _Layer:
    """``layer`` in lowest terms up to ``_LAYER_GRID``; past it, rounded outward onto it (each low
    end down, each high end up), so the range of every channel only widens."""
    denominator = layer[0]
    if denominator <= _LAYER_GRID:
        common = math.gcd(*layer)
        if common == 1:
            return layer
        a, b, c, d, e, f, g, h, i = (value // common for value in layer)
        return a, b, c, d, e, f, g, h, i
    # a channel from v to v + w lies from floor(v') to at most floor(v') + ceil(w') + 1 on the grid
    grid = _LAYER_GRID
    _, shown_r, shown_g, shown_b, under_r, under_g, under_b, wide, deep = layer
    return (
        grid,
        shown_r * grid // denominator,
        shown_g * grid // denominator,
        shown_b * grid // denominator,
        under_r * grid // denominator,
        under_g * grid // denominator,
        under_b * grid // denominator,
        1 - (-wide * grid // denominator),
        1 - (-deep * grid // denominator),
    )


@dataclass(frozen=True, eq=False)
class Backdrops:
    """Backdrop colours ready to judge text on, built once for all the text on them: each as
    shown and as painted (see ``painted``) in integers over one denominator (``layers``), with
    the zone in which text is faint on it. Where every colour is shown as painted, ``starts``
    and ``ends`` are those zones merged and sorted."""

    zones: tuple[tuple[int, int], ...]
    starts: tuple[int, ...] | None = None
    ends: tuple[int, ...] = ()
    built: tuple[_Layer, ...] | None = None
    colours: tuple[tuple[Shade, Shade], ...] = ()  # where not ``built``, as painted and as shown
    _rows: dict[Exact, tuple[_Row, ...]] = field(default_factory=dict, init=False, repr=False)

    @functools.cached_property
    def layers(self) -> tuple[_Layer, ...]:
        if self.built is not None:
            return self.built
        return tuple(_layer(under, seen) for under, seen in self.colours)

    @property
    def pairs(self) -> tuple[tuple[Shade, Shade], ...]:
        """Each colour as painted and as shown (the low end of a range ``_settled`` made)."""
        return tuple(
            (
                (_ratio(under_r, d), _ratio(under_g, d), _ratio(under_b, d)),
                (_ratio(shown_r, d), _ratio(shown_g, d), _ratio(shown_b, d)),
            )
            for d, shown_r, shown_g, shown_b, under_r, under_g, under_b, _, _ in self.layers
        )

    def under(self, layers: Iterable[tuple[Shade, int] | None], fade: Fraction) -> Backdrops:
        """These colours once a layer painted inside translucent groups (``fade``) covers them:
        each of its colours at an alpha in 255ths, or ``None`` where it leaves them. The groups
        mix the layer with what is behind them, and the text with it."""
        share, whole = fade.numerator, fade.denominator
        built: dict[_Layer, None] = {}
        for layer in layers:
            if layer is None:
                built.update(dict.fromkeys(self.layers))
                continue
            colour, alpha = layer
            scale = math.lcm(*(channel.denominator for channel in colour))
            red, green, blue = _integers(colour, scale)
            tint = alpha * share
            for d, shown_r, shown_g, shown_b, under_r, under_g, under_b, wide, deep in self.layers:
                # (c - u/d) as a fraction over scale * d, per channel; what is shown is lowest
                # where what was painted is highest
                step_r = red * d - under_r * scale
                step_g = green * d - under_g * scale
                step_b = blue * d - under_b * scale
                low = tint * deep * scale
                built[
                    _settled(
                        (
                            255 * whole * scale * d,
                            shown_r * scale * 255 * whole + tint * step_r - low,
                            shown_g * scale * 255 * whole + tint * step_g - low,
                            shown_b * scale * 255 * whole + tint * step_b - low,
                            (under_r * scale * 255 + alpha * step_r) * whole,
                            (under_g * scale * 255 + alpha * step_g) * whole,
                            (under_b * scale * 255 + alpha * step_b) * whole,
                            scale * (255 * whole * wide + tint * deep),
                            scale * whole * (255 - alpha) * deep,
                        )
                    )
                ] = None
        return _build(tuple(built))

    def _at(self, alpha: Exact) -> tuple[_Row, ...]:
        """Per colour, for text at ``alpha``: each painted channel is from ``(offset + step *
        text) / unit`` to ``widen`` more over ``unit``, and the text is faint where its luminance
        bounds pass the last two."""
        rows = self._rows.get(alpha)
        if rows is not None:
            return rows
        share, whole = alpha.numerator, alpha.denominator
        rows = tuple(
            (
                whole * shown_r - share * (under_r + deep),
                whole * shown_g - share * (under_g + deep),
                whole * shown_b - share * (under_b + deep),
                whole * wide + share * deep,
                share * d,
                whole * d,
                start // _UNITS - _FLARE,
                -(-end // _UNITS) - _FLARE,
            )
            for (d, shown_r, shown_g, shown_b, under_r, under_g, under_b, wide, deep), (
                start,
                end,
            ) in zip(self.layers, self.zones, strict=True)
        )
        if len(self._rows) >= _ALPHAS_KEPT:
            self._rows.clear()
        self._rows[alpha] = rows
        return rows

    def faint(self, text: Shade, alpha: Exact) -> bool:
        """``faint(painted(text, alpha, under, seen), seen)`` for any of the colours, and for
        any colour in the range of one ``_settled`` widened."""
        if alpha == 1 and self.starts is not None:
            low, high = _span(*_luminance_bounds(text))
            index = bisect.bisect_left(self.starts, high)
            return index > 0 and low < self.ends[index - 1]
        red, green, blue = text
        for for_red, for_green, for_blue, widen, step, unit, start, end in self._at(alpha):
            r, g, b = for_red + step * red, for_green + step * green, for_blue + step * blue
            high = (
                2126 * _channel(-(-(r + widen) // unit))
                + 7152 * _channel(-(-(g + widen) // unit))
                + 722 * _channel(-(-(b + widen) // unit))
            )
            if high > start:
                low = (
                    2126 * _channel(r // unit)
                    + 7152 * _channel(g // unit)
                    + 722 * _channel(b // unit)
                )
                if low < end:
                    return True
        return False


def _integers(shade: Shade, denominator: int) -> tuple[int, int, int]:
    red, green, blue = (c.numerator * (denominator // c.denominator) for c in shade)
    return red, green, blue


def _plain_backdrops(
    zones: tuple[tuple[int, int], ...],
    built: tuple[_Layer, ...] | None = None,
    colours: tuple[tuple[Shade, Shade], ...] = (),
) -> Backdrops:
    """``Backdrops`` whose colours are all shown as painted."""
    starts: list[int] = []
    ends: list[int] = []
    for start, end in sorted(zones):
        if ends and start < ends[-1]:
            ends[-1] = max(ends[-1], end)
        else:
            starts.append(start)
            ends.append(end)
    return Backdrops(zones, tuple(starts), tuple(ends), built, colours)


def _build(layers: tuple[_Layer, ...]) -> Backdrops:
    zones = []
    plain = True
    for d, shown_r, shown_g, shown_b, under_r, under_g, under_b, wide, deep in layers:
        low = (
            2126 * _channel(shown_r // d)
            + 7152 * _channel(shown_g // d)
            + 722 * _channel(shown_b // d)
        )
        high = (
            2126 * _channel(-(-(shown_r + wide) // d))
            + 7152 * _channel(-(-(shown_g + wide) // d))
            + 722 * _channel(-(-(shown_b + wide) // d))
        )
        zones.append((_BELOW * _BELOW * (low + _FLARE), _ABOVE * _ABOVE * (high + _FLARE)))
        same = (shown_r, shown_g, shown_b) == (under_r, under_g, under_b)
        plain = plain and same and wide == deep == 0
    if plain:
        return _plain_backdrops(tuple(zones), built=layers)
    return Backdrops(tuple(zones), built=layers)


def backdrops(colours: Iterable[tuple[Shade, Shade]]) -> Backdrops:
    """``Backdrops`` for colours as painted and as shown."""
    pairs = tuple(colours)
    zones = tuple(_zone(seen) for _, seen in pairs)
    if any(under != seen for under, seen in pairs):
        return Backdrops(zones, colours=pairs)
    return _plain_backdrops(zones, colours=pairs)


def _half_up(value: float) -> int:
    return min(max(math.floor(value + 0.5), 0), 255)


def _color_arguments(text: str, *, legacy: bool) -> list[str] | None:
    """The three or four arguments of a colour function in exactly one of its two syntaxes."""
    text = text.strip()
    if legacy:
        parts = [part.strip() for part in text.split(",")]
        valid = len(parts) in (3, 4) and "/" not in text
    else:
        main, slash, alpha = text.partition("/")
        parts = main.split()
        if slash:
            parts.append(alpha.strip())
        valid = len(main.split()) == 3 and "/" not in alpha
    return parts if valid and all(parts) else None


def _component(text: str, full: float) -> float | None:
    """A channel as a number or a percentage of ``full``; ``none`` is 0."""
    if text == "none":
        return 0.0
    number = _number(text)
    if number is None or number[1] not in ("", "%"):
        return None
    value = number[0] / 100 * full if number[1] == "%" else number[0]
    return value if math.isfinite(value) else None


def _percentage(text: str) -> float | None:
    number = _number(text) if text != "none" else (0.0, "%")
    if number is None or number[1] != "%" or not math.isfinite(number[0]):
        return None
    return number[0] / 100


_HUE_UNITS: Final = {"": 1.0, "deg": 1.0, "grad": 0.9, "turn": 360.0, "rad": 180 / math.pi}


def _hue(text: str) -> float | None:
    if text == "none":
        return 0.0
    number = _number(text)
    if number is None or number[1] not in _HUE_UNITS:
        return None
    degrees = number[0] * _HUE_UNITS[number[1]]
    return degrees if math.isfinite(degrees) else None


def _hue_to_rgb(hue: float, saturation: float, lightness: float) -> list[float]:
    """CSS Color 4 HSL to sRGB, all channels in 0..1."""
    hue %= 360
    amount = saturation * min(lightness, 1 - lightness)

    def channel(offset: int) -> float:
        k = (offset + hue / 30) % 12
        return lightness - amount * max(-1.0, min(k - 3, 9 - k, 1.0))

    return [channel(0), channel(8), channel(4)]


def _unit(value: float | None) -> float | None:
    return None if value is None else min(max(value, 0.0), 1.0)


def _function_color(name: str, arguments: str) -> ColorValue:
    """``rgb()``, ``hsl()`` and ``hwb()`` in CSS Color 4's exact grammar, else ``None``.

    Commas only for ``rgb``/``rgba``/``hsl``/``hsla`` (and then no ``none``); ``rgb`` channels all
    numbers or all percentages; ``hsl`` and ``hwb`` saturation, lightness, whiteness and blackness
    percentages. A non-finite value is not evaluated.
    """
    legacy = "," in arguments
    parts = _color_arguments(arguments, legacy=legacy)
    if parts is None or "(" in arguments or (legacy and (name == "hwb" or "none" in parts)):
        return None
    alpha = _unit(_component(parts[3], 1.0)) if len(parts) == 4 else 1.0
    if alpha is None:
        return None
    channels: list[float] | None
    if name.startswith("rgb"):
        if len({part.endswith("%") for part in parts[:3] if part != "none"}) > 1:
            return None
        values = [_component(part, 255.0) for part in parts[:3]]
        channels = None if None in values else [v for v in values if v is not None]
    else:
        hue = _hue(parts[0])
        one, two = _unit(_percentage(parts[1])), _unit(_percentage(parts[2]))
        if hue is None or one is None or two is None:
            return None
        if name != "hwb":
            channels = [c * 255 for c in _hue_to_rgb(hue, one, two)]
        elif one + two >= 1:
            channels = [one / (one + two) * 255] * 3
        else:
            channels = [(c * (1 - one - two) + one) * 255 for c in _hue_to_rgb(hue, 1.0, 0.5)]
    if channels is None or not all(map(math.isfinite, channels)):
        return None
    return _with_alpha((_half_up(channels[0]), _half_up(channels[1]), _half_up(channels[2])), alpha)


def _with_alpha(rgb: Color, alpha: float) -> ColorValue:
    """``rgb`` at an alpha in 0..1: transparent, translucent, or opaque when near enough."""
    step = _half_up(alpha * 255)
    if step == 0:
        return "transparent"
    return rgb if step >= 255 - _CAMOUFLAGE else (*rgb, step)


def _color(value: str) -> ColorValue:
    """Evaluate one colour; ``None`` when it is not a colour this module can evaluate."""
    if value == "transparent":
        return "transparent"
    if value == "currentcolor":
        return CURRENT
    if value in _NAMED_COLORS:
        return _NAMED_COLORS[value]
    if value in _SYSTEM_COLORS:
        return _SYSTEM_COLORS[value]
    hexa = _HEX_COLOR.fullmatch(value)
    if hexa:
        digits = hexa.group(1)
        if len(digits) in (3, 4):
            digits = "".join(c * 2 for c in digits)
        if len(digits) not in (6, 8):
            return None
        rgb = (int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16))
        return _with_alpha(rgb, int(digits[6:], 16) / 255) if len(digits) == 8 else rgb
    call = _COLOR_CALL.fullmatch(value)
    return _function_color(call.group(1), call.group(2)) if call else None


_RESET_KEYWORDS: Final = frozenset({"inherit", "initial", "unset", "revert", "revert-layer"})


def _declared_backdrop(value: str) -> ColorValue:
    """The colour a ``background-color`` value declares.

    ``initial``, ``unset`` and ``revert`` leave no backdrop of their own (the parent shows);
    ``inherit`` paints the parent's own layer again (``INHERITED``, resolved by the caller);
    ``revert-layer`` is whatever an earlier layer says, so ``UNKNOWN``, as is any value that is
    not evaluated.
    """
    if not value:
        return None
    if value == "revert-layer":
        return UNKNOWN
    if value == "inherit":
        return INHERITED
    if value in _RESET_KEYWORDS:
        return "transparent"
    found = _color(value)
    return UNKNOWN if found is None else found


def _declared_text(value: str, *, initial: ColorValue, current: ColorValue) -> ColorValue:
    """The colour a ``color``, ``-webkit-text-fill-color`` or ``fill`` value declares.

    ``inherit`` and ``unset`` (these properties inherit) are ``INHERITED``, ``initial`` is
    ``initial`` and ``currentcolor`` is ``current``; a system colour is its marker.
    ``revert`` and ``revert-layer`` come from a sheet this module cannot see, so they and any
    value not evaluated are ``UNKNOWN``.
    """
    if not value:
        return None
    if value in ("inherit", "unset"):
        return INHERITED
    if value == "initial":
        return initial
    if value in _RESET_KEYWORDS:
        return UNKNOWN
    if value in _SYSTEM_COLORS:
        return SYSTEM_PREFIX + value
    found = _color(value)
    if found is None:
        return UNKNOWN
    return current if found == CURRENT else found


def _tokens(value: str, separators: str = " ") -> list[str]:
    """Split on ``separators`` outside parentheses in one pass."""
    tokens: list[str] = []
    depth = start = 0
    for index, char in enumerate(value):
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        elif char in separators and depth == 0:
            if index > start:
                tokens.append(value[start:index])
            start = index + 1
    if start < len(value):
        tokens.append(value[start:])
    return tokens


# The non-colour parts of a ``background`` shorthand. A token outside this allowlist that is not an
# evaluated colour may be a colour this module does not know, so the backdrop is ``UNKNOWN``.
_BACKGROUND_WORDS: Final = frozenset(
    {
        "none",
        "repeat",
        "repeat-x",
        "repeat-y",
        "no-repeat",
        "space",
        "round",
        "scroll",
        "fixed",
        "local",
        "border-box",
        "padding-box",
        "content-box",
        "left",
        "right",
        "top",
        "bottom",
        "center",
        "auto",
        "cover",
        "contain",
    }
)
_BACKGROUND_FUNCTIONS: Final = frozenset({"url", "calc", "min", "max", "clamp"})
# Only the gradients ``_gradient_stops`` reads are known images; ``-webkit-gradient()``,
# ``image()``, ``element()``, ``paint()``, ``cross-fade()`` and ``image-set()`` paint unknown
# colours.
_GRADIENT_NAME: Final = re.compile(r"(?:repeating-)?(?:linear|radial|conic)-gradient")


def _background_token(token: str) -> bool:
    if token in _BACKGROUND_WORDS or _number(token) is not None:
        return True
    name = _function_name(token)
    return name is not None and (
        name in _BACKGROUND_FUNCTIONS or bool(_GRADIENT_NAME.fullmatch(name))
    )


def _images_known(value: str) -> bool:
    """Whether every layer of a ``background-image`` is ``none``, a url or a known gradient.

    A CSS-wide keyword is only valid as the whole value; ``revert-layer`` is not known, nor is
    ``inherit``, which is the parent's layers painted again over its own.
    """
    if value in _RESET_KEYWORDS:
        return value not in ("revert-layer", "inherit")
    for layer in _tokens(value, ","):
        name = _function_name(layer.strip())
        if layer.strip() != "none" and not (
            name == "url" or (name is not None and _GRADIENT_NAME.fullmatch(name))
        ):
            return False
    return True


def first_color(value: str) -> ColorValue:
    """The colour of a ``background`` shorthand; ``UNKNOWN`` if any part is not understood.

    Only the last comma-separated layer may hold a colour, and only one. A CSS-wide keyword is
    valid only as the whole value (no colour of its own, or ``UNKNOWN`` for ``revert-layer``);
    beside anything else the declaration is invalid, so a keyword in a layer is ``UNKNOWN``.
    """
    if value in _RESET_KEYWORDS:
        return UNKNOWN if value == "revert-layer" else None
    layers = _tokens(value, ",")
    found: ColorValue = None
    for index, layer in enumerate(layers):
        colours: list[ColorValue] = []
        for token in _tokens(layer, " /"):
            colour = _color(token)
            if colour is not None:
                colours.append(colour)
            elif not _background_token(token):
                return UNKNOWN
        if colours and (len(colours) > 1 or index != len(layers) - 1):
            return UNKNOWN
        found = colours[0] if colours else found
    return found


def legacy_color(value: str) -> ColorValue:
    """HTML's rules for parsing a legacy colour (``bgcolor``, ``<font color>``, ``<body text>``).

    Every non-empty value other than ``transparent`` is some colour, ``ffffff`` and
    ``chucknorris`` included.
    """
    value = value.strip(" \t\n\f\r")
    ascii_lower = value.lower() if value.isascii() else ""
    if not value or ascii_lower == "transparent":
        return None
    if ascii_lower in _NAMED_COLORS:
        return _NAMED_COLORS[ascii_lower]
    hexa = "0123456789abcdef"
    if len(value) == 4 and value[0] == "#" and all(c in hexa for c in value[1:].lower()):
        r, g, b = (int(c, 16) * 17 for c in value[1:].lower())
        return r, g, b
    text = "".join("00" if ord(c) > 0xFFFF else c for c in value[:COLOUR_TEXT_CHARS])[
        :COLOUR_TEXT_CHARS
    ]
    text = text.removeprefix("#")
    text = "".join(c if c in hexa or c in hexa.upper() else "0" for c in text)
    while not text or len(text) % 3:
        text += "0"
    size = len(text) // 3
    parts = [text[0:size], text[size : 2 * size], text[2 * size :]]
    if size > 8:
        parts = [part[size - 8 :] for part in parts]
        size = 8
    while size > 2 and all(part[0] == "0" for part in parts):
        parts = [part[1:] for part in parts]
        size -= 1
    red, green, blue = (int(part[:2], 16) for part in parts)
    return red, green, blue


_SIZE_KEYWORDS: Final = frozenset(
    {
        "xx-small",
        "x-small",
        "small",
        "medium",
        "large",
        "x-large",
        "xx-large",
        "xxx-large",
        "initial",
    }
)


# --- constant math functions -----------------------------------------------------------------

_MATH_FUNCTIONS: Final = frozenset({"calc", "min", "max", "clamp"})
_FUNCTION: Final = re.compile(r"(-(?:webkit|moz)-)?([a-z][a-z0-9-]*)\(")
_MATH_TOKEN: Final = re.compile(
    r"(?P<space>\s*)(?:(?P<num>[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?)(?P<unit>[a-z%]*)"
    r"|(?P<fn>-?[a-z][a-z0-9-]*)\(|(?P<op>[-+*/(),)])|(?P<word>[^\s()+*/,-]+))"
)
_CONSTANTS: Final = {
    "infinity": math.inf,
    "nan": math.nan,
    "pi": math.pi,
    "e": math.e,
}
_DEEP: Final = float("-inf")  # fails closed: below every hiding threshold
_Token = tuple[str, str, str, bool]  # kind (num, fn, op, word), text, unit, space before
_Val = tuple[float | None, bool]  # a value or upper bound (None: unknown), and whether exact
_UNKNOWN: Final[_Val] = (None, False)


class _Bail(Exception):
    """The expression is not one this module understands."""


class _FailClosed(Exception):
    """Too deeply nested, or a function this module does not implement."""


def _function_name(value: str) -> str | None:
    """The name of the function a value starts with, without a vendor prefix."""
    match = _FUNCTION.match(value)
    return match.group(2) if match else None


def _canonical(name: str) -> str:
    return name.removeprefix("-webkit-").removeprefix("-moz-")


def _math_tokens(text: str) -> list[_Token] | None:
    tokens: list[_Token] = []
    position = 0
    while position < len(text):
        match = _MATH_TOKEN.match(text, position)
        if match is None:
            return None if text[position:].strip() else tokens
        position = match.end()
        for kind in ("num", "fn", "op", "word"):
            if match.group(kind) is not None:
                tokens.append(
                    (kind, match.group(kind), match.group("unit") or "", bool(match.group("space")))
                )
                break
    return tokens


def _divide(left: float, right: float) -> float:
    if right != 0:
        return left / right
    return math.nan if left == 0 or math.isnan(left) else math.copysign(math.inf, left)


def _nonfinite(value: _Val) -> bool:
    return value[1] and value[0] is not None and not math.isfinite(value[0])


class _MathParser:
    """Evaluates ``calc()``, ``min()``, ``max()`` and ``clamp()`` over constants only.

    ``%`` (unless ``percent`` gives its scale) and the units relative to the font (unless ``em``
    and ``root`` give the pixels of an em and a root em; each unit at the least share of one it
    can be) are unknown, and ``unresolved`` records that one was read. ``min()`` and ``clamp()``
    still give an upper bound, which is all the hiding checks need. Any other function fails
    closed.

    A unit or word nothing here resolves (viewport and container units, the font units other than
    ``em`` and ``rem``, an unknown unit) is unknown too, and ``opaque`` records that one was read:
    the upper bound then says nothing of how small the size can be.

    ``rejected`` records a form a browser rejects whole (a unit or word not recognised, a product
    or quotient of two lengths, a sum or argument list mixing a number and a length), and
    ``poisoned`` a form whose result depends on the range of the finite numbers an engine holds
    (single precision overflows past about 3e38 to an infinity, and an infinity times zero is NaN,
    which draws at zero; it flushes a number below about 1e-45 to zero); both fail closed. Rounding
    and cancellation are not checked.

    Every exact number read or formed (a literal, a sum, a product, a quotient, a function
    result) must be zero or lie within ``1 / _MAX_MAGNITUDE`` to ``_MAX_MAGNITUDE``. ``reach`` is
    a rough bound of how far an unknown operand can grow, in units of one: each unknown leaf and
    each number that scales an unknown size multiplies it (by at least 2, so a sum of leaves stays
    within it), and an exact operand joined to an unknown one or a bound (in a sum, a difference,
    ``min()``, ``max()`` or ``clamp()``) is added to it. A non-finite operand met by an unknown
    one, a zero divisor of a value not exact, and a line-height unit read against a known size
    (it has no bound) poison too.
    """

    def __init__(
        self,
        tokens: list[_Token],
        percent: float | None,
        em: float | None = None,
        root: float | None = None,
    ) -> None:
        self.tokens = tokens
        self.index = 0
        self.percent = percent
        self.em = em
        self.root = root
        self.unresolved = False
        self.opaque = False
        self.rejected = False
        self.poisoned = False
        self.reach = 1.0
        self.dim = 0  # of the value read last: 0 a number, 1 a length, more a product of lengths

    def _meet(self, left: _Val, right: _Val) -> None:
        if (left[0] is None and _nonfinite(right)) or (right[0] is None and _nonfinite(left)):
            self.poisoned = True

    def _seal(self, value: _Val) -> _Val:
        """An exact number past ``_MAX_MAGNITUDE``, or a nonzero one below its reciprocal, may
        overflow or underflow to zero in some engine."""
        if value[1] and value[0] is not None and math.isfinite(value[0]) and value[0] != 0:
            self.poisoned = (
                self.poisoned or not 1 / _MAX_MAGNITUDE <= abs(value[0]) <= _MAX_MAGNITUDE
            )
        return value

    def _reach(self, *, add: float = 0.0, factor: float = 1.0) -> None:
        self.reach = (self.reach + add) * factor
        self.poisoned = self.poisoned or not self.reach <= _MAX_MAGNITUDE

    def _exposed(self, left: _Val, right: _Val) -> None:
        """An exact operand joined to one that is not (unknown or a bound) adds to what it may
        reach."""
        if left[1] != right[1]:
            exact = right if right[1] else left
            self._reach(add=abs(exact[0] if exact[0] is not None else math.inf))

    def _scale(self, left: _Val, right: _Val, sign: str) -> None:
        """A number that multiplies or divides an unknown size scales what it may reach."""
        if left[1] == right[1]:
            return
        known = right if right[1] else left
        if sign == "/" and known is left:
            return
        factor = known[0]
        if factor is None or factor == 0:
            return
        magnitude = abs(factor)
        self._reach(factor=max(magnitude, 1 / magnitude) if math.isfinite(magnitude) else math.inf)

    def _peek(self, kind: str, *texts: str) -> bool:
        if self.index >= len(self.tokens):
            return False
        token = self.tokens[self.index]
        return token[0] == kind and token[1] in texts

    def _next(self) -> _Token:
        if self.index >= len(self.tokens):
            raise _Bail
        self.index += 1
        return self.tokens[self.index - 1]

    def _expect(self, text: str) -> None:
        if self.index < len(self.tokens) and self._next()[1] != text:  # end of input closes
            raise _Bail

    def done(self) -> bool:
        return self.index == len(self.tokens)

    def total(self, depth: int) -> _Val:
        value = self._product(depth)
        dim = self.dim
        while self._peek("op", "+", "-"):
            _, sign, _, spaced = self._next()
            if not spaced or not (self.index < len(self.tokens) and self.tokens[self.index][3]):
                raise _Bail  # CSS Values 4: a binary + or - has whitespace on both sides
            left, right = value[0], self._product(depth)
            self._meet(value, right)
            self._exposed(value, right)
            self.rejected = self.rejected or dim != self.dim
            if left is None or right[0] is None or not (value[1] and right[1]):
                value = _UNKNOWN
            else:
                value = self._seal((left + right[0] if sign == "+" else left - right[0], True))
        self.dim = dim
        return value

    def _product(self, depth: int) -> _Val:
        value = self._operand(depth)
        dim = self.dim
        while self._peek("op", "*", "/"):
            sign = self._next()[1]
            left, right = value[0], self._operand(depth)
            self._meet(value, right)
            self._scale(value, right, sign)
            if sign == "/" and not value[1] and right[1] and right[0] == 0:
                self.poisoned = True
            self.rejected = self.rejected or bool(self.dim and (dim or sign == "/"))
            dim += self.dim if sign == "*" else 0
            zero = (value[1] and left == 0 and not _nonfinite(right)) or (
                right[1] and right[0] == 0 and not _nonfinite(value)
            )
            if sign == "*" and zero:
                value = (0.0, True)
            elif left is None or right[0] is None or not (value[1] and right[1]):
                value = _UNKNOWN
            elif sign == "*":
                value = self._seal((left * right[0], True))
            else:
                value = self._seal((_divide(left, right[0]), True))
        self.dim = dim
        return value

    def _operand(self, depth: int) -> _Val:
        if depth > MAX_MATH_DEPTH:
            raise _FailClosed
        kind, text, unit, _ = self._next()
        if kind == "num":
            return self._number(text, unit)
        if kind == "op" and text in "+-":
            value = self._operand(depth + 1)
            return (-value[0], value[1]) if text == "-" and value[0] is not None else value
        if kind == "op" and text == "(":
            value = self.total(depth + 1)
            self._expect(")")
            return value
        if kind == "fn":
            name = _canonical(text)
            if name in _MATH_FUNCTIONS:
                return self._call(name, depth + 1)
            raise _FailClosed
        if kind == "word":
            self.dim = 0
            if text in _CONSTANTS:
                return _CONSTANTS[text], True
            self.opaque = self.rejected = True
            return _UNKNOWN
        raise _Bail

    def _number(self, text: str, unit: str) -> _Val:
        try:
            number = float(text)
        except (ValueError, OverflowError):
            raise _Bail from None
        self.dim = int(unit != "")
        if unit != "" and unit not in _KNOWN_UNITS:
            self.rejected = True
        if number != 0 and unit not in _RESOLVABLE_UNITS:
            self.opaque = True
        known = self._known(number, unit)
        if known is not None:
            if unit in _LINE_UNITS:
                self.poisoned = True  # the parent's line height is set freely: no bound
            return self._seal((known, True))
        if number == 0:
            self.opaque = self.opaque or unit not in _KNOWN_UNITS
            return 0.0, True
        if unit in _RELATIVE_UNITS:
            self.unresolved = True
        self._reach(factor=max(abs(number), 1 / abs(number), 2.0))
        return _UNKNOWN

    def _known(self, number: float, unit: str) -> float | None:
        if unit == "":
            return number
        if unit in _ABSOLUTE_UNITS:
            return number * _ABSOLUTE_UNITS[unit]
        if unit == "%" and self.percent is not None:
            return number * self.percent
        if unit in _FONT_UNITS and self.em is not None:
            return number * float(_FONT_UNITS[unit]) * self.em
        if unit in _ROOT_UNITS and self.root is not None:
            return number * float(_ROOT_UNITS[unit]) * self.root
        return None

    def _call(self, name: str, depth: int) -> _Val:
        args = [self.total(depth)]
        dims = {self.dim}
        while self._peek("op", ","):
            self._next()
            args.append(self.total(depth))
            dims.add(self.dim)
        self._expect(")")
        self.rejected = self.rejected or len(dims) > 1
        self.dim = max(dims)
        if not all(a[1] for a in args):
            self.poisoned = self.poisoned or any(_nonfinite(a) for a in args)
            for a in args:
                if a[1]:
                    self._reach(add=abs(a[0] if a[0] is not None else math.inf))
        known = [a[0] for a in args if a[0] is not None]
        exact = all(a[1] for a in args)
        if any(math.isnan(v) for v in known):
            return math.nan, True
        if name == "calc":
            if len(args) != 1:
                raise _Bail
            return args[0]
        if name == "min":
            return (min(known), exact) if known else _UNKNOWN
        if name == "max":
            return (max(known), True) if exact and known else _UNKNOWN
        if len(args) != 3:
            raise _Bail
        low, value, high = args
        if low[1] and high[1] and low[0] is not None and high[0] is not None:
            if value[1] and value[0] is not None:
                return max(low[0], min(value[0], high[0])), True
            return max(low[0], high[0]), False
        return _UNKNOWN


class _Read(NamedTuple):
    value: float | None  # the value or an upper bound
    exact: bool
    opaque: bool  # read a unit or word that is not resolved: any size, so it may be tiny


_UNREAD: Final = _Read(None, False, False)


def _readable_clamp(value: str) -> bool:
    """Whether ``value`` is one outermost, unprefixed ``clamp()`` whose first value is an absolute
    length of at least ``_READABLE_PX`` pixels (digits, one unit, nothing escaped): it is never
    smaller than that, if the rest of it is a form a browser accepts (see ``_MathParser``)."""
    match = _CLAMP_HEAD.match(value)
    if match is None:
        return False
    if float(match.group("minimum")) * _ABSOLUTE_UNITS[match.group("unit")] < _READABLE_PX:
        return False
    depth = 0
    for index in range(len("clamp"), len(value)):
        if value[index] == "(":
            depth += 1
        elif value[index] == ")":
            depth -= 1
            if depth == 0:
                return index == len(value) - 1
    return False


def _math_read(
    value: str,
    percent: float | None = None,
    em: float | None = None,
    root: float | None = None,
    *,
    resolved: bool = False,
    length: bool = False,
) -> _Read:
    """A constant math function: its value and whether it is exact (else an upper bound) and
    whether it read an opaque unit. Not understood, or (with ``resolved``) where it
    reads a unit relative to the font or a percentage that ``em``, ``root`` and ``percent`` do not
    give: nothing, but ``opaque`` where one read was.

    A function that is not implemented (``var()`` and ``env()`` are resolved before this), a
    non-finite result and nesting past the limit fail closed: ``-inf``, under every threshold, and
    ``opaque`` (any size, so it never gives the spacing in ems a size), as does a non-finite
    operand met by an unknown one. A ``clamp()`` with a readable first value (``_readable_clamp``)
    that holds only forms a browser accepts is never ``opaque`` for a unit not resolved: it is read
    at its upper bound.

    With ``length``, a result that is not a length (a number, or a product or quotient of lengths)
    is a form a browser rejects, and ``opaque``.
    """
    name = _function_name(value)
    if name is None:
        return _UNREAD
    if name not in _MATH_FUNCTIONS:
        return _Read(_DEEP, True, True)
    tokens = _math_tokens(value)
    if tokens is None:
        return _UNREAD
    parser = _MathParser(tokens, percent, em, root)
    try:
        result = parser.total(0)
    except _FailClosed:
        return _Read(_DEEP, True, True)
    except _Bail:
        return _UNREAD
    if not parser.done():
        return _UNREAD
    if length and parser.dim != 1:
        parser.rejected = True
    if parser.poisoned:
        return _Read(_DEEP, True, True)
    if result[0] is None and not parser.opaque:
        return _UNREAD
    opaque = parser.rejected or (parser.opaque and not _readable_clamp(value))
    if resolved and parser.unresolved:
        return _Read(None, False, opaque)
    if result[0] is not None and not math.isfinite(result[0]):
        return _Read(_DEEP, True, True)
    return _Read(result[0], result[1], opaque)


def _math_result(
    value: str,
    percent: float | None = None,
    em: float | None = None,
    root: float | None = None,
    *,
    resolved: bool = False,
) -> tuple[float | None, bool]:
    """The value of a constant math function and whether it is exact (else an upper bound);
    ``None`` if not understood."""
    read = _math_read(value, percent, em, root, resolved=resolved)
    return read.value, read.exact


def _font_relative(value: str) -> bool:
    """Whether a math function reads a unit relative to the font, or a percentage."""
    tokens = _math_tokens(value) or []
    return any(kind == "num" and unit in _RELATIVE_UNITS for kind, _, unit, _ in tokens)


def _math_value(value: str, percent: float | None = None) -> float | None:
    """The value (or an upper bound) of a constant math function, ``None`` if not understood."""
    return _math_result(value, percent)[0]


def _math_exact(value: str, percent: float | None = None) -> float | None:
    """The value of a constant math function, ``None`` where it is not exactly known."""
    result, exact = _math_result(value, percent)
    return result if exact else None


_STRICT_LENGTH: Final = re.compile(r"(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?[a-z]+")


def _size_flag(value: str) -> Flag:
    """Classify one size value: only an absolute length or keyword may clear a tiny size.

    A function that cannot be evaluated is tiny, and so is one that reads a unit not resolved
    (a viewport unit).
    """
    read = _math_read(value, length=True)
    if read.opaque:
        return Flag.ON  # a browser may drop it, and keep a smaller size declared before
    constant = read.value
    if constant is not None:
        return Flag.ON if constant <= _TINY_PX else Flag.INHERIT
    if _function_name(value) is not None:
        return Flag.ON  # a function that is not evaluated could be any size
    number = _number(value)
    if number is not None:
        size, unit = number
        if size <= 0:
            return Flag.ON
        if unit in _ABSOLUTE_UNITS:
            if _tiny(size, unit):
                return Flag.ON
            return Flag.OFF if _STRICT_LENGTH.fullmatch(value.lstrip("+")) else Flag.INHERIT
        return Flag.ON if size < _RELATIVE_FLOORS.get(unit, 1.0) else Flag.INHERIT
    return Flag.OFF if value in _SIZE_KEYWORDS else Flag.INHERIT


def _font_size(value: str) -> Flag | None:
    return _size_flag(value) if value else None


def _before_slash(token: str) -> str:
    """The part of a shorthand token before a ``/`` outside parentheses."""
    depth = 0
    for index, char in enumerate(token):
        if char == "(":
            depth += 1
        elif char == ")":
            depth = max(depth - 1, 0)
        elif char == "/" and depth == 0:
            return token[:index]
    return token


def _is_size(head: str) -> bool:
    number = _number(head)
    return head in _SIZE_KEYWORDS or (number is not None and bool(number[1] or number[0] == 0))


def _shorthand_size(value: str) -> Flag | None:
    """The ``font`` shorthand can set a tiny size but never clears an inherited one.

    Validating the shorthand grammar (prefix words, line-height, family list) is a source of
    fail-open gaps, so only the ``font-size`` longhand clears. Any tiny size token hides; the rest
    inherits. A mail that resets its size with ``font:`` under a zero-size parent is over-hidden
    and noted.
    """
    if not value:
        return None
    tiny = any(
        (_is_size(head) or _function_name(head) is not None) and _size_flag(head) is Flag.ON
        for head in map(_before_slash, _tokens(value))
    )
    return Flag.ON if tiny else Flag.INHERIT


def _visibility(value: str) -> Flag:
    name = _function_name(value)
    if value in ("hidden", "collapse") or name is not None:
        return Flag.ON
    return Flag.OFF if value in ("visible", "initial") else Flag.INHERIT


_OFFSET_KEYWORDS: Final = frozenset({"auto", "none", "hanging", "each-line", *_RESET_KEYWORDS})


@dataclass(frozen=True, slots=True)
class _Reach:
    """How far an offset may go and still be read as near its place; all lengths reach back
    ``_NEAR_PX`` (or ``low_pct`` percent). ``other`` is the most of a viewport or font-relative
    unit (``vw``, ``ex``...)."""

    high_px: float
    high_em: float
    low_pct: float
    high_pct: float
    other: float


# A vertical margin is ordinary spacing; everything else moves content sideways or off the box.
_GENEROUS: Final = _Reach(_FAR_PX, _MAX_EM, 0.0, 100.0, 100.0)
_TIGHT: Final = _Reach(_NEAR_PX, _NEAR_PX / _EM_PX, 0.0, 50.0, 0.0)
_CENTERING: Final = _Reach(_NEAR_PX, _NEAR_PX / _EM_PX, -50.0, 50.0, 0.0)
# Font-relative units other than em and rem, in pixels at a 16 px font.
_FONT_UNIT_PX: Final = {
    "ex": 8.0,
    "ch": 8.0,
    "rex": 8.0,
    "rch": 8.0,
    "cap": 11.2,
    "rcap": 11.2,
    "ic": 16.0,
    "ric": 16.0,
    "lh": 19.2,
    "rlh": 19.2,
}
# A horizontal margin reaches further ahead than the other sideways offsets: Word and Outlook
# indent a nested quote by 36 pt a level (or 0.5 in), and a margin is not positioning.
_SIDE_MARGIN: Final = _Reach(600.0, 40.0, 0.0, 50.0, 0.0)
_HORIZONTAL_MARGINS: Final = frozenset(
    {"margin-left", "margin-right", "margin-inline", "margin-inline-start", "margin-inline-end"}
)
_VERTICAL_MARGINS: Final = frozenset(
    {"margin-top", "margin-bottom", "margin-block", "margin-block-start", "margin-block-end"}
)


def _reach(name: str, index: int) -> _Reach:
    """The reach of the ``index``-th value of an offset property."""
    if name in _VERTICAL_MARGINS:
        return _GENEROUS
    if name == "translate":
        return _CENTERING
    if name in _HORIZONTAL_MARGINS:
        return _SIDE_MARGIN
    if name == "margin":  # top, right, bottom, left: the values with an even index are vertical
        return _GENEROUS if index in (0, 2) else _SIDE_MARGIN
    return _TIGHT


def _offset_benign(token: str, reach: _Reach) -> bool:
    """Whether one offset is near its place: a keyword, zero, an absolute length from -100 px up
    to ``reach``, em or rem likewise, or a relative one within ``reach``. Anything else, a
    function included, is far away."""
    if token in _OFFSET_KEYWORDS:
        return True
    number = _number(token)
    if number is None or not math.isfinite(number[0]):
        return False
    value, unit = number
    if unit == "":
        return value == 0
    if unit in _ABSOLUTE_UNITS:
        return -_NEAR_PX <= value * _ABSOLUTE_UNITS[unit] <= reach.high_px
    if unit in ("em", "rem"):
        return value * _EM_PX >= -_NEAR_PX and value <= reach.high_em
    if unit in _FONT_UNIT_PX:
        pixels = value * _FONT_UNIT_PX[unit]
        return -_NEAR_PX <= pixels <= min(reach.high_px, reach.high_em * _EM_PX)
    if unit == "%":
        return reach.low_pct <= value <= reach.high_pct
    return 0 <= value <= reach.other


def _offsets_benign(name: str, value: str) -> bool:
    tokens = _tokens(value)
    # a single margin value applies to every side, the horizontal ones included
    if name == "margin" and len(tokens) == 1:
        return _offset_benign(tokens[0], _SIDE_MARGIN)
    return all(_offset_benign(token, _reach(name, index)) for index, token in enumerate(tokens))


def _plain_scale(text: str) -> bool:
    number = _number(text)
    if number is None or number[1] not in ("", "%") or not math.isfinite(number[0]):
        return False
    return _MIN_SCALE <= abs(number[0] / (100 if number[1] == "%" else 1)) <= _MAX_SCALE


def _plain_angle(text: str) -> bool:
    number = _number(text)
    if number is None or not math.isfinite(number[0]):
        return False
    return number[1] in ("deg", "grad", "rad", "turn") or (number[1] == "" and number[0] == 0)


def _calls(value: str) -> list[tuple[str, list[str]]]:
    """Every outermost function call in a value, name and arguments, in one pass."""
    calls: list[tuple[str, list[str]]] = []
    position = 0
    while (opening := value.find("(", position)) >= 0:
        start = opening
        while start > position and (
            (value[start - 1].isascii() and value[start - 1].isalnum()) or value[start - 1] == "-"
        ):
            start -= 1
        arguments, position = _arguments(value, opening + 1)
        calls.append((_canonical(value[start:opening]), [a.strip() for a in arguments]))
    return calls


def _zero_length(text: str) -> bool:
    number = _number(text)
    return number is not None and number[0] == 0


def _transform_kind(name: str, arguments: list[str]) -> str | None:
    """What a transform function is, when it is benign: a short translate, a scale between half
    and double, or a rotation by a plain angle."""
    if name == "translatez":
        return "translate" if len(arguments) == 1 and _zero_length(arguments[0]) else None
    if name in ("translate", "translatex", "translatey", "translate3d"):
        count = {"translate": (1, 2), "translate3d": (3, 3)}.get(name, (1, 1))
        if not count[0] <= len(arguments) <= count[1]:
            return None
        if name == "translate3d" and not _zero_length(arguments[2]):
            return None
        return "translate" if all(_offset_benign(a, _CENTERING) for a in arguments[:2]) else None
    if name in ("scale", "scalex", "scaley") and 1 <= len(arguments) <= (
        2 if name == "scale" else 1
    ):
        return "scale" if all(map(_plain_scale, arguments)) else None
    if name in ("rotate", "rotatez") and len(arguments) == 1:
        return "rotate" if _plain_angle(arguments[0]) else None
    if name == "rotate" and len(arguments) == 3:  # about a point, as SVG writes it
        about = all(_offset_benign(a, _CENTERING) for a in arguments[1:])
        return "rotate" if _plain_angle(arguments[0]) and about else None
    return None


def svg_transform(value: str) -> str:
    """An SVG ``transform`` attribute (unitless numbers, spaces or commas) as CSS."""
    parts: list[str] = []
    for name, arguments in _calls(value):
        numbers = [
            number for argument in arguments for number in argument.replace(",", " ").split()
        ]
        unit = (
            "px"
            if name.startswith("translate")
            else "deg"
            if name.startswith(("rotate", "skew"))
            else ""
        )
        for index, number in enumerate(numbers):
            if unit and _bare_number(number) and (unit == "px" or index == 0):
                numbers[index] = number + unit
            elif name == "rotate" and index > 0 and _bare_number(number):
                numbers[index] = number + "px"  # the centre of the rotation
        parts.append(f"{name}({', '.join(numbers)})")
    return " ".join(parts)


def _bare_number(text: str) -> bool:
    number = _number(text)
    return number is not None and number[1] == ""


def _transform_hides(value: str) -> bool:
    """Whether a transform is anything but ``none`` or at most one benign function of each kind.

    Matrices, skews, perspective, 3D functions and unknown functions are not benign; neither is
    a second scale, which would compound.
    """
    if not value or value in _NO_EFFECT:
        return False
    calls = _calls(value)
    kinds = [_transform_kind(name, arguments) for name, arguments in calls]
    return not calls or None in kinds or len(set(kinds)) != len(kinds)


def _scale_hides(value: str) -> bool:
    tokens = value.split()
    return (
        bool(value)
        and value not in _NO_EFFECT
        and not (1 <= len(tokens) <= 2 and all(map(_plain_scale, tokens)))
    )


def _rotate_hides(value: str) -> bool:
    tokens = value.split()
    if not value or value in _NO_EFFECT:
        return False
    return not (
        (len(tokens) == 1 and _plain_angle(tokens[0]))
        or (len(tokens) == 2 and tokens[0] == "z" and _plain_angle(tokens[1]))
    )


def _transparent(value: str) -> bool:
    """Whether an ``opacity`` value renders as nothing (below one 8-bit alpha step); a function
    that is not evaluated may, so it does too."""
    number = _number(value)
    if number is not None:
        return number[0] / (100 if number[1] == "%" else 1) < _ALPHA_STEP
    constant = _math_exact(value, 0.01)
    if constant is None:
        return _function_name(value) is not None
    return constant < _ALPHA_STEP


def _alpha_step(amount: float) -> Fraction:
    """An opacity as the 8-bit step a browser composites with."""
    amount = 0.0 if math.isnan(amount) else min(max(amount, 0.0), 1.0)
    return Fraction(_half_up(amount * 255), 255)


def _opacity(value: str) -> Fraction:
    """What an ``opacity`` or ``fill-opacity`` value multiplies by: a math function by its value
    (zero where that is not exactly known), a keyword or garbage (which a browser ignores) by
    one."""
    number = _number(value)
    if number is not None:
        return _alpha_step(number[0] / (100 if number[1] == "%" else 1))
    constant = _math_exact(value, 0.01)
    if constant is None:
        return Fraction(0) if _function_name(value) is not None else ONE
    return _alpha_step(constant)


# A blur radius that leaves text readable; nested blurs add up to it (a sum is no less than
# what blurs compose to).
BLUR_PX: Final = Fraction(1)
BLURRED: Final = 2 * BLUR_PX  # where a sum of blurs stops counting


def _blur_radius(argument: str) -> Fraction | None:
    """A ``blur()`` radius in pixels (an em counted as 16), or ``None`` where it is not read or
    blurs past ``BLUR_PX`` on its own."""
    if not argument:
        return Fraction(0)
    length = _length(argument)
    if isinstance(length, str) or length[0] < 0:
        return None
    radius, unit = length
    if unit in _EXACT_UNITS:
        radius *= _EXACT_UNITS[unit]
    elif unit in ("em", "rem"):
        radius *= int(_EM_PX)
    elif radius != 0:
        return None
    return radius if radius <= BLUR_PX else None


def _shadow_benign(argument: str) -> bool:
    """A ``drop-shadow()`` of two or three plain lengths and at most one colour: it paints a
    shadow under the text and takes nothing away."""
    lengths = colours = 0
    for token in _tokens(argument):
        number = _number(token)
        if number is not None and math.isfinite(number[0]) and (number[1] or number[0] == 0):
            lengths += 1
            if lengths == 3 and number[0] < 0:
                return False
        elif _color(token) is not None:
            colours += 1
        else:
            return False
    return 2 <= lengths <= 3 and colours <= 1


def _filter_effect(value: str) -> tuple[Fraction, Fraction] | None:
    """The opacity a ``filter`` composites with (0 under one alpha step) and the radius it blurs
    by, or ``None`` when it may hide text another way. Read are ``none``, a CSS-wide keyword, and
    at most one each of ``opacity()``, a ``blur()`` within ``BLUR_PX`` and ``drop-shadow()``. A
    colour function (``brightness()``, ``grayscale()``, ``hue-rotate()``...) changes the text and
    its backdrop apart, which is not modelled, so it is ``None``, as are ``url()`` and the rest."""
    if not value or value in _NO_EFFECT:
        return ONE, Fraction(0)
    fade, blur = ONE, Fraction(0)
    seen: set[str] = set()
    for token in _tokens(value):
        match = _FUNCTION.match(token)
        if match is None or match.group(1):
            return None
        name = match.group(2)
        arguments, end = _arguments(token, match.end())
        if end != len(token) or name in seen or len(arguments) != 1:
            return None
        seen.add(name)
        argument = arguments[0].strip()
        if name == "opacity":
            number = _number(argument) if argument else (1.0, "")
            if number is None or number[1] not in ("", "%") or not number[0] >= 0:
                return None
            amount = number[0] / (100 if number[1] == "%" else 1)
            fade = Fraction(0) if amount < _ALPHA_STEP else _alpha_step(amount)
        elif name == "blur":
            radius = _blur_radius(argument)
            if radius is None:
                return None
            blur = radius
        elif not (name == "drop-shadow" and _shadow_benign(argument)):
            return None
    return fade, blur


def _own_fade(name: str, value: str) -> Fade:
    if value == "inherit":
        return Fade(inherits=frozenset({name})) if name in ("opacity", "filter") else NO_FADE
    if name == "filter":
        fade, blur = _filter_effect(value) or (ONE, Fraction(0))
        return Fade(filter=fade, blur=blur)
    if name == "opacity":
        return Fade(opacity=_opacity(value))
    return Fade(fill=_opacity(value))


# Compositing a layer with anything but ``normal`` can turn its text into its backdrop's colour.
_BLEND_BENIGN: Final = frozenset({"normal", "initial", "unset", "revert"})


# --- sizes, spacing and scale, exactly -----------------------------------------------------------

_EXACT_UNITS: Final = {
    "px": Fraction(1),
    "pt": Fraction(4, 3),
    "pc": Fraction(16),
    "in": Fraction(96),
    "cm": Fraction(9600, 254),
    "mm": Fraction(960, 254),
    "q": Fraction(240, 254),
}
# Where a mail without a doctype renders in quirks mode, a bare number is pixels.
_QUIRKS: Final = {**_EXACT_UNITS, "": Fraction(1)}
# A clipped box, or a line, no taller or wider than half an em hides what it holds: less than
# the height of a lower-case letter.
_CLIPPING_PX: Final = Fraction(8)
_CLIPPING_EM: Final = Fraction(1, 2)
# Spacing that keeps glyphs (and words) apart without overlapping them or pushing them away.
_LETTER_SPACING: Final = ((Fraction(-3), Fraction(16)), (Fraction(-1, 5), ONE))
_WORD_SPACING: Final = ((Fraction(-8), Fraction(32)), (Fraction(-1, 2), Fraction(2)))
# The floors one declaration has, for what many multiply to: a point, a tenth of the size last
# known, half the scale.
TINY_PX: Final = Fraction(4, 3)
_FLOOR: Final = Fraction(1, 10)
MIN_SCALE: Final = Fraction(1, 2)
# Products are rounded down onto this grid and kept below it, so their integers stay small;
# rounding down can only hide more.
_GRID: Final = 1 << 64
_KEYWORD_PX: Final = {
    "xx-small": 9,
    "x-small": 10,
    "small": 13,
    "medium": 16,
    "large": 18,
    "x-large": 24,
    "xx-large": 32,
    "xxx-large": 48,
    "initial": 16,
}
SMALLER: Final = Fraction(5, 6)
_SYSTEM_FONTS: Final = frozenset(
    {"caption", "icon", "menu", "message-box", "small-caption", "status-bar"}
)


def settle(value: Fraction) -> Fraction:
    """``value`` (not negative) on the grid, rounded down."""
    if value >= _GRID:
        return Fraction(_GRID)
    if value.denominator <= _GRID:
        return value
    return Fraction(value.numerator * _GRID // value.denominator, _GRID)


_STRICT_NUMBER: Final = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?")
# Units relative to the font, as the least they can be of an em; prefixed with r, of the root's.
_FONT_UNITS: Final = {
    "em": ONE,
    "ex": Fraction(1, 2),
    "ch": Fraction(1, 2),
    "cap": Fraction(1, 2),
    "ic": Fraction(1, 2),
    "lh": Fraction(1, 2),
}
_ROOT_UNITS: Final = {f"r{unit}": factor for unit, factor in _FONT_UNITS.items()}
_RELATIVE_UNITS: Final = frozenset({"%", *_FONT_UNITS, *_ROOT_UNITS})
_VIEWPORT_UNITS: Final = frozenset(
    {f"{size}{axis}" for size in ("", "s", "l", "d") for axis in ("vw", "vh", "vi", "vb")}
    | {f"{size}{bound}" for size in ("", "s", "l", "d") for bound in ("vmin", "vmax")}
    | {f"cq{axis}" for axis in ("w", "h", "i", "b", "min", "max")}
)
_SPACING_ROOT: Final = frozenset({"rem", "rex", "rch", "rcap", "ric"})
_SPACING_EMS: Final = {
    "%": Fraction(1, 100),
    **dict.fromkeys(("em", "ex", "ch", "cap", "ic", *_SPACING_ROOT), ONE),
}
_LEADING_UNITS: Final = {
    "": ONE,
    "%": Fraction(1, 100),
    **{unit: factor for unit, factor in {**_FONT_UNITS, **_ROOT_UNITS}.items() if "lh" not in unit},
}
_KNOWN_UNITS: Final = frozenset({*_QUIRKS, "%", *_FONT_UNITS, *_ROOT_UNITS, *_VIEWPORT_UNITS})
_READABLE_PX: Final = 8
_MAX_MAGNITUDE: Final = 1e30  # a browser computes in single precision, to about 3e38
_LINE_UNITS: Final = frozenset({"lh", "rlh"})
_RESOLVABLE_UNITS: Final = frozenset({"", *_ABSOLUTE_UNITS, "%", "em", "rem"})
_PLAIN_NUMBER: Final = r"(?:[0-9]{1,6}(?:\.[0-9]{1,6})?|\.[0-9]{1,6})"
_CLAMP_HEAD: Final = re.compile(
    rf"clamp\([ ]?(?P<minimum>{_PLAIN_NUMBER})(?P<unit>{'|'.join(_ABSOLUTE_UNITS)})[ ]?,"
)
_BOX_EMS: Final = {unit: f for unit, f in {**_FONT_UNITS, **_ROOT_UNITS}.items() if unit != "rlh"}
Length = tuple[Fraction, str]


def _length(value: str) -> Length | str:
    """A number CSS accepts and its unit, exactly as the nearest double reads it (one too large
    for a double at the grid); otherwise ``"malformed"`` for a number CSS rejects, ``"function"``
    or ``"word"``."""
    match = _NUMBER.fullmatch(value)
    if match is None:
        return "function" if _function_name(value) is not None else "word"
    if _STRICT_NUMBER.fullmatch(match.group(1)) is None:
        return "malformed"
    number = float(match.group(1))
    if math.isinf(number):
        return Fraction(_GRID if number > 0 else -_GRID), match.group(2)
    return Fraction(number), match.group(2)


def _pixels(bound: float) -> Fraction:
    return settle(Fraction(min(max(bound, 0), _GRID)))


def font_size(value: str) -> FontSize | None:
    """What a ``font-size`` value sets; ``None`` where a browser ignores it. A unit relative to the
    font is read as the least it can be, a bare number or a math function as at most its pixels;
    one that reads the font or a percentage is evaluated against the parent's size (``sized``)."""
    if not value:
        return None
    if value in _KEYWORD_PX:
        return FontSize(px=Fraction(_KEYWORD_PX[value]))
    if value in ("revert", "revert-layer"):
        return REVERT_SIZE
    if value in _RESET_KEYWORDS:
        return KEEP_SIZE
    if value in ("smaller", "larger"):
        return FontSize(factor=SMALLER if value == "smaller" else 1 / SMALLER)
    length = _length(value)
    if length == "function":
        read = _math_read(value, length=True)
        if _font_relative(value) or read.opaque:
            return FontSize(relative=value)
        bound = read.value
        if bound is None or math.isnan(bound):
            return UNKNOWN_SIZE
        return FontSize(cap=_pixels(bound))
    if isinstance(length, str):
        return None
    size, unit = length
    if size < 0:
        return None
    if unit in _EXACT_UNITS:
        return FontSize(px=settle(size * _EXACT_UNITS[unit]))
    if unit == "":
        return FontSize(cap=settle(size))
    if unit == "%":
        return FontSize(factor=size / 100)
    if unit in _LINE_UNITS:
        return FontSize(relative=value)  # the line height is set freely: no bound
    if unit in _FONT_UNITS:
        return FontSize(factor=size * _FONT_UNITS[unit])
    if unit in _ROOT_UNITS:
        return FontSize(factor=size * _ROOT_UNITS[unit], root=True)
    return KEPT_SIZE if unit in _VIEWPORT_UNITS else None


def _shorthand_font_size(value: str) -> FontSize | None:
    """The size a ``font`` shorthand sets, the token before any ``/``."""
    if not value:
        return None
    if value in _RESET_KEYWORDS:
        return font_size(value)
    if value in _SYSTEM_FONTS:
        return UNKNOWN_SIZE
    for head in map(_before_slash, _tokens(value)):
        if _is_size(head) or _function_name(head) is not None:
            return font_size(head) or UNKNOWN_SIZE
    return None


# A font size: at most so many pixels where that is known, and what it has shrunk by since a
# size that is not known (``None`` where every size above is). A viewport or container size
# carries the shrink above it (never more than one); any other size that is not known restarts it.
Sized = tuple[Fraction | None, Fraction | None]
_ORDINARY: Final = Fraction(16)
MEDIUM: Final[Sized] = (_ORDINARY, None)


def sized(declared: FontSize | None, parent: Sized, root: Sized) -> Sized:
    """An element's font size from its parent's (or the root's)."""
    if declared is None or declared is KEEP_SIZE:
        return parent
    if declared.px is not None:
        return declared.px, None
    if declared.relative is not None:
        return _relative_size(declared.relative, parent, root)
    if declared.kept:
        return None, _carried(parent)
    pixels, shrunk = root if declared.root else parent
    if declared.cap is not None:
        return _lower(pixels, declared.cap), shrunk
    if declared.factor is None:
        return None, ONE
    return (
        None if pixels is None else settle(pixels * declared.factor),
        None if shrunk is None else settle(shrunk * declared.factor),
    )


def _carried(parent: Sized) -> Fraction:
    """What a size not known keeps of the shrink above it: the least of the parent's shrink and its
    known size against an ordinary one."""
    pixels, shrunk = parent
    kept = ONE if shrunk is None else min(shrunk, ONE)
    return kept if pixels is None else min(kept, pixels / _ORDINARY)


def _relative_size(value: str, parent: Sized, root: Sized) -> Sized:
    """A math font size that reads the font or a percentage, with the parent's size as its em
    and the root's as its root em; where one it reads is not known, it may be any size, so it is
    read as shrunk to nothing. So is one that reads a unit not resolved."""
    pixels, shrunk = parent
    em = None if pixels is None else float(pixels)
    read = _math_read(
        value,
        None if em is None else em / 100,
        em,
        None if root[0] is None else float(root[0]),
        resolved=True,
        length=True,
    )
    if read.opaque:
        return None, Fraction(0)
    result = read.value
    if result is None or math.isnan(result):
        return None, Fraction(0)
    if read.exact:
        return _pixels(result), None
    return _lower(pixels, _pixels(result)), shrunk


def too_small(size: Sized, scale: Fraction) -> bool:
    """Text below a point once every size and scale above it is multiplied in, scaled below
    half, or shrunk below a tenth of a size that is not known."""
    pixels, shrunk = size
    if scale < MIN_SCALE:
        return True
    if pixels is not None and pixels * scale <= TINY_PX:
        return True
    return shrunk is not None and shrunk * scale < _FLOOR


def _length_flag(
    value: str, ranges: tuple[tuple[Fraction, Fraction], ...], clear: frozenset[str]
) -> Flag | None:
    """``OFF`` for a keyword in ``clear`` or a length within the first range in pixels or the
    second in ems; ``ON`` for any other length or a value not evaluated. A reset keyword, a value
    a browser ignores, or a bare number (pixels only in quirks mode) never clears."""
    if not value:
        return None
    if value in clear:
        return Flag.OFF
    if value in _RESET_KEYWORDS:
        return Flag.INHERIT
    length = _length(value)
    if isinstance(length, str):
        return Flag.ON if length == "function" else Flag.INHERIT
    size, unit = length
    if unit in _QUIRKS:
        low, high = ranges[0]
        if not low <= size * _QUIRKS[unit] <= high:
            return Flag.ON
        return Flag.OFF if unit or size == 0 else Flag.INHERIT
    ems = _SPACING_EMS.get(unit)
    if ems is None:
        return Flag.OFF if size == 0 and unit in _KNOWN_UNITS else Flag.ON
    low, high = ranges[1]
    return Flag.OFF if low <= size * ems <= high else Flag.ON


_NORMAL: Final = frozenset({"normal", "initial"})
_NO_SPACING: Final[Length] = (Fraction(0), "px")


def _spacing_length(value: str) -> Length | None:
    """A ``letter-spacing`` or ``word-spacing`` in pixels or in ems (``normal`` as none), to
    judge again at each font size it applies to; ``None`` for anything else."""
    if value in _NORMAL:
        return _NO_SPACING
    length = _length(value)
    if isinstance(length, str):
        return None
    if length[0] == 0:
        return _NO_SPACING
    return length if length[1] in _QUIRKS or length[1] in _SPACING_EMS else None


def spacing_px(
    length: Length | None,
    pixels: Fraction | None,
    root: Fraction | None,
    inherited: Fraction | None,
) -> Fraction | None:
    """The spacing in pixels an element's text gets: a declared one at the element's font size,
    or the root's for a root unit (``None`` where that size is not known), else ``inherited``,
    the computed length."""
    if length is None:
        return inherited
    value, unit = length
    if unit in _QUIRKS:
        return value * _QUIRKS[unit]
    size = root if unit in _SPACING_ROOT else pixels
    return None if size is None else value * _SPACING_EMS[unit] * size


def spaced_apart(letters: Fraction | None, words: Fraction | None, pixels: Fraction | None) -> bool:
    """Whether letter or word spacing in pixels overlaps glyphs or scatters them at a font size of
    ``pixels``, by the range in ems a declaration in ems is judged by. A spacing not known may be
    any length, so it does, wherever the font size is known."""
    if pixels is None:
        return False
    for spacing, ranges in ((letters, _LETTER_SPACING), (words, _WORD_SPACING)):
        low, high = ranges[1]
        if spacing is None or not low * pixels <= spacing <= high * pixels:
            return True
    return False


def _leading(value: str) -> Flag | None:
    """``ON`` for a line height of half an em or less, or one not evaluated; a bare number is a
    multiple of the font size."""
    if not value:
        return None
    if value in _NORMAL:
        return Flag.OFF
    if value in _RESET_KEYWORDS:
        return Flag.INHERIT
    length = _length(value)
    if isinstance(length, str):
        return Flag.ON if length == "function" else Flag.INHERIT
    size, unit = length
    if size < 0:
        return Flag.INHERIT
    if unit in _EXACT_UNITS:
        return Flag.ON if size * _EXACT_UNITS[unit] <= _CLIPPING_PX else Flag.OFF
    factor = _LEADING_UNITS.get(unit)
    if factor is None:
        return Flag.ON
    return Flag.ON if size * factor <= _CLIPPING_EM else Flag.OFF


def _shorthand_leading(value: str) -> Flag | None:
    """A ``font`` shorthand may set a tight line height, after its size, but never clears one."""
    if not value or value in _RESET_KEYWORDS:
        return None
    head = _before_slash(value)
    rest = value[len(head) + 1 :].split()
    if head != value and rest and _leading(rest[0]) is Flag.ON:
        return Flag.ON
    return Flag.INHERIT


def _indent(value: str) -> Flag | None:
    """``ON`` for a ``text-indent`` that moves a line back, or one not evaluated; a value a
    browser ignores, or a bare number, never clears."""
    if not value:
        return None
    if value == "initial":
        return Flag.OFF
    if value in _RESET_KEYWORDS:
        return Flag.INHERIT
    flag = Flag.OFF
    for token in _tokens(value):
        if token in ("hanging", "each-line"):
            continue
        length = _length(token)
        if isinstance(length, str):
            if length != "malformed":
                return Flag.ON
            flag = Flag.INHERIT
        elif length[0] < 0 or length[1] not in _KNOWN_UNITS:
            return Flag.ON
        elif length[0] != 0 and length[1] == "":
            flag = Flag.INHERIT
    return flag


def _narrow_size(value: str) -> bool:
    """A box dimension of half an em or less, or one ``empty_size`` reads as none. A unit relative
    to the font counts as the least it can be of an em; ``lh`` as just over half an em, as a
    tighter line hides on its own; a viewport or container unit, or ``rlh``, which nothing here
    measures, as narrow. A percentage of a box that is not modelled is not."""
    if empty_size(value):
        return True
    length = _length(value)
    if isinstance(length, str):
        return False
    size, unit = length
    if unit in _QUIRKS:
        return size * _QUIRKS[unit] <= _CLIPPING_PX
    if unit == "%":
        return False
    if unit == "lh":
        return size * _FONT_UNITS[unit] < _CLIPPING_EM
    factor = _BOX_EMS.get(unit)
    return factor is None or size * factor <= _CLIPPING_EM


def _exact_scale(text: str) -> Fraction:
    """A scale ``_plain_scale`` admits, exactly."""
    length = _length(text)
    if isinstance(length, str):
        return MIN_SCALE
    value, unit = length
    return abs(value) / (100 if unit == "%" else 1)


def _own_zoom(name: str, value: str) -> Zoom:
    """What a ``transform``, ``scale`` or ``zoom`` declaration scales by, where it does not hide;
    ``none`` and the other keywords by one. Only ``zoom`` is credited with enlarging: the other
    two have no effect on an inline box, so they count for at most one."""
    if value == "inherit":
        return Zoom(inherits=frozenset({name}))
    factor = ONE
    if name == "transform" and not _transform_hides(value) and value not in _NO_EFFECT:
        for function, arguments in _calls(value):
            if function in ("scale", "scalex", "scaley"):
                axes = [_exact_scale(argument) for argument in arguments]
                factor *= min(axes) if function == "scale" else min(axes[0], ONE)
    elif name == "scale" and not _scale_hides(value) and value not in _NO_EFFECT:
        factor = min(_exact_scale(token) for token in value.split())
    elif name == "zoom" and _plain_scale(value):
        factor = _exact_scale(value)
    if name == "transform":
        return Zoom(transform=min(factor, ONE))
    return Zoom(scale=min(factor, ONE)) if name == "scale" else Zoom(zoom=factor)


_SIZE_KEYWORDS_BOX: Final = frozenset(
    {"auto", "none", "normal", "stretch", "fit-content", "min-content", "max-content"}
    | _RESET_KEYWORDS
)


_CALC_REMAINDER: Final = re.compile(r"calc\(100% - ([^()]+)\)")


def _room_for_text(value: str) -> bool:
    """``calc(100% - length)`` with a length of at most 100 px: the usual "a column minus its
    gutter", which leaves most of the box."""
    match = _CALC_REMAINDER.fullmatch(value)
    if match is None:
        return False
    length = _number(match.group(1))
    if length is None or not math.isfinite(length[0]):
        return False
    unit = length[1]
    scale = _ABSOLUTE_UNITS.get(unit, _EM_PX if unit in ("em", "rem") else None)
    return scale is not None and 0 <= length[0] * scale <= _NEAR_PX


def empty_size(value: str) -> bool:
    """Whether a box dimension is under one point or not understood (a function, garbage).

    Only a keyword, a positive relative length, or a positive absolute one over a point is not.
    """
    if not value or value in _SIZE_KEYWORDS_BOX or _room_for_text(value):
        return False
    number = _number(value)
    if number is None or not math.isfinite(number[0]) or number[0] <= 0:
        return True
    size, unit = number
    if unit in _ABSOLUTE_UNITS:
        return size * _ABSOLUTE_UNITS[unit] <= _TINY_PX
    return unit in ("em", "rem") and size * _EM_PX <= _TINY_PX


_NO_EFFECT: Final = frozenset({"none", *_RESET_KEYWORDS})
_CONTAIN_BENIGN: Final = frozenset({"none", "layout", "style", "inline-size", *_RESET_KEYWORDS})


def _is_mask(name: str) -> bool:
    name = name.removeprefix("-webkit-")
    return name == "mask" or name.startswith("mask-")


def _hides(name: str, value: str) -> bool:
    """Whether one declaration removes the element and everything below it.

    Offsets, ``clip``, ``clip-path``, ``mask``, ``contain``, ``transform`` and the like hide
    unless the value is on a short list of benign forms.
    """
    if value == _FAILED and name == "display":
        return True
    if name == "display":
        return value == "none"
    if name in ("opacity", "fill-opacity"):
        return _transparent(value)
    if name == "filter":
        effect = _filter_effect(value)
        return effect is None or not effect[0]
    if name == "backdrop-filter":
        return bool(value) and value not in _NO_EFFECT
    if name in ("mix-blend-mode", "background-blend-mode"):
        return bool(value) and any(p.strip() not in _BLEND_BENIGN for p in value.split(","))
    if name == "mso-hide":
        return bool(value) and value not in _NO_EFFECT
    if name in _OFFSET_PROPERTIES:
        return not _offsets_benign(name, value)
    if name == "clip":
        return bool(value) and value != "auto" and value not in _NO_EFFECT
    if name == "clip-path" or _is_mask(name):
        return bool(value) and value not in _NO_EFFECT
    if name == "content-visibility":
        return bool(value) and value not in ("visible", "auto", *_NO_EFFECT)
    if name == "contain":
        return any(word not in _CONTAIN_BENIGN for word in value.split())
    if name == "transform":
        return _transform_hides(value)
    if name == "scale":
        return _scale_hides(value)
    if name == "rotate":
        return _rotate_hides(value)
    if name == "zoom":
        return bool(value) and value not in ("normal", *_NO_EFFECT) and not _plain_scale(value)
    return False


_GRADIENT: Final = re.compile(r"(?:repeating-)?(?:linear|radial|conic)-gradient\(")
_NON_STOP: Final = re.compile(
    r"[+-]?[\d.]+[a-z%]*"
    r"|(?:to|circle|ellipse|at|closest|farthest|from|in|top|bottom|left|right|center)\b.*"
)


def _arguments(text: str, start: int) -> tuple[list[str], int]:
    """The comma-separated arguments of the call whose ``(`` ends before ``start``."""
    arguments: list[str] = []
    depth = 1
    begin = start
    for index in range(start, len(text)):
        char = text[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                arguments.append(text[begin:index])
                return arguments, index + 1
        elif char == "," and depth == 1:
            arguments.append(text[begin:index])
            begin = index + 1
    arguments.append(text[begin:])
    return arguments, len(text)


def compose(top: Translucent, bottom: Translucent) -> ColorValue:
    """A translucent colour over another, as one colour."""
    above, below = top[3] / 255, bottom[3] / 255
    alpha = above + below * (1 - above)
    if alpha <= 0:
        return "transparent"
    red, green, blue = (
        _half_up((t * above + b * below * (1 - above)) / alpha)
        for t, b in zip(top[:3], bottom[:3], strict=True)
    )
    return _with_alpha((red, green, blue), alpha)


def _backdrop_of(value: ColorValue) -> Backdrop:
    """A colour layer as a ``Backdrop``; an undeclared or transparent one shows what is behind."""
    if isinstance(value, Backdrop):
        return value
    if isinstance(value, frozenset):
        return Backdrop(opaque=value)
    if isinstance(value, tuple) and len(value) == 3:
        return Backdrop(opaque=frozenset({(value[0], value[1], value[2])}))
    if isinstance(value, tuple):
        return Backdrop(overlays=frozenset({(value[0], value[1], value[2], value[3])}))
    return Backdrop(clear=True)


def oversized(backdrop: Backdrop) -> bool:
    """Whether a backdrop holds more colours than L-46 allows."""
    return len(backdrop.opaque) + len(backdrop.overlays) > MAX_BACKDROP_COLOURS


def over(top: Backdrop, bottom: Backdrop) -> Backdrop | str:
    """``top`` painted over ``bottom``: the colours it leaves open take ``bottom``'s.

    ``UNKNOWN`` when an operand, the blends it takes or the result pass L-46; the blends are
    counted as they are made, so the work stays bounded.
    """
    if oversized(top) or oversized(bottom):
        return UNKNOWN
    opaque = set(top.opaque)
    overlays: set[Translucent] = set()
    clear = bottom.clear and top.clear
    work = 0
    for overlay in top.overlays:
        work += len(bottom.opaque) + len(bottom.overlays)
        if work > MAX_BACKDROP_COLOURS:
            return UNKNOWN
        opaque.update(blend(overlay, base) for base in bottom.opaque)
        if bottom.clear:
            overlays.add(overlay)
        for under in bottom.overlays:
            mixed = compose(overlay, under)
            if isinstance(mixed, tuple) and len(mixed) == 3:
                opaque.add((mixed[0], mixed[1], mixed[2]))
            elif isinstance(mixed, tuple):
                overlays.add((mixed[0], mixed[1], mixed[2], mixed[3]))
            else:
                clear = True
    if top.clear:
        opaque |= bottom.opaque
        overlays |= bottom.overlays
    result = Backdrop(frozenset(opaque), frozenset(overlays), clear)
    return UNKNOWN if oversized(result) else result


def _simplified(backdrop: Backdrop) -> ColorValue:
    """The shortest value for a ``Backdrop``."""
    if not backdrop.overlays and not backdrop.clear:
        if len(backdrop.opaque) <= 1:
            return next(iter(backdrop.opaque), None)
        return backdrop.opaque
    if not backdrop.opaque and not backdrop.clear and len(backdrop.overlays) == 1:
        return next(iter(backdrop.overlays))
    if not backdrop.opaque and not backdrop.overlays:
        return "transparent"
    return backdrop


def _gradient_backdrop(token: str) -> Backdrop | str:
    """What one gradient paints: its stops. A stop that is not understood makes it ``UNKNOWN``."""
    match = _GRADIENT.search(token)
    if match is None:
        return UNKNOWN
    arguments, _ = _arguments(token, match.end())
    opaque: set[Shade] = set()
    overlays: set[Translucent] = set()
    clear = False
    for argument in arguments:
        text = argument.strip()
        found = next((c for c in map(_color, _tokens(text)) if c is not None), None)
        if found is None:
            if not _NON_STOP.fullmatch(text):
                return UNKNOWN
        elif found == "transparent":
            clear = True
        elif isinstance(found, tuple) and len(found) == 3:
            opaque.add((found[0], found[1], found[2]))
        elif isinstance(found, tuple):
            overlays.add((found[0], found[1], found[2], found[3]))
        else:
            return UNKNOWN  # currentcolor
        if len(opaque) + len(overlays) > MAX_BACKDROP_COLOURS:
            return UNKNOWN
    if not (opaque or overlays or clear):
        return UNKNOWN
    return Backdrop(frozenset(opaque), frozenset(overlays), clear)


def _image_layers(value: str) -> list[Backdrop | None] | str:
    """The images of a ``background`` or ``background-image``, bottom layer first: a gradient's
    ``Backdrop``, or ``None`` for a ``url()`` (never fetched). ``UNKNOWN`` if one is not read."""
    layers: list[Backdrop | None] = []
    for layer in reversed(_tokens(value, ",")):
        for token in _tokens(layer, " /"):
            name = _function_name(token)
            if name == "url":
                layers.append(None)
            elif name is not None and _GRADIENT_NAME.fullmatch(name):
                found = _gradient_backdrop(token)
                if isinstance(found, str):
                    return found
                layers.append(found)
    return layers


def _background(name: str, value: str) -> tuple[ColorValue, list[Backdrop | None] | str]:
    """Return (the colour layer, the image layers above it).

    The colour layer is the declared (fallback) colour, ``"transparent"`` when a shorthand sets
    none; ``background-image`` has none.
    """
    images = [] if value == _FAILED else _image_layers(value)
    if name == "background-image":
        color: ColorValue = UNKNOWN if value == _FAILED or not _images_known(value) else None
        return color, images
    if name == "background":
        if value == "inherit":
            return INHERITED, images
        return first_color(value) or "transparent", images
    return _declared_backdrop(value), []


def _flatten(color: ColorValue, images: list[Backdrop | None] | str) -> ColorValue:
    """The backdrop a colour layer and the images above it together paint.

    A ``url()`` is never fetched: it paints nothing, white, or what is under it, so it adds
    white to the colours below it. Only a declared opaque colour directly under it is what
    shows, and a colour under a gradient still counts (the c8a05be fallback rule). Nothing
    below it at all leaves white alone.
    """
    if color == UNKNOWN or images == UNKNOWN:
        return UNKNOWN
    if color == INHERITED:
        return UNKNOWN if images else INHERITED  # an image over it is not the parent's layer
    if isinstance(color, str) and color != "transparent":
        return color  # currentcolor
    if isinstance(images, str) or not images:
        return color
    bottom = _backdrop_of(color)
    painted = bottom
    colour_only = True  # nothing but url() images above the declared colour so far
    for layer in images:
        if layer is not None:
            stacked = over(layer, painted)
            if isinstance(stacked, str):
                return stacked
            painted = stacked
            colour_only = False
        elif not painted.opaque and not painted.overlays:
            painted = Backdrop(opaque=frozenset({WHITE}))
            colour_only = False
        elif not (colour_only and bottom.opaque and not bottom.overlays and not bottom.clear):
            painted = Backdrop(painted.opaque | {WHITE}, painted.overlays, painted.clear)
            colour_only = False
    total = Backdrop(
        painted.opaque | bottom.opaque, painted.overlays | bottom.overlays, painted.clear
    )
    return UNKNOWN if oversized(total) else _simplified(total)


def _props(declarations: Declarations) -> Props:
    tiny: Flag | None = None
    invisible: Flag | None = None
    color: ColorValue = None
    fill: ColorValue = None
    text_fill: ColorValue = None
    dark = scheme_set = scheme_light = only_dark = reset = layer_named = images_named = False
    keeps_light = False
    size: FontSize | None = None
    leading = letters = words = indent = None
    letter_length: Length | None = None
    word_length: Length | None = None
    layer: ColorValue = None
    images: list[Backdrop | None] | str = []
    clip_text = image = False
    for name, value, _ in declarations:
        if name == "visibility" and value:
            invisible = override(invisible, _visibility(value))
        elif name in ("font-size", "font"):
            shorthand = name == "font"
            tiny = override(tiny, _shorthand_size(value) if shorthand else _font_size(value))
            sets = _shorthand_font_size(value) if shorthand else font_size(value)
            size = size if sets is None else sets
            if shorthand:
                leading = override(leading, _shorthand_leading(value))
        elif name == "line-height":
            leading = override(leading, _leading(value))
        elif name == "letter-spacing":
            letters = override(letters, _length_flag(value, _LETTER_SPACING, _NORMAL))
            letter_length = _spacing_length(value) or letter_length
        elif name == "word-spacing":
            words = override(words, _length_flag(value, _WORD_SPACING, _NORMAL))
            word_length = _spacing_length(value) or word_length
        elif name == "text-indent":
            indent = override(indent, _indent(value))
        elif name == "color":
            declared = _declared_text(value, initial=CANVAS_TEXT, current=INHERITED)
            color = color if declared is None else declared
        elif name in ("background", "background-color", "background-image"):
            found, found_images = _background(name, value)
            named = _names_system_color(value)
            if name == "background":
                layer, images = found, found_images
                layer_named = images_named = named
            elif name == "background-color":
                layer = found or layer
                layer_named = named if found else layer_named
            else:
                layer, images = found or layer, found_images
                layer_named = named if found else layer_named
                images_named = named
            image = image or bool(found_images)
        elif name == "fill":
            declared = _declared_text(value, initial=_BLACK_TEXT, current=CURRENT)
            fill = fill if declared is None else declared
        elif name == _ALL_FILL:
            declared = _declared_text(value, initial=FILL_INITIAL, current=CURRENT)
            fill = fill if declared is None else declared
        elif name == "-webkit-text-fill-color":
            declared = _declared_text(value, initial=CURRENT, current=CURRENT)
            text_fill = text_fill if declared is None else declared
        elif name == "color-scheme":
            if value:
                scheme_set = True
                dark = dark or admits_dark(value)
                only_dark = only_dark or admits_only_dark(value)
                reset = reset or value == "normal" or value in _SCHEME_RESETS
                scheme_light = scheme_light or not admits_only_dark(value)
                keeps_light = keeps_light or not selects_dark(value)
        elif name in ("background-clip", "-webkit-background-clip") and (
            value == _FAILED or "text" in value.split()
        ):
            clip_text = True  # the text is painted with the background
    background = UNKNOWN if clip_text else _flatten(layer, images)
    scheme_bg = (layer_named or images_named) and background is not None
    solid = isinstance(layer, frozenset) or (isinstance(layer, tuple) and len(layer) == 3)
    bare_image = isinstance(images, list) and None in images and not solid
    return Props(
        tiny,
        invisible,
        color,
        background,
        image,
        fill,
        text_fill,
        dark,
        scheme_bg,
        bare_image,
        scheme_set,
        scheme_light,
        only_dark,
        reset,
        keeps_light,
        size,
        leading,
        letters,
        words,
        indent,
        letter_length,
        word_length,
    )


# --- variables ---------------------------------------------------------------------------------

_VARIABLE_PROPERTIES: Final = frozenset(
    {
        "display",
        "visibility",
        "opacity",
        "mso-hide",
        "clip-path",
        "font-size",
        "font",
        "clip",
        "content-visibility",
        "contain",
        "transform",
        "scale",
        "rotate",
        "zoom",
        "color",
        "background",
        "background-color",
        "background-image",
        "background-clip",
        "-webkit-background-clip",
        "-webkit-text-fill-color",
        "fill",
        "fill-opacity",
        "filter",
        "backdrop-filter",
        "mix-blend-mode",
        "background-blend-mode",
        "overflow",
        "overflow-x",
        "overflow-y",
        "line-height",
        "letter-spacing",
        "word-spacing",
        *_OFFSET_PROPERTIES,
        *_SIZE_PROPERTIES,
    }
)
# A value no property can read as visible: functions it does not implement fail closed.
_FAILED: Final = "fail-closed()"


class _Budget:
    """What one part may still spend on var(): characters scanned (L-35) and custom properties
    tracked (L-36). Past either, no var() resolves."""

    __slots__ = ("customs", "exhausted", "left")

    def __init__(self, left: int, customs: int) -> None:
        self.left = left
        self.customs = customs
        self.exhausted = customs < 0

    def spend(self, characters: int) -> bool:
        self.left -= characters
        return self.left >= 0

    def track(self, customs: int) -> None:
        self.customs -= customs
        if self.customs < 0:
            self.exhausted = True


@dataclass(slots=True, eq=False)
class Scope:
    """The custom properties in effect at one element: its own and its ancestors' (the nearest
    wins), from inline styles only.

    A scope links to its parent instead of copying it. ``blocked`` names are declared in a style
    sheet (any rule, at-rule or ``@property``), where the matcher does not say which element they
    reach, so they never resolve; ``ALL_NAMES`` blocks every name.
    """

    own: Mapping[str, str]
    parent: Scope | None
    blocked: frozenset[str]
    budget: _Budget

    @classmethod
    def root(cls, blocked: frozenset[str] = frozenset()) -> Scope:
        """The scope above every element."""
        return cls({}, None, blocked, _Budget(MAX_VAR_SCAN_CHARS, MAX_VAR_CUSTOM_PROPERTIES))

    def child(self, own: Mapping[str, str]) -> Scope:
        """The scope of an element that declares ``own``; its parent's when it declares none."""
        if not own:
            return self
        self.budget.track(len(own))
        return Scope(own, self, self.blocked, self.budget)

    def get(self, name: str) -> str | None:
        """The nearest declaration of a custom property, or ``None``."""
        scope: Scope | None = self
        while scope is not None:
            if name in scope.own:
                return scope.own[name]
            scope = scope.parent
        return None


# Blocks every name: a custom property was written with an escape, which can spell any name.
ALL_NAMES: Final = "\x00*"
# Blocks a var() inside a math function: a control that the cleaner or the parser turned into a
# space may sit in the value it would substitute.
MATH_VARS: Final = "\x00m"


# A CSS identifier holds letters, digits, ``_``, ``-`` and every character from U+0080 up.
_IDENT: Final = "[A-Za-z0-9_\\-\u0080-\U0010ffff]*+"
_CUSTOM_IDENT: Final = re.compile("--" + _IDENT)
_VAR_NAME: Final = re.compile(r"var\(\s*+([^\s,)]*+)", re.IGNORECASE)
_PLAIN_NAME: Final = re.compile(r"--[A-Za-z0-9_-]++")
_NON_ASCII_DASH: Final = re.compile("-[\u0080-\U0010ffff]|[\u0080-\U0010ffff]-")


def _dash_like(char: str) -> bool:
    """A hyphen or minus other than the ASCII one (U+FF0D, U+2010 to U+2015, U+2212...)."""
    return unicodedata.category(char) == "Pd" or char == "\u2212"


def custom_name_sets(
    sheets: Iterable[str], inline: Iterable[str]
) -> tuple[frozenset[str], frozenset[str]]:
    """The custom property names that a var() must not resolve, from the raw text: (those a style
    sheet mentions, those a style sheet or a style attribute mentions).

    A name counts when its identifier appears anywhere (after NUL becomes U+FFFD, as in CSS), a
    ``var()`` call's own name excepted; nothing else is tokenized, so nothing is out-parsed (a
    brace in a string, a comment, a nested rule). A backslash, a NUL or a non-ASCII character right
    after ``--`` anywhere, a ``var()`` name that is not plain ASCII, or any ``@property`` blocks
    every name (``ALL_NAMES``): it may spell any of them.
    """
    sheet_raw, inline_raw = "\n".join(sheets), "\n".join(inline)
    raw = sheet_raw + "\n" + inline_raw
    sheet_text, inline_text = preprocess(sheet_raw), preprocess(inline_raw)
    everything = "\\" in raw or "\x00" in raw or "@property" in raw.lower()
    text = sheet_text + inline_text
    everything = everything or _NON_ASCII_DASH.search(text) is not None
    everything = everything or any(_dash_like(char) for char in text if char > "\x7f")
    for text in (sheet_text, inline_text):
        names = _VAR_NAME.findall(text)
        everything = everything or any(not _PLAIN_NAME.fullmatch(name) for name in names)
    in_sheets = set(_CUSTOM_IDENT.findall(_VAR_NAME.sub("var(", sheet_text)))
    anywhere = in_sheets | set(_CUSTOM_IDENT.findall(_VAR_NAME.sub("var(", inline_text)))
    if everything:
        in_sheets.add(ALL_NAMES)
        anywhere.add(ALL_NAMES)
    return frozenset(in_sheets), frozenset(anywhere)


# The value of a custom property whose name was written with an escape: it is never resolved.
_ESCAPED_NAME: Final = "\x00"


def _var_at(value: str, start: int) -> int:
    """The index of the next ``var(`` that is a call and not the end of a longer name, or -1."""
    while (found := value.find("var(", start)) >= 0:
        if found == 0 or not (value[found - 1].isalnum() or value[found - 1] in "-_"):
            return found
        start = found + 4
    return -1


def _expand(value: str, scope: Scope) -> tuple[str | None, bool]:
    """``value`` with every ``var()`` replaced by the property's value in ``scope`` or else its
    fallback. ``None`` when one cannot be: the name is blocked, written with an escape or a
    space, or holds a CSS-wide keyword; the value or fallback is long or reads var() or env()
    itself (no chains); there is no fallback; or the part has scanned too much.

    The flag refuses a value that resolved although a var() inside a math function reads an
    unreadable value, or may. Failing it instead would not do: a later declaration can replace a
    failed value (``background-color`` over a ``background``), and the image it painted be lost
    with it."""
    if scope.budget.exhausted or "env(" in value or not scope.budget.spend(len(value)):
        return None, False
    reach = _math_reach(value)
    refused = MATH_VARS in scope.blocked and any("var(" in value[begin:end] for begin, end in reach)
    pieces: list[str] = []
    position = 0
    size = 0  # characters of the result so far, counted so that L-34 stops before the join
    while (found := _var_at(value, position)) >= 0:
        pieces.append(value[position:found])
        size += found - position
        arguments, position = _arguments(value, found + 4)
        name = arguments[0].strip()
        if not _PLAIN_NAME.fullmatch(name):
            return None, False  # an escape, a space or a character outside ASCII may spell any name
        declared = scope.get(name)
        if name in scope.blocked or ALL_NAMES in scope.blocked or declared == _ESCAPED_NAME:
            return None, False
        if declared is not None and declared.endswith(_UNREADABLE_MARK):
            refused = refused or _within(reach, found)
            declared = declared.removesuffix(_UNREADABLE_MARK)
        if declared is None:
            declared = ",".join(arguments[1:]).strip() if len(arguments) > 1 else None
        elif declared.strip() in _RESET_KEYWORDS:
            return None, False
        if declared is None:
            return None, False
        size += len(declared)
        if size > MAX_VAR_VALUE_CHARS or "var(" in declared or "env(" in declared:
            return None, False
        pieces.append(declared)
    if size + len(value) - position > MAX_VAR_VALUE_CHARS:
        return None, False
    pieces.append(value[position:])
    return "".join(pieces), refused


def custom_properties(declarations: Declarations) -> tuple[dict[str, str], dict[str, str]]:
    """The custom properties a list declares, the last of each: (normal, ``!important``)."""
    declared = [d for d in declarations if d[0].startswith("--")]
    return (
        {name: value for name, value, important in declared if not important},
        {name: value for name, value, important in declared if important},
    )


def _uses_variable(name: str, value: str) -> bool:
    return (name in _VARIABLE_PROPERTIES or _is_mask(name)) and ("var(" in value or "env(" in value)


def _close_variables(declarations: Declarations, scope: Scope | None) -> tuple[Declarations, bool]:
    """Resolve ``var()`` in a hiding property from the custom properties in ``scope`` and their
    fallbacks; a value that cannot be resolved fails closed. Without a ``scope`` nothing resolves.
    The flag: ``_expand`` refused one of them.
    """
    closed: Declarations = []
    refused = False
    for name, value, important in declarations:
        if _uses_variable(name, value):
            resolved, refusal = (None, False) if scope is None else _expand(value, scope)
            refused = refused or refusal
            if resolved is not None and resolved.strip() in _RESET_KEYWORDS:
                resolved = None  # a keyword that came out of a fallback is not a CSS-wide keyword
            closed.append((name, _FAILED if resolved is None else resolved, important))
        else:
            closed.append((name, value, important))
    return closed, refused


_ALIASES: Final = {
    **dict.fromkeys(
        ("-webkit-transform", "-moz-transform", "-ms-transform", "-o-transform"), "transform"
    ),
    "-webkit-clip-path": "clip-path",
    "-webkit-filter": "filter",
    "-webkit-backdrop-filter": "backdrop-filter",
    **dict.fromkeys(("-moz-opacity", "-khtml-opacity"), "opacity"),
}


# What ``all`` resets that the reader models. The rest it resets either hides by OR (display,
# opacity, offsets...), where a keyword is never a hiding value, or only widens the colour scheme.
_ALL_LONGHANDS: Final = (
    "visibility",
    "font-size",
    "line-height",
    "letter-spacing",
    "word-spacing",
    "text-indent",
    "color",
    "background",
    "-webkit-text-fill-color",
)
# ``all: inherit`` also applies the parent's own value of these again, which compounds.
_ALL_COMPOUNDING: Final = ("opacity", "filter", "transform", "scale", "zoom")
# ``all`` on the SVG ``fill``: a name no style sheet can spell (NUL is replaced while reading), as
# the initial fill is black in SVG and means nothing in HTML.
_ALL_FILL: Final = "\x00all-fill"


def _expand_all(declarations: Declarations) -> Declarations:
    """``all`` as the longhands it sets, in its place so that what follows it still wins. A value
    that is not a CSS-wide keyword is read as ``revert-layer``, which no property clears a state
    with and which is ``UNKNOWN`` as a colour."""
    expanded: Declarations = []
    for name, value, important in declarations:
        if name == "all":
            word = value if value in _RESET_KEYWORDS else "revert-layer"
            expanded.extend((longhand, word, important) for longhand in _ALL_LONGHANDS)
            expanded.append((_ALL_FILL, word, important))
            if word == "inherit":
                expanded.extend((name, word, important) for name in _ALL_COMPOUNDING)
        else:
            expanded.append((name, value, important))
    return expanded


def evaluate(declarations: Declarations, scope: Scope | None = None) -> Style:
    """Reduce declarations to a ``Style``; later declarations of a property win per importance.

    A vendor-prefixed spelling listed in ``_ALIASES`` is read as the standard property. A
    ``var()`` in a hiding property is resolved from ``scope`` (see ``_close_variables``); ``all``
    is read as the properties it resets (``_expand_all``).
    """
    declarations, refused = _close_variables(
        _expand_all([(_ALIASES.get(name, name), value, imp) for name, value, imp in declarations]),
        scope,
    )
    direct = clipped = empty = narrow = False
    fade = NO_FADE
    zoom = NO_ZOOM
    for name, value, _ in declarations:
        if name in ("opacity", "filter", "fill-opacity") and value:
            fade = fade.merge(_own_fade(name, value))
        elif name in ("transform", "scale", "zoom") and value:
            zoom = zoom.merge(_own_zoom(name, value))
        if _hides(name, value):
            direct = True
        elif name in ("overflow", "overflow-x", "overflow-y"):
            clipped = (
                clipped or value == _FAILED or any(word not in _UNCLIPPED for word in value.split())
            )
        elif name in _SIZE_PROPERTIES:
            empty = empty or empty_size(value)
            narrow = narrow or _narrow_size(value)
    return Style(
        direct,
        clipped,
        empty,
        _props([d for d in declarations if not d[2]]),
        _props([d for d in declarations if d[2]]),
        fade,
        narrow,
        zoom,
        refused,
    )


# --- stylesheets -----------------------------------------------------------------------------


_SPECIFICITY: Final = {"t": 1, "c": 10, "r": 10, "tc": 11, "i": 100, "ti": 101}  # by selector kind
_ROOT: Final = ":root"
_COLOR_SCHEME: Final = re.compile(r"(?<![\w-])color-scheme\s*:([^;{}]*)")
_Key = tuple[str, str]
# Per selector, the last effect on each inherited property and level: (rule position, value).
_Entries = dict[tuple[bool, str], tuple[int, Props]]
_Segment = tuple[Style, _Entries] | int


def _single_properties(props: Props) -> list[tuple[str, Props]]:
    """One ``Props`` per declared property, so each can carry the position of its last rule."""
    singles: list[tuple[str, Props]] = []
    if props.tiny is not None or props.size is not None:
        singles.append(("tiny", Props(tiny=props.tiny, size=props.size)))
    if props.leading is not None:
        singles.append(("leading", Props(leading=props.leading)))
    if props.letters is not None:
        singles.append(("letters", Props(letters=props.letters, letter_length=props.letter_length)))
    if props.words is not None:
        singles.append(("words", Props(words=props.words, word_length=props.word_length)))
    if props.indent is not None:
        singles.append(("indent", Props(indent=props.indent)))
    if props.invisible is not None:
        singles.append(("invisible", Props(invisible=props.invisible)))
    if props.color is not None:
        singles.append(("color", Props(color=props.color)))
    if props.background is not None:
        singles.append(
            (
                "background",
                Props(
                    background=props.background,
                    scheme_bg=props.scheme_bg,
                    bare_image=props.bare_image,
                ),
            )
        )
    if props.image:
        singles.append(("image", Props(image=True)))
    if props.fill is not None:
        singles.append(("fill", Props(fill=props.fill)))
    if props.text_fill is not None:
        singles.append(("text_fill", Props(text_fill=props.text_fill)))
    if props.scheme_set:
        singles.append(
            (
                "scheme",
                Props(
                    dark=props.dark,
                    scheme_set=True,
                    scheme_light=props.scheme_light,
                    dark_only=props.dark_only,
                    scheme_reset=props.scheme_reset,
                    keeps_light=props.keeps_light,
                ),
            )
        )
    return singles


def _merged(own: _Entries, later: _Entries, shift: int) -> _Entries:
    """``own`` with the entries of ``later`` applied over it, their positions moved by ``shift``."""
    merged = dict(own)
    for slot, (position, props) in later.items():
        previous = merged.get(slot)
        merged[slot] = (position + shift, props if previous is None else previous[1].merge(props))
    return merged


def _rule_parts(style: Style, position: int) -> tuple[Style, _Entries]:
    """What one rule says of a selector: its flags, and its last effect on each inherited property
    and level. Built once for every selector of a list, never changed in place."""
    flags = Style(
        style.direct,
        style.clipped,
        style.empty,
        fade=style.fade,
        narrow=style.narrow,
        zoom=style.zoom,
    )
    slots: _Entries = {}
    for important, props in ((False, style.normal), (True, style.important)):
        for name, single in _single_properties(props):
            slots[(important, name)] = (position, single)
    return flags, slots


class Sheet:
    """Top-level rules whose selector is exactly ``tag``, ``.class``, ``#id``, ``tag.class``,
    ``tag#id`` or ``:root``; every other selector is ignored, never reduced to a part of itself.
    A ``color-scheme`` in a rule not modelled may apply anywhere: ``admits_dark`` when it admits
    dark, ``dark_only`` when it admits no light, ``scheme`` for any.

    Matching rules are applied in cascade order: specificity, then position in the sheets (all
    ``<style>`` elements in document order), never the order of the ``class`` attribute.

    A ``views`` sheet is another reading of the same rules: the top-level ones, and the rules of
    the ``@media`` blocks for that reading (``dark``: ``(prefers-color-scheme: dark)``; ``light``:
    ``light``), replayed in source order. A block that adds one size condition is in every reading
    of its scheme in which that size holds: one reading per class of viewport, split at the
    breakpoints of the scheme's conditions (``_cells``). The sheet itself never holds a block's
    rules. What may apply in either scheme, but is not read, hides what its selector matches in
    ``dark``, where no later rule undoes it.

    A reading holds no rule. For a selector that some block names, this sheet keeps the top-level
    rules on it merged once between the block rules (``_segments``), and a reading folds in those
    block rules that apply to it when the selector is first looked up; every other selector it
    reads from this sheet (``_base``), which it shares.
    """

    def __init__(self, scope: Scope | None = None) -> None:
        self._flags: dict[_Key, Style] = {}
        self._entries: dict[_Key, _Entries] = {}
        self._log: list[tuple[tuple[_Key, ...], Style, int, tuple[str, ...] | None]] = []
        self._conditions: dict[str, set[str]] = {}  # per scheme, the size conditions in blocks
        self._views: dict[str, Sheet] | None = None
        # per selector that a block names, in source order: the top-level rules on it between two
        # block rules merged, or the index in ``_log`` of a block rule
        self._segments: dict[_Key, list[_Segment]] = {}
        self._expired: Callable[[], bool] | None = None
        self._work = 0
        self._base: Sheet | None = None  # a reading: the sheet it shares
        self._reading: tuple[str, frozenset[str]] = ("", frozenset())  # its scheme and sizes
        self._resolved: dict[_Key, tuple[Style, _Entries] | None] = {}
        # A var() in a rule never reads a custom property: it takes its fallback, or hides.
        self.scope = Scope.root() if scope is None else scope
        self.count = 0  # rules seen: the position of the next one
        # Selectors with a refused rule, kept apart: a rule that says nothing else is not added.
        self.refused: set[_Key] = set()
        self.admits_dark = False  # a rule this sheet does not model may admit dark anywhere
        self.dark_only = False  # ... admit no light
        self.scheme = False  # ... or declare any colour scheme

    @property
    def views(self) -> dict[str, Sheet]:
        """The readings, built from the rules logged so far."""
        return self.build_views()

    def build_views(self, expired: Callable[[], bool] | None = None) -> dict[str, Sheet]:
        """``views``, asking the L-13 deadline ``expired`` while they are built (``Expired``)."""
        if self._views is None:
            self._expired = expired
            self._views = self._build_views(expired)
        return self._views

    def _tick(self) -> None:
        """One unit of work towards the next look at the deadline."""
        self._work += 1
        if self._expired is not None and self._work >= CHECK_INTERVAL:
            self._work = 0
            if self._expired():
                raise Expired

    def _build_views(self, expired: Callable[[], bool] | None) -> dict[str, Sheet]:
        schemes: dict[str, set[str]] = {}
        touched: set[_Key] = set()
        work = 0
        for keys, _, _, scope in self._log:
            work += 1
            for name in scope or ():
                scheme, plus, condition = name.partition(_SIZED)
                found = schemes.setdefault(scheme, set())
                if plus:
                    found.add(condition)
                touched.update(keys)
        self._segments = {}
        running: dict[_Key, tuple[Style, _Entries]] = {}
        for index, (keys, style, position, scope) in enumerate(self._log):
            work += len(keys)
            if expired is not None and work >= CHECK_INTERVAL:
                work = 0
                if expired():
                    raise Expired
            parts = _rule_parts(style, position) if scope is None and touched else None
            for key in keys:
                if key not in touched:
                    continue
                segments = self._segments.setdefault(key, [])
                if parts is None:
                    if key in running:
                        segments.append(running.pop(key))
                    segments.append(index)
                else:
                    known = running.get(key)
                    running[key] = (
                        parts
                        if known is None
                        else (known[0].merge(parts[0]), _merged(known[1], parts[1], 0))
                    )
        for key, merged in running.items():
            self._segments[key].append(merged)
        views: dict[str, Sheet] = {}
        for scheme, conditions in schemes.items():
            for holding in _cells(conditions):
                if expired is not None and expired():
                    raise Expired
                view = Sheet(self.scope)
                view._base, view._reading = self, (scheme, holding)
                view.admits_dark, view.dark_only = self.admits_dark, self.dark_only
                view.scheme = self.scheme
                label = f"{scheme}{_SIZED}{'&'.join(sorted(holding))}" if holding else scheme
                views[label] = view
        return views

    def _lookup(self, key: _Key) -> tuple[Style, _Entries] | None:
        """What the rules on ``key`` say in this sheet or reading."""
        base = self._base
        if base is None:
            return (self._flags[key], self._entries[key]) if key in self._flags else None
        segments = base._segments.get(key)
        if segments is None:
            return base._lookup(key)
        if key not in self._resolved:
            scheme, holding = self._reading
            flags: Style | None = None
            entries: _Entries | None = None
            for segment in segments:
                base._tick()
                if isinstance(segment, int):
                    _, style, position, scope = base._log[segment]
                    if not any(_applies(name, scheme, holding) for name in scope or ()):
                        continue
                    segment = _rule_parts(style, position)
                flags = segment[0] if flags is None else flags.merge(segment[0])
                entries = segment[1] if entries is None else _merged(entries, segment[1], 0)
            if len(self._resolved) >= MAX_RESOLVED_SELECTORS:
                self._resolved.clear()
            self._resolved[key] = None if flags is None or entries is None else (flags, entries)
        return self._resolved[key]

    def may_add_condition(self, scheme: str, condition: str) -> bool:
        """Whether a block for ``condition`` is within L-92 conditions of ``scheme``."""
        known = self._conditions.get(scheme, ())
        return condition in known or len(known) < MAX_SIZED_CONDITIONS

    def admit(self, dark: bool, dark_only: bool, scheme: bool) -> None:
        """Note a ``color-scheme`` that a rule not modelled may apply anywhere, in every reading."""
        self._views = None
        self.admits_dark = self.admits_dark or dark
        self.dark_only = self.dark_only or dark_only
        self.scheme = self.scheme or scheme

    def add(self, key: _Key, style: Style, position: int) -> None:
        self.add_all((key,), style, position)

    def add_all(
        self,
        keys: Iterable[_Key],
        style: Style,
        position: int,
        only: Iterable[str] | None = None,
    ) -> None:
        """One rule for every key of its selector list, in this sheet and every reading, or only
        in the readings ``only`` names (a scheme, or a scheme and a size condition). What the
        rule says is built once and shared by all its keys (never changed in place), so a long
        list costs a few bytes a key."""
        keys = tuple(keys)
        scope = None if only is None else tuple(only)
        self._log.append((keys, style, position, scope))
        self._views = None
        if scope is None:
            self._add_all(keys, style, position)
            return
        for name in scope:
            scheme, plus, condition = name.partition(_SIZED)
            if plus:
                self._conditions.setdefault(scheme, set()).add(condition)

    def _add_all(self, keys: Iterable[_Key], style: Style, position: int) -> None:
        flags, slots = _rule_parts(style, position)
        for key in keys:
            known = self._flags.get(key)
            self._flags[key] = flags if known is None else known.merge(flags)
            entries = self._entries.get(key)
            self._entries[key] = slots if entries is None else _merged(entries, slots, 0)

    def update(self, other: Sheet) -> None:
        """Append the rules of a later ``<style>`` element."""
        self._append(other, self.count)
        for keys, style, position, scope in other._log:
            self._log.append((keys, style, position + self.count, scope))
        for scheme, conditions in other._conditions.items():
            self._conditions.setdefault(scheme, set()).update(conditions)
        self.count += other.count
        self.refused |= other.refused
        self._views = None
        self.admit(other.admits_dark, other.dark_only, other.scheme)

    def _append(self, other: Sheet, shift: int) -> None:
        for key, flags in other._flags.items():
            self._flags[key] = self._flags.get(key, Style()).merge(flags)
        for key, entries in other._entries.items():
            self._entries[key] = _merged(self._entries.get(key, {}), entries, shift)

    @staticmethod
    def _keys(tag: str, classes: list[str], ident: str | None) -> list[_Key]:
        keys = [("t", tag)]
        if tag == "html":
            keys.append(("r", _ROOT))
        keys += [("c", c) for c in classes]
        keys += [("tc", f"{tag}.{c}") for c in classes]
        if ident:
            keys += [("i", ident), ("ti", f"{tag}#{ident}")]
        return list(dict.fromkeys(keys))

    def style_for(self, tag: str, classes: list[str], ident: str | None) -> Style:
        """Merge the matching rules; classes and ids are lower-case, as the sheet is."""
        flags = Style()
        applicable: list[tuple[int, int, bool, Props]] = []
        for key in self._keys(tag, classes, ident):
            found = self._lookup(key)
            if found is not None:
                flags = flags.merge(found[0])
                for (important, _), (position, props) in found[1].items():
                    applicable.append((_SPECIFICITY[key[0]], position, important, props))
        applicable.sort(key=lambda entry: entry[:2])
        normal = important_props = Props()
        for _, _, important, props in applicable:
            if important:
                important_props = important_props.merge(props)
            else:
                normal = normal.merge(props)
        rules = self._base or self
        refused = any(key in rules.refused for key in self._keys(tag, classes, ident))
        return replace(flags, normal=normal, important=important_props, refused=refused)


def _media_grammar(prefix: str, blank: str) -> re.Pattern[str]:
    """A condition for a colour scheme in ASCII: the feature alone, or with one size feature in
    either order (``and`` only). It is matched against text whose ASCII blanks are single spaces
    and whose letters are lower-case (``_ascii_blanks``). Groups: scheme, then scheme and size,
    then size and scheme."""
    scheme = rf"\({blank}prefers-color-scheme{blank}:{blank}(dark|light){blank}\)"
    size = (
        rf"\({blank}((?:min|max)-(?:width|height)){blank}:{blank}"
        rf"((?:[0-9]+(?:\.[0-9]+)?(?:px|pt))|0){blank}\)"
    )
    join = " and "
    return re.compile(rf"{prefix}(?:{scheme}|{scheme}{join}{size}|{size}{join}{scheme})", re.ASCII)


_MEDIA_SCHEME: Final = _media_grammar(r"@media(?: (?:only )?(?:screen|all) and | ?)", " ?")
_SCHEME_FEATURE: Final = "prefers-color-scheme"
_MARK: Final = chr(0xFFFD)  # a replacement character: not a form that is read
_DARK: Final = "dark"
_LIGHT: Final = "light"
_SIZED: Final = "+"  # joins a scheme and a size condition in the name of a rule's readings
_UNTRUSTED: Final = "untrusted"


_SIZE_CONDITION: Final = re.compile(
    r"\((min|max)-(width|height): (\d+(?:\.\d+)?)(px|pt)?\)", re.ASCII
)
_SIZE_UNITS: Final = {"": Fraction(1), "px": Fraction(1), "pt": Fraction(4, 3)}


def _bound(condition: str) -> tuple[str, bool, Fraction]:
    """The axis (``width`` or ``height``), whether a ``min`` (else a ``max``), and the size in
    pixels of a canonical size condition."""
    found = _SIZE_CONDITION.fullmatch(condition)
    if found is None:
        raise ValueError(condition)
    kind, axis, number, unit = found.groups()
    return axis, kind == "min", Fraction(number) * _SIZE_UNITS[unit or ""]


def _classes(breakpoints: set[Fraction]) -> list[Fraction]:
    """One size from each class of an axis that the breakpoints tell apart: each breakpoint, and
    what lies between them and beyond (above zero)."""
    points = sorted(breakpoints)
    if not points:
        return [Fraction(0)]
    found = [points[0] / 2] if points[0] > 0 else []
    for index, point in enumerate(points):
        found.append(point)
        found.append(point + 1 if index + 1 == len(points) else (point + points[index + 1]) / 2)
    return found


def _cells(conditions: set[str]) -> list[frozenset[str]]:
    """The sets of size conditions that can hold together, over every viewport size."""
    bounds = {condition: _bound(condition) for condition in conditions}
    axes = {
        axis: _classes({size for name, _, size in bounds.values() if name == axis})
        for axis in ("width", "height")
    }
    cells: dict[frozenset[str], None] = {}
    for width in axes["width"]:
        for height in axes["height"]:
            size = {"width": width, "height": height}
            holding = frozenset(
                condition
                for condition, (axis, minimum, limit) in bounds.items()
                if (size[axis] >= limit if minimum else size[axis] <= limit)
            )
            cells[holding] = None
    return list(cells)


def _applies(name: str, scheme: str, holding: frozenset[str]) -> bool:
    """Whether a rule for ``name`` (a scheme, or a scheme and a size condition) is in the reading
    of ``scheme`` in which the size conditions ``holding`` hold."""
    named, plus, condition = name.partition(_SIZED)
    return named == scheme and (not plus or condition in holding)


def _scheme_form(found: re.Match[str]) -> tuple[str, tuple[str, str] | None]:
    """The scheme and size feature (name, value) of a match of ``_media_grammar``."""
    groups = found.groups()
    if groups[0] is not None:
        return groups[0], None
    if groups[1] is not None:
        return groups[1], (groups[2], groups[3])
    return groups[6], (groups[4], groups[5])


def _reading(prelude: str, body: str) -> str | None:
    """The reading in which the rules of an at-rule apply, from its prelude (comments gone, nothing
    decoded) and its normalized body, read by the ASCII rules of ``media_attribute``:
    ``dark`` or ``light`` for the ``@media`` forms in ``_MEDIA_SCHEME``, and one reading of the
    scheme per size condition that joins it (``dark+(max-width: 600px)``), in which that size
    holds and the rules of the scheme alone apply too; the scheme alone is read without them. Any
    other form that names
    ``prefers-color-scheme`` anywhere (``not``, a list, ``or``, ``no-preference``, another
    feature, an unparsable form, a nested or other at-rule) is ``untrusted``: it may apply in
    either, so its rules are not read as a cascade. One that does not is a condition that no
    colour scheme decides, and is ``None``: not read."""
    found = _MEDIA_SCHEME.fullmatch(_ascii_blanks(prelude)) if _plain(prelude) else None
    if found is not None:
        scheme, size = _scheme_form(found)
        return scheme if size is None else f"{scheme}{_SIZED}({size[0]}: {size[1]})"
    named = _SCHEME_FEATURE in normalize(prelude) or _SCHEME_FEATURE in body or _MARK in prelude
    return _UNTRUSTED if named else None


def _blocks(text: str, expired: Callable[[], bool] | None) -> list[tuple[str, str, int, bool]]:
    """The blocks inside a block that hold no block themselves, and the style rules that do, as
    (prelude, body, depth: the blocks between it and the outer one, whether it holds a block),
    when every block around them is an at-rule. ``text`` may hold ``_COMMENT_MARK``: a body
    keeps it, a prelude does not."""
    plain = text.replace(_COMMENT_MARK, " ")
    found: list[tuple[str, str, int, bool]] = []
    parens = start = rules = 0  # rules: open blocks that are not at-rules
    open_blocks: list[list[Any]] = []  # prelude, where the body starts, holds a block
    for turn, match in enumerate(_STRUCTURE.finditer(plain)):
        if expired is not None and turn % CHECK_INTERVAL == 0 and expired():
            raise Expired
        sym = match.group()
        if sym == "(":
            parens += 1
        elif sym == ")":
            parens = max(parens - 1, 0)
        elif parens:
            continue
        elif sym == "{":
            if open_blocks:
                open_blocks[-1][2] = True
            prelude = plain[start : match.start()].strip()
            rules += not prelude.startswith("@")
            open_blocks.append([prelude, match.end(), False])
            start = match.end()
        elif sym == "}":
            start = match.end()
            if not open_blocks:
                continue
            prelude, begin, nested = open_blocks.pop()
            rules -= not prelude.startswith("@")
            if not rules and (not nested or not prelude.startswith("@")):
                found.append((prelude, text[begin : match.start()], len(open_blocks), nested))
        elif sym == ";":
            start = match.end()
    return found


def _add_conditional(
    sheet: Sheet, prelude: str, body: str, text: str, expired: Callable[[], bool] | None
) -> None:
    """The style rules in an at-rule go to the reading it names (``text`` is its normalized body).
    The rules of an untrusted block, or of a block more than one level inside it, are not read:
    each hides what its selector matches, whatever a later rule says, as does a style rule that
    holds a block. A rule that is not a lone simple selector, or sits in a rule that is not an
    at-rule, is not read (its ``color-scheme`` already is)."""
    reading = _reading(prelude, text)
    if reading is None or "{" not in body:
        return
    scheme, plus, condition = reading.partition(_SIZED)
    if plus and not sheet.may_add_condition(scheme, condition):
        reading = _UNTRUSTED
    for inner, inner_body, depth, holds in _blocks(body, expired):
        if inner.startswith("@"):
            continue
        if holds:  # what it declares is not read, and a block in it may apply anywhere
            _add_style(sheet, inner, "", None, hide=True, modelled=True)
            continue
        trusted = reading != _UNTRUSTED and depth == 0
        _add_style(sheet, inner, inner_body, (reading,) if trusted else None, hide=not trusted)


def _admit_schemes(sheet: Sheet, text: str) -> None:
    """Note every ``color-scheme`` in normalized ``text``, which a rule not modelled may apply."""
    declared = [found.group(1) for found in _COLOR_SCHEME.finditer(text)]
    sheet.admit(
        any(map(admits_dark, declared)),
        any(map(admits_only_dark, declared)),
        any(value.strip() for value in declared),
    )


def _add_rule(
    sheet: Sheet, prelude: str, body: str, expired: Callable[[], bool] | None = None
) -> None:
    prelude = prelude.strip()
    if not prelude:
        return
    if prelude.startswith("@") or "{" in body:
        text = normalize(body.replace(_COMMENT_MARK, " "))
        _admit_schemes(sheet, text)
        if prelude.startswith("@"):
            _add_conditional(sheet, prelude, body, text, expired)
        elif _SCHEME_FEATURE in text:  # a block nested in a style rule, which is not read
            _add_style(sheet, prelude, "", None, hide=True, modelled=True)
        return
    _add_style(sheet, prelude, body, None)


def _selector_key(selector: str) -> _Key | None:
    """The key of a selector that is modelled."""
    if selector == _ROOT:
        return ("r", _ROOT)
    match = _SIMPLE_SELECTOR.fullmatch(selector)
    if match is None or not match.group():
        return None
    tag, kind, name = match.groups()
    if kind is None:
        return ("t", str(tag))
    if kind == "#":
        return ("ti", f"{tag}#{name}") if tag else ("i", name)
    return ("tc", f"{tag}.{name}") if tag else ("c", name)


def _add_style(
    sheet: Sheet,
    prelude: str,
    body: str,
    only: tuple[str, ...] | None,
    hide: bool = False,
    modelled: bool = False,
) -> None:
    """One style rule, in every reading, or in those named. With ``hide`` it is not read: it
    hides what its selector matches in the dark reading, if it declares anything modelled (or
    ``modelled``)."""
    declarations, _ = _declarations(body)
    style = evaluate(declarations, sheet.scope)
    if style.refused:
        found = (_selector_key(normalize(raw)) for raw in prelude.split(","))
        sheet.refused.update(key for key in found if key is not None)
    if style == Style() and not modelled:
        return
    position = sheet.count
    sheet.count += 1
    keys: list[_Key] = []
    for raw in prelude.split(","):
        key = _selector_key(normalize(raw))
        if key is not None:
            keys.append(key)
        elif only is None and not hide:
            sheet.admit(style.dark, style.dark_only, style.scheme_set)
    if hide:
        sheet.add_all(keys, Style(direct=True), position, (_DARK,))
    else:
        sheet.add_all(keys, style, position, only)


# The whole value of a ``<style media>`` for a colour scheme: nothing is decoded, so an escape, a
# quote, a comment or a brace never matches.
_MEDIA_ATTRIBUTE: Final = _media_grammar(r"(?:(?:only )?(?:screen|all) and )?", " ?")
_UNTRUSTED_MEDIA: Final = "@media (prefers-color-scheme) and (x)"


_ASCII_BLANKS: Final = re.compile(r"[ \t\n\r\f]+")


def _ascii_blanks(value: str) -> str:
    """``value`` with each run of ASCII blanks one space, ends trimmed, and A-Z lower-cased; no
    other character changes (``str.lower`` turns U+212A into ``k``, ``str.split`` cuts at U+00A0).
    """
    lowered = "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in value)
    return _ASCII_BLANKS.sub(" ", lowered).strip(" ")


def _plain(text: str) -> bool:
    """Whether ``text`` is ASCII with no escape, so nothing in it is decoded or folded."""
    return text.isascii() and "\\" not in text


def media_attribute(value: str) -> str | None:
    """The prelude to read a ``<style>`` under, from its ``media`` attribute: a recognised form of
    ``_MEDIA_SCHEME`` in its canonical form, an untrusted one when the value names the feature in
    any other form (an escape spelling it, or a non-ASCII character in it, included), else
    ``None``: the sheet is read as part of the base."""
    found = _MEDIA_ATTRIBUTE.fullmatch(_ascii_blanks(value)) if _plain(value) else None
    if found is not None:
        scheme, size = _scheme_form(found)
        extra = "" if size is None else f" and ({size[0]}: {size[1]})"
        return f"@media (prefers-color-scheme: {scheme}){extra}"
    named = _SCHEME_FEATURE in normalize(value) or _MARK in value
    return _UNTRUSTED_MEDIA if named else None


def parse_media_stylesheet(
    css: str,
    prelude: str,
    scope: Scope | None = None,
    expired: Callable[[], bool] | None = None,
    into: Sheet | None = None,
) -> Sheet:
    """Read ``css`` as the body of the at-rule ``prelude`` (from ``media_attribute``) without
    joining the two as text, so nothing in ``css`` can end the block."""
    sheet = Sheet(scope) if into is None else into
    marked, _ = _strip_comments(css, _COMMENT_MARK)
    marked = marked.replace("<!--", " ").replace("-->", " ")
    normalized = normalize(marked.replace(_COMMENT_MARK, " "))
    _admit_schemes(sheet, normalized)
    _add_conditional(sheet, prelude, marked, normalized, expired)
    return sheet


def parse_stylesheet(
    css: str,
    scope: Scope | None = None,
    expired: Callable[[], bool] | None = None,
    into: Sheet | None = None,
) -> Sheet:
    """Read top-level rules; at-rules (with or without a block) and nested rules are skipped,
    except the rules in an ``@media`` block for a colour scheme and a block that names it.

    A var() in a rule never reads a custom property: it takes its fallback (unless that reads
    var() too, or the name is blocked in ``scope``), else the declaration hides. ``expired`` is
    asked every ``CHECK_INTERVAL`` symbols and raises ``Expired`` when true. The rules go into
    ``into``, after its own, when it is given.
    """
    sheet = Sheet(scope) if into is None else into
    marked, _ = _strip_comments(css, _COMMENT_MARK)
    marked = marked.replace("<!--", " ").replace("-->", " ")
    text = marked.replace(_COMMENT_MARK, " ")
    parens = block = start = body_start = 0
    prelude = ""
    for turn, match in enumerate(_STRUCTURE.finditer(text)):
        if expired is not None and turn % CHECK_INTERVAL == 0 and expired():
            raise Expired
        sym = match.group()
        if sym == "(":
            parens += 1
        elif sym == ")":
            parens = max(parens - 1, 0)
        elif parens:
            continue
        elif sym == "{":
            if block == 0:
                prelude, body_start = text[start : match.start()], match.end()
            block += 1
        elif sym == "}":
            if block == 0:
                start = match.end()
                continue
            block -= 1
            if block == 0:
                _add_rule(sheet, prelude, marked[body_start : match.start()], expired)
                start = match.end()
        elif sym == ";" and block == 0:
            start = match.end()
    return sheet


__all__ = [
    "BLURRED",
    "BLUR_PX",
    "CANVAS_TEXT",
    "CURRENT",
    "INHERITED",
    "KEEP_SIZE",
    "LINK_DEFAULT",
    "MEDIUM",
    "MIN_SCALE",
    "NO_FADE",
    "NO_ZOOM",
    "ONE",
    "REVERT_SIZE",
    "SMALLER",
    "SYSTEM_PREFIX",
    "TINY_PX",
    "UNKNOWN",
    "UNKNOWN_SIZE",
    "VISITED_DEFAULT",
    "WHITE",
    "Backdrop",
    "Backdrops",
    "Color",
    "ColorValue",
    "Declarations",
    "Exact",
    "Expired",
    "Fade",
    "Flag",
    "FontSize",
    "Props",
    "Scope",
    "Shade",
    "Sheet",
    "Sized",
    "Style",
    "Zoom",
    "admits_dark",
    "admits_only_dark",
    "backdrops",
    "blend",
    "compose",
    "custom_properties",
    "empty_size",
    "evaluate",
    "faint",
    "first_color",
    "font_size",
    "has_unmarked_controls",
    "is_system_text",
    "legacy_color",
    "light_text",
    "mark_controls_in_math",
    "media_attribute",
    "normalize",
    "normalize_declaration",
    "over",
    "override",
    "oversized",
    "painted",
    "parse_declarations",
    "parse_media_stylesheet",
    "parse_stylesheet",
    "preprocess",
    "selects_dark",
    "settle",
    "sized",
    "spaced_apart",
    "spacing_px",
    "strip_comments",
    "svg_transform",
    "too_small",
]
