"""The small CSS subset that decides whether mail text is shown (T-04).

Pure and linear in the input: comments, strings and escapes are scanned once with regexes whose
alternatives cannot overlap, and no value is skipped for being long. Only what hides text is
understood: ``display``, ``visibility``, ``opacity``, font size, text and background colour,
clipping, off-screen positioning, plus single tag, class, id or ``tag.class`` rules from
stylesheets. Everything else is ignored.

Lengths in any unit are compared with the hiding thresholds at an assumed em and box size; an
unknown unit or expression in a hiding property fails closed.

Colours: hex, ``rgb()``, ``hsl()`` and ``hwb()`` in the legacy and modern syntax, the named and
the common system colours, with alpha. Any other colour value is "unknown" and hides the text: a
browser would drop it or paint a colour this module cannot compare.

Cascade: for the inherited properties an ``!important`` declaration beats a normal one from any
origin, otherwise the later wins; ``display`` and the other subtree-hiding properties are an OR,
so a conflict hides. An unquoted ``url(`` is one token (CSS Syntax 4.3.6); a quote inside it, or an
unclosed comment, or an escape inside a function name, makes the caller treat the element as
hidden. Input is preprocessed first (CR, CRLF and FF become LF). A background image with a known
fallback colour is compared by that colour; a gradient counts as a colour only when all its stops
agree; otherwise the backdrop is unknown and text is kept.

Hiding states inherit through a ``Flag`` allowlist: only a recognised value (an absolute size above
one point, a size keyword, ``visible``, ``initial``) clears an inherited state. Relative sizes,
``inherit``, functions, garbage and the whole ``font`` shorthand never do.

Any ``var()`` or ``env()`` in a hiding property fails closed (hidden): the value of a variable
depends on ancestors, case and rule order, which are not modelled. Layouts built on variables
over-hide, and the note says so.
"""

from __future__ import annotations

import enum
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

Color = tuple[int, int, int] | tuple[int, int, int, int]  # RGB, or RGB and an alpha of 1-254
# None: not declared. Strings: "transparent"; "inherit" (the parent's value); "currentcolor";
# "unknown" (declared but not understood, so it fails closed); "image" (an unknown backdrop).
ColorValue = Color | str | None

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
_NAMED_COLOR_TABLE: Final = """
aliceblue:f0f8ff antiquewhite:faebd7 aqua:00ffff aquamarine:7fffd4 azure:f0ffff beige:f5f5dc
bisque:ffe4c4 black:000000 blanchedalmond:ffebcd blue:0000ff blueviolet:8a2be2 brown:a52a2a
burlywood:deb887 cadetblue:5f9ea0 chartreuse:7fff00 chocolate:d2691e coral:ff7f50
cornflowerblue:6495ed cornsilk:fff8dc crimson:dc143c cyan:00ffff darkblue:00008b darkcyan:008b8b
darkgoldenrod:b8860b darkgray:a9a9a9 darkgreen:006400 darkgrey:a9a9a9 darkkhaki:bdb76b
darkmagenta:8b008b darkolivegreen:556b2f darkorange:ff8c00 darkorchid:9932cc darkred:8b0000
darksalmon:e9967a darkseagreen:8fbc8f darkslateblue:483d8b darkslategray:2f4f4f
darkslategrey:2f4f4f darkturquoise:00ced1 darkviolet:9400d3 deeppink:ff1493 deepskyblue:00bfff
dimgray:696969 dimgrey:696969 dodgerblue:1e90ff firebrick:b22222 floralwhite:fffaf0
forestgreen:228b22 fuchsia:ff00ff gainsboro:dcdcdc ghostwhite:f8f8ff gold:ffd700 goldenrod:daa520
gray:808080 green:008000 greenyellow:adff2f grey:808080 honeydew:f0fff0 hotpink:ff69b4
indianred:cd5c5c indigo:4b0082 ivory:fffff0 khaki:f0e68c lavender:e6e6fa lavenderblush:fff0f5
lawngreen:7cfc00 lemonchiffon:fffacd lightblue:add8e6 lightcoral:f08080 lightcyan:e0ffff
lightgoldenrodyellow:fafad2 lightgray:d3d3d3 lightgreen:90ee90 lightgrey:d3d3d3 lightpink:ffb6c1
lightsalmon:ffa07a lightseagreen:20b2aa lightskyblue:87cefa lightslategray:778899
lightslategrey:778899 lightsteelblue:b0c4de lightyellow:ffffe0 lime:00ff00 limegreen:32cd32
linen:faf0e6 magenta:ff00ff maroon:800000 mediumaquamarine:66cdaa mediumblue:0000cd
mediumorchid:ba55d3 mediumpurple:9370db mediumseagreen:3cb371 mediumslateblue:7b68ee
mediumspringgreen:00fa9a mediumturquoise:48d1cc mediumvioletred:c71585 midnightblue:191970
mintcream:f5fffa mistyrose:ffe4e1 moccasin:ffe4b5 navajowhite:ffdead navy:000080 oldlace:fdf5e6
olive:808000 olivedrab:6b8e23 orange:ffa500 orangered:ff4500 orchid:da70d6 palegoldenrod:eee8aa
palegreen:98fb98 paleturquoise:afeeee palevioletred:db7093 papayawhip:ffefd5 peachpuff:ffdab9
peru:cd853f pink:ffc0cb plum:dda0dd powderblue:b0e0e6 purple:800080 rebeccapurple:663399
red:ff0000 rosybrown:bc8f8f royalblue:4169e1 saddlebrown:8b4513 salmon:fa8072 sandybrown:f4a460
seagreen:2e8b57 seashell:fff5ee sienna:a0522d silver:c0c0c0 skyblue:87ceeb slateblue:6a5acd
slategray:708090 slategrey:708090 snow:fffafa springgreen:00ff7f steelblue:4682b4 tan:d2b48c
teal:008080 thistle:d8bfd8 tomato:ff6347 turquoise:40e0d0 violet:ee82ee wheat:f5deb3
white:ffffff whitesmoke:f5f5f5 yellow:ffff00 yellowgreen:9acd32
"""
_NAMED_COLORS: Final = {
    name: (int(hexa[0:2], 16), int(hexa[2:4], 16), int(hexa[4:6], 16))
    for name, hexa in (entry.split(":") for entry in _NAMED_COLOR_TABLE.split())
}
# Light-scheme defaults; any other system colour is unknown.
_SYSTEM_COLORS: Final = {
    **dict.fromkeys(("canvas", "window", "field", "highlighttext"), (255, 255, 255)),
    **dict.fromkeys(
        (
            "canvastext",
            "windowtext",
            "fieldtext",
            "buttontext",
            "menutext",
            "captiontext",
            "infotext",
            "marktext",
        ),
        (0, 0, 0),
    ),
    **dict.fromkeys(("buttonface", "threedface", "menu"), (240, 240, 240)),
    "graytext": (128, 128, 128),
    "linktext": (0, 0, 238),
    "visitedtext": (85, 26, 139),
    "activetext": (255, 0, 0),
    "mark": (255, 255, 0),
    "highlight": (0, 120, 215),
    "infobackground": (255, 255, 225),
}
_HEX_DIGITS: Final = frozenset("0123456789abcdefABCDEF")
_COLOR_FUNCTIONS: Final = frozenset({"rgb", "rgba", "hsl", "hsla", "hwb"})
_COLOR_ARG: Final = re.compile(
    r"([+-]?(?:\d++(?:\.\d++)?|\.\d++)(?:e[+-]?\d++)?)(%|deg|grad|rad|turn)?"
)
_HUE_DEGREES: Final = {"": 1.0, "deg": 1.0, "grad": 0.9, "rad": 180 / math.pi, "turn": 360.0}
_RESETS: Final = frozenset({"inherit", "unset", "revert", "revert-layer"})
_FAR: Final = 1000.0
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
# Assumed sizes, so relative lengths can be compared with the thresholds: an em, and the box
# (containing block or viewport) that percentages and viewport units divide.
_EM_PX: Final = 16.0
_BOX_PX: Final = 1000.0
_FONT_UNITS: Final = {  # in em
    **dict.fromkeys(("em", "rem", "ic", "ric"), 1.0),
    **dict.fromkeys(("ex", "rex", "ch", "rch"), 0.5),
    **dict.fromkeys(("cap", "rcap"), 0.7),
    **dict.fromkeys(("lh", "rlh"), 1.2),
}
_BOX_UNIT: Final = re.compile(r"%|[sld]?v(?:w|h|i|b|min|max)|cq(?:w|h|i|b|min|max)")
_ALPHA_STEP: Final = 1 / 255
# The side an offset moves the box off-screen to: -1 left or up, 1 right or down, 0 either.
# A large positive left or top can be scrolled to; logical properties depend on the writing mode.
_OFFSETS: Final = {
    **dict.fromkeys(("left", "top", "margin-left", "margin-top", "text-indent"), -1),
    **dict.fromkeys(("right", "bottom"), 0),
    **dict.fromkeys(
        (
            f"{kind}-{axis}{end}"
            for kind in ("inset", "margin")
            for axis in ("inline", "block")
            for end in ("", "-start", "-end")
        ),
        0,
    ),
}
# Shorthands: the side of each of top, right, bottom and left; None never moves the box.
_SHORTHAND_OFFSETS: Final = {"margin": (-1, None, None, -1), "inset": (-1, 0, 0, -1)}
_SHORTHAND_INDEX: Final = ((0, 0, 0, 0), (0, 1, 0, 1), (0, 1, 2, 1), (0, 1, 2, 3))
_OFFSET_PROPERTIES: Final = frozenset({*_OFFSETS, *_SHORTHAND_OFFSETS})
_SIZE_PROPERTIES: Final = frozenset({"height", "max-height", "width", "max-width"})
_CLIPPING: Final = frozenset({"hidden", "clip"})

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


Image = Color | bool | None  # a gradient of one colour, any other image, or none (False)


def _later(earlier: ColorValue, later: ColorValue) -> ColorValue:
    return earlier if later is None else later


def _later_image(earlier: Image, later: Image) -> Image:
    return earlier if later is None else later


@dataclass(frozen=True, slots=True)
class Props:
    """Inherited properties of one importance level; ``None`` means not declared."""

    tiny: Flag | None = None  # the text is too small to read
    invisible: Flag | None = None  # visibility is hidden or collapse
    color: ColorValue = None  # text colour
    background: ColorValue = None  # background colour
    image: Image = None  # background image
    fill: ColorValue = None  # -webkit-text-fill-color, painted instead of the text colour

    def merge(self, later: Props) -> Props:
        return Props(
            override(self.tiny, later.tiny),
            override(self.invisible, later.invisible),
            _later(self.color, later.color),
            _later(self.background, later.background),
            _later_image(self.image, later.image),
            _later(self.fill, later.fill),
        )


@dataclass(frozen=True, slots=True)
class Style:
    """What declarations say about visibility; an important value beats a normal one.

    ``hidden`` is an OR over every origin and importance, so a conflict hides rather than
    shows. The inherited properties follow the cascade: important first, then the later one.
    """

    direct: bool = False  # display, opacity, off-screen, ...: the subtree is gone
    clipped: bool = False  # overflow clips
    empty: bool = False  # nothing fits: a tiny box, or text indented out of it
    normal: Props = Props()
    important: Props = Props()

    @property
    def hidden(self) -> bool:
        """The whole subtree is gone, whatever its children declare."""
        return self.direct or (self.clipped and self.empty)

    def merge(self, later: Style) -> Style:
        return Style(
            self.direct or later.direct,
            self.clipped or later.clipped,
            self.empty or later.empty,
            self.normal.merge(later.normal),
            self.important.merge(later.important),
        )

    @property
    def tiny(self) -> Flag | None:
        return override(self.normal.tiny, self.important.tiny)

    @property
    def invisible(self) -> Flag | None:
        return override(self.normal.invisible, self.important.invisible)

    @property
    def color(self) -> ColorValue:
        """The text colour; ``None``: the parent's."""
        color = _later(self.normal.color, self.important.color)
        return None if color == "inherit" else color

    @property
    def fill(self) -> ColorValue:
        """The fill colour; ``None``: the parent's, ``"currentcolor"``: the text colour."""
        fill = _later(self.normal.fill, self.important.fill)
        return None if fill == "inherit" else fill

    @property
    def background(self) -> ColorValue:
        """The backdrop the element paints; ``None``: the parent's shows through.

        A one-colour gradient paints over the background colour. Any other image counts as its
        fallback colour if one is declared, else it is ``"image"``.
        """
        color = _later(self.normal.background, self.important.background)
        image = _later_image(self.normal.image, self.important.image)
        if color == "transparent":
            color = None
        if isinstance(image, tuple):
            if color is None or alpha(image) == 255:
                return image
            return blend(image, color) if isinstance(color, tuple) else "unknown"
        if color is None and image is True:
            return "image"
        return color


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


def strip_comments(text: str) -> tuple[str, bool]:
    """Replace comments with a space; ``/*`` inside a string or after ``\\`` starts none.

    The second value is true when a comment is never closed (the rest is dropped).
    """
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
        parts.append(" ")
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


def parse_declarations(text: str) -> tuple[Declarations, bool]:
    """Split a declaration list; the flag asks the caller to fail closed.

    It is set for an unclosed comment and for a quote inside an unquoted ``url(``, which parsers
    disagree about.
    """
    text, unclosed = strip_comments(text)
    unsafe = unclosed or _quote_in_url(text) or _escaped_function_name(text)
    parts: list[str] = []
    depth = start = 0
    for match in _STRUCTURE.finditer(text):
        sym = match.group()
        if sym == "(":
            depth += 1
        elif sym == ")":
            depth = max(depth - 1, 0)
        elif sym == ";" and depth == 0:
            parts.append(text[start : match.start()])
            start = match.end()
    parts.append(text[start:])
    result: Declarations = []
    for part in parts:
        name, sep, value = part.partition(":")
        if sep:
            cleaned, important = _split_important(normalize(value))
            result.append((normalize(name), cleaned, important))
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


def _length_px(number: float, unit: str, percent: float = _BOX_PX / 100) -> float | None:
    """A length in px, relative units at the assumed sizes; ``None`` for an unknown unit.

    A bare number is px, as in quirks mode.
    """
    if unit == "" or unit in _ABSOLUTE_UNITS:
        return number * _ABSOLUTE_UNITS.get(unit, 1.0)
    if unit in _FONT_UNITS:
        return number * _FONT_UNITS[unit] * _EM_PX
    if _BOX_UNIT.fullmatch(unit):
        return number * (percent if unit == "%" else _BOX_PX / 100)
    return None


def _font_px(number: float, unit: str) -> float | None:
    """A font size in px; a percentage is of the parent's size."""
    return _length_px(number, unit, _EM_PX / 100)


def _opacity_unit(number: float, unit: str) -> float | None:
    if unit == "%":
        return number / 100
    return number * _ABSOLUTE_UNITS[unit] if unit in _ABSOLUTE_UNITS else None


def _with_alpha(rgb: tuple[int, int, int], alpha: float) -> Color | str:
    if not alpha >= _ALPHA_STEP:  # also NaN
        return "transparent"
    level = round(min(alpha, 1.0) * 255)
    return rgb if level >= 255 else (*rgb, level)


def alpha(color: Color) -> int:
    return next(iter(color[3:]), 255)


def blend(top: Color, bottom: Color) -> Color:
    """``top`` composited over ``bottom``."""
    over = alpha(top) / 255
    if over >= 1:
        return top
    under = alpha(bottom) / 255 * (1 - over)
    total = over + under
    red, green, blue = (round((top[i] * over + bottom[i] * under) / total) for i in range(3))
    level = round(total * 255)
    return (red, green, blue) if level >= 255 else (red, green, blue, level)


def _hex_color(digits: str) -> Color | str | None:
    if len(digits) not in (3, 4, 6, 8) or not _HEX_DIGITS.issuperset(digits):
        return None
    if len(digits) < 6:
        digits = "".join(c * 2 for c in digits)
    rgb = int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16)
    return _with_alpha(rgb, int(digits[6:8], 16) / 255 if len(digits) == 8 else 1.0)


def _color_args(name: str, body: str) -> tuple[list[str], str | None] | None:
    """The three channel tokens and the alpha token, in the legacy comma or the modern syntax."""
    if "," in body:
        parts = [part.strip() for part in body.split(",")]
        if name == "hwb" or "/" in body or len(parts) not in (3, 4):
            return None
        if any(not part or " " in part or part == "none" for part in parts):
            return None
        return parts[:3], parts[3] if len(parts) == 4 else None
    head, slash, tail = body.partition("/")
    channels, alpha_tokens = head.split(), tail.split()
    if len(channels) != 3 or (slash and len(alpha_tokens) != 1) or "/" in tail:
        return None
    return channels, alpha_tokens[0] if slash else None


def _color_arg(text: str) -> tuple[float, str] | None:
    if text == "none":
        return 0.0, "none"
    match = _COLOR_ARG.fullmatch(text)
    if match is None:
        return None
    number = float(match.group(1))
    return (number, match.group(2) or "") if math.isfinite(number) else None


def _hsl(hue: float, saturation: float, lightness: float) -> list[float]:
    saturation, lightness = min(max(saturation, 0.0), 1.0), min(max(lightness, 0.0), 1.0)
    chroma = saturation * min(lightness, 1 - lightness)

    def channel(n: int) -> float:
        k = (n + hue / 30) % 12
        return 255 * (lightness - chroma * max(-1.0, min(k - 3, 9 - k, 1.0)))

    return [channel(0), channel(8), channel(4)]


def _hwb(hue: float, white: float, black: float) -> list[float]:
    white, black = min(max(white, 0.0), 1.0), min(max(black, 0.0), 1.0)
    if white + black >= 1:
        return [255 * white / (white + black)] * 3
    return [c * (1 - white - black) + 255 * white for c in _hsl(hue, 1.0, 0.5)]


def _color_function(name: str, body: str) -> Color | str | None:
    """``rgb()``, ``rgba()``, ``hsl()``, ``hsla()`` or ``hwb()``; ``None`` if not valid CSS.

    Strict on purpose: a browser drops an invalid colour and shows the inherited one.
    """
    args = _color_args(name, body)
    if args is None:
        return None
    tokens, alpha_token = args
    parsed = [_color_arg(token) for token in tokens]
    opacity = _color_arg(alpha_token) if alpha_token is not None else (1.0, "")
    if opacity is None or opacity[1] not in ("", "%", "none"):
        return None
    first, second, third = parsed
    if first is None or second is None or third is None:
        return None
    legacy = "," in body
    if name.startswith("rgb"):
        units = {first[1], second[1], third[1]}
        if not units <= {"", "%", "none"} or (legacy and len(units) != 1):
            return None
        channels = [v * 2.55 if unit == "%" else v for v, unit in (first, second, third)]
    else:
        if first[1] == "%" or not {second[1], third[1]} <= {"", "%", "none"}:
            return None
        if legacy and (second[1], third[1]) != ("%", "%"):
            return None
        hue = 0.0 if first[1] == "none" else first[0] * _HUE_DEGREES[first[1]]
        convert = _hsl if name.startswith("hsl") else _hwb
        channels = convert(hue % 360, second[0] / 100, third[0] / 100)
    red, green, blue = (min(max(round(c), 0), 255) for c in channels)
    return _with_alpha((red, green, blue), opacity[0] / (100 if opacity[1] == "%" else 1))


def _color(value: str) -> Color | str | None:
    """A colour, ``"transparent"``, or ``None`` when ``value`` is not a colour this module reads."""
    if value == "transparent":
        return "transparent"
    named = _NAMED_COLORS.get(value) or _SYSTEM_COLORS.get(value)
    if named is not None:
        return named
    if value.startswith("#"):
        return _hex_color(value[1:])
    name, paren, rest = value.partition("(")
    if paren and rest.endswith(")") and name in _COLOR_FUNCTIONS:
        return _color_function(name, rest[:-1])
    return None


def legacy_color(value: str) -> Color | None:
    """An HTML colour attribute (``bgcolor``, ``<font color>``): the HTML legacy colour rules.

    Every string but an empty one and ``transparent`` is some colour, as in a browser.
    """
    text = value.strip(" \t\n\f\r")
    if not text or text.lower() == "transparent":
        return None
    named = _NAMED_COLORS.get(text.lower())
    if named is not None:
        return named
    if len(text) == 4 and text[0] == "#" and _HEX_DIGITS.issuperset(text[1:]):
        return int(text[1], 16) * 17, int(text[2], 16) * 17, int(text[3], 16) * 17
    text = "".join("00" if ord(c) > 0xFFFF else c for c in text[:128])[:128].removeprefix("#")
    text = "".join(c if c in _HEX_DIGITS else "0" for c in text) or "0"
    text += "0" * (-len(text) % 3)
    length = len(text) // 3
    parts = [text[i * length : (i + 1) * length][-8:] for i in range(3)]
    while len(parts[0]) > 2 and all(part[0] == "0" for part in parts):
        parts = [part[1:] for part in parts]
    red, green, blue = (int(part[:2], 16) for part in parts)
    return red, green, blue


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


def _text_color(value: str, *, fill: bool) -> ColorValue:
    """``color`` (or with ``fill``, ``-webkit-text-fill-color``, whose default is the colour)."""
    if not value:
        return None
    if value in _RESETS or (value == "currentcolor" and not fill):
        return "inherit"
    if value in ("currentcolor", "initial"):
        return "currentcolor" if fill else (0, 0, 0)
    found = _color(value)
    return "unknown" if found is None else found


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
    r"\s*(?:(?P<num>[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)(?P<unit>[a-z%]*)"
    r"|(?P<fn>-?[a-z][a-z0-9-]*)\(|(?P<op>[-+*/(),)])|(?P<word>[^\s()+*/,-]+))"
)
_CONSTANTS: Final = {
    "infinity": math.inf,
    "nan": math.nan,
    "pi": math.pi,
    "e": math.e,
}
_MAX_MATH_DEPTH: Final = 24
_DEEP: Final = float("-inf")  # fails closed: below every hiding threshold
_Token = tuple[str, str, str]  # kind (num, fn, op, word), text, unit
_Unit = Callable[[float, str], float | None]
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
                tokens.append((kind, match.group(kind), match.group("unit") or ""))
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

    ``unit`` converts a dimension; one it does not know is unknown. ``min()`` and ``clamp()``
    still give an upper bound, which is all the hiding checks need. Any other function fails
    closed.
    """

    def __init__(self, tokens: list[_Token], unit: _Unit) -> None:
        self.tokens = tokens
        self.index = 0
        self.unit = unit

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
        while self._peek("op", "+", "-"):
            sign = self._next()[1]
            left, right = value[0], self._product(depth)
            if left is None or right[0] is None or not (value[1] and right[1]):
                value = _UNKNOWN
            else:
                value = (left + right[0] if sign == "+" else left - right[0], True)
        return value

    def _product(self, depth: int) -> _Val:
        value = self._operand(depth)
        while self._peek("op", "*", "/"):
            sign = self._next()[1]
            left, right = value[0], self._operand(depth)
            zero = (value[1] and left == 0 and not _nonfinite(right)) or (
                right[1] and right[0] == 0 and not _nonfinite(value)
            )
            if sign == "*" and zero:
                value = (0.0, True)
            elif left is None or right[0] is None or not (value[1] and right[1]):
                value = _UNKNOWN
            elif sign == "*":
                value = (left * right[0], True)
            else:
                value = (_divide(left, right[0]), True)
        return value

    def _operand(self, depth: int) -> _Val:
        if depth > _MAX_MATH_DEPTH:
            raise _FailClosed
        kind, text, unit = self._next()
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
            return (_CONSTANTS[text], True) if text in _CONSTANTS else _UNKNOWN
        raise _Bail

    def _skip_group(self) -> None:
        open_groups = 1
        while open_groups:
            kind, text, _ = self._next()
            if kind == "fn" or (kind == "op" and text == "("):
                open_groups += 1
            elif kind == "op" and text == ")":
                open_groups -= 1

    def _number(self, text: str, unit: str) -> _Val:
        try:
            number = float(text)
        except (ValueError, OverflowError):
            raise _Bail from None
        if unit == "":
            return number, True
        converted = self.unit(number, unit)
        if converted is not None:
            return converted, True
        return (0.0, True) if number == 0 else _UNKNOWN

    def _call(self, name: str, depth: int) -> _Val:
        args = [self.total(depth)]
        while self._peek("op", ","):
            self._next()
            args.append(self.total(depth))
        self._expect(")")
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


def _math_value(value: str, unit: _Unit) -> float | None:
    """The value (or an upper bound) of a constant math function, ``None`` if not understood.

    A function that is not implemented (``var()`` and ``env()`` are resolved before this), a
    non-finite result and nesting past the limit fail closed: ``-inf``, under every threshold.
    """
    name = _function_name(value)
    if name is None:
        return None
    if name not in _MATH_FUNCTIONS:
        return _DEEP
    tokens = _math_tokens(value)
    if tokens is None:
        return None
    parser = _MathParser(tokens, unit)
    try:
        result = parser.total(0)
    except _FailClosed:
        return _DEEP
    except _Bail:
        return None
    if not parser.done() or result[0] is None:
        return None
    return result[0] if math.isfinite(result[0]) else _DEEP


_STRICT_LENGTH: Final = re.compile(r"(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?[a-z]+")


def _size_flag(value: str) -> Flag:
    """Classify one size value: only an absolute length or keyword may clear a tiny size."""
    constant = _math_value(value, _font_px)
    if constant is not None:
        return Flag.ON if constant <= _TINY_PX else Flag.INHERIT
    number = _number(value)
    if number is not None:
        size, unit = number
        if size <= 0:
            return Flag.ON
        if unit in _ABSOLUTE_UNITS:
            if _tiny(size, unit):
                return Flag.ON
            return Flag.OFF if _STRICT_LENGTH.fullmatch(value.lstrip("+")) else Flag.INHERIT
        px = _font_px(size, unit)
        return Flag.ON if px is not None and px <= _TINY_PX else Flag.INHERIT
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


def _length(value: str) -> float | None:
    """One length token in px; NaN for a number or function not understood, ``None`` otherwise."""
    number = _number(value)
    if number is not None:
        px = _length_px(*number)
        return math.nan if px is None else px
    if _function_name(value) is None:
        return None
    constant = _math_value(value, _length_px)
    return constant if constant is not None and math.isfinite(constant) else math.nan


def _beyond(px: float | None, side: int | None) -> bool:
    """Whether an offset of ``px`` moves the box off-screen to ``side``; NaN fails closed."""
    if px is None or side is None:
        return False
    if math.isnan(px):
        return True
    if side == 0:
        return abs(px) >= _FAR
    return px * side >= _FAR


def _off_screen(name: str, value: str) -> bool:
    tokens = _tokens(value)
    if name not in _SHORTHAND_OFFSETS:
        return any(_beyond(_length(token), _OFFSETS[name]) for token in tokens)
    if len(tokens) > 4:
        return any(_beyond(_length(token), 0) for token in tokens)
    sides = _SHORTHAND_OFFSETS[name]
    indices = _SHORTHAND_INDEX[len(tokens) - 1] if tokens else ()
    return any(_beyond(_length(tokens[i]), side) for i, side in zip(indices, sides, strict=False))


def _transparent(value: str) -> bool:
    """Whether an ``opacity`` value renders as nothing (below one 8-bit alpha step)."""
    number = _number(value)
    if number is not None:
        return number[0] / (100 if number[1] == "%" else 1) < _ALPHA_STEP
    constant = _math_value(value, _opacity_unit)
    return constant is not None and constant < _ALPHA_STEP


def _empty_size(value: str) -> bool:
    """Whether a box size is too small to show a line of text; NaN fails closed."""
    px = _length(value)
    return px is not None and not px > _TINY_PX


_BOXES: Final = frozenset(
    {"margin-box", "border-box", "padding-box", "content-box", "fill-box", "stroke-box", "view-box"}
)
_RADII: Final = frozenset({"closest-side", "farthest-side", "closest-corner", "farthest-corner"})


def _unreadable(px: float | None) -> bool:
    return px is None or not px > _TINY_PX  # NaN too


def _clip_hides(value: str) -> bool:
    """``clip``: only ``auto`` or a ``rect()`` wider and taller than a point shows the text."""
    if value in ("auto", "initial") or value in _RESETS:
        return False
    name, paren, body = value.partition("(")
    edges = body.removesuffix(")").replace(",", " ").split()
    if name != "rect" or not paren or len(edges) != 4:
        return True
    px = [None if edge == "auto" else _length(edge) for edge in edges]
    if any(
        edge != "auto" and (v is None or math.isnan(v)) for edge, v in zip(edges, px, strict=True)
    ):
        return True
    top, right, bottom, left = px
    return any(
        start is not None and end is not None and _unreadable(end - start)
        for start, end in ((top, bottom), (left, right))
    )


def _shape_hides(name: str, args: list[str]) -> bool:
    """Whether an ``inset()``, ``circle()`` or ``ellipse()`` clip leaves less than a point."""
    if name == "inset":
        args = args[: args.index("round")] if "round" in args else args
        px = [_length(arg) for arg in args]
        if not 1 <= len(px) <= 4 or any(v is None or math.isnan(v) for v in px):
            return True
        top, right, bottom, left = (px[i] or 0.0 for i in _SHORTHAND_INDEX[len(px) - 1])
        return _BOX_PX - top - bottom <= _TINY_PX or _BOX_PX - left - right <= _TINY_PX
    radii = args[: args.index("at")] if "at" in args else args
    if len(radii) > (1 if name == "circle" else 2):
        return True
    return any(radius not in _RADII and _unreadable(_length(radius)) for radius in radii)


def _clip_path_hides(value: str) -> bool:
    """``clip-path``: an allowlist; a shape it cannot measure, a path or a ``url()`` hides."""
    if value in ("none", "initial") or value in _RESETS:
        return False
    shapes = [token for token in _tokens(value) if token not in _BOXES]
    if not shapes:
        return False
    name, paren, body = shapes[0].partition("(")
    if len(shapes) > 1 or not paren or name not in ("inset", "circle", "ellipse"):
        return True
    return _shape_hides(name, _tokens(body.removesuffix(")")))


def _hides(name: str, value: str) -> bool:
    """Whether one declaration removes the element and everything below it."""
    if name == "-webkit-clip-path":
        name = "clip-path"
    if value == _FAILED and name in ("display", "mso-hide", "content-visibility"):
        return True
    if name == "display":
        return value == "none"
    if name == "content-visibility":
        return value == "hidden"
    if name == "opacity":
        return _transparent(value)
    if name == "mso-hide":
        return value == "all"
    if name in _OFFSET_PROPERTIES:
        return _off_screen(name, value)
    if name == "clip":
        return _clip_hides(value)
    return name == "clip-path" and _clip_path_hides(value)


_GRADIENT: Final = re.compile(r"(?:repeating-)?(?:linear|radial|conic)-gradient\(")
# Words of a gradient argument that is not a colour stop: direction, shape, size, position and
# interpolation colour space.
_GRADIENT_WORDS: Final = frozenset(
    {
        *("to", "at", "from", "in", "circle", "ellipse", "center"),
        *("left", "right", "top", "bottom"),
        *("closest-side", "closest-corner", "farthest-side", "farthest-corner"),
        *("shorter", "longer", "increasing", "decreasing", "hue"),
        *("srgb", "srgb-linear", "display-p3", "a98-rgb", "prophoto-rgb", "rec2020"),
        *("lab", "oklab", "lch", "oklch", "hsl", "hwb", "xyz", "xyz-d50", "xyz-d65"),
    }
)
_BACKGROUND_WORDS: Final = frozenset(
    {
        *("repeat", "repeat-x", "repeat-y", "no-repeat", "space", "round"),
        *("scroll", "fixed", "local", "top", "bottom", "left", "right", "center"),
        *("border-box", "padding-box", "content-box", "text", "auto", "cover", "contain", "none"),
    }
)
_IMAGE_FUNCTIONS: Final = frozenset(
    {
        "url",
        *("linear-gradient", "radial-gradient", "conic-gradient"),
        *("repeating-linear-gradient", "repeating-radial-gradient", "repeating-conic-gradient"),
        *("image-set", "cross-fade", "image", "element"),
    }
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


def _stop_color(argument: str) -> Color | str | None:
    """The colour of a stop, ``None`` for any other argument, ``"unknown"`` if not understood."""
    colors: list[Color | str] = []
    for token in _tokens(argument.strip()):
        found = _color(token)
        if found is not None:
            colors.append(found)
        elif token not in _GRADIENT_WORDS and _number(token) is None:
            return "unknown"
    if len(colors) > 1:
        return "unknown"
    return colors[0] if colors else None


def _gradient_color(value: str) -> Color | str | None:
    """The one colour every stop of every gradient has, else ``None``; any ``url(`` spoils it.

    A stop colour that is not understood makes it ``"unknown"``.
    """
    stops: set[Color] = set()
    unclear = "url(" in value
    position = 0
    while True:
        match = _GRADIENT.search(value, position)
        if match is None:
            break
        arguments, position = _arguments(value, match.end())
        for argument in arguments:
            found = _stop_color(argument)
            if found == "unknown":
                return "unknown"
            if isinstance(found, tuple):
                stops.add(found)
            elif found is not None:
                unclear = True  # a transparent stop: the backdrop shows through
    return next(iter(stops)) if len(stops) == 1 and not unclear else None


def _background_color(value: str) -> ColorValue:
    if not value:
        return None
    if value in _RESETS or value == "initial":
        return "transparent"
    if value == "currentcolor":
        return "currentcolor"
    found = _color(value)
    return "unknown" if found is None else found


def _image(value: str) -> tuple[ColorValue, Image]:
    uniform = _gradient_color(value)
    if uniform == "unknown":
        return "unknown", True
    return None, uniform if isinstance(uniform, tuple) else True


def _background_shorthand(value: str) -> tuple[ColorValue, Image]:
    """The shorthand resets the colour and image it omits; an unrecognised token is unknown."""
    if not value:
        return None, None
    if value in _RESETS or value == "initial":
        return "transparent", False
    colors: list[ColorValue] = []
    unknown = has_image = False
    for part in _tokens(value, " ,/"):
        found = "currentcolor" if part == "currentcolor" else _color(part)
        name = _function_name(part)
        if found is not None:
            colors.append(found)
        elif name in _IMAGE_FUNCTIONS:
            has_image = True
        elif part not in _BACKGROUND_WORDS and _number(part) is None:
            unknown = unknown or name not in _MATH_FUNCTIONS
    color: ColorValue = "unknown" if unknown or len(colors) > 1 else next(iter(colors), None)
    if not has_image:
        return color or "transparent", False
    image_color, image = _image(value)
    return image_color or color or "transparent", image


def _background_image(value: str) -> tuple[ColorValue, Image]:
    if not value:
        return None, None
    if any(_function_name(token) is not None for token in _tokens(value, " ,")):
        return _image(value)
    return None, False if value in _RESETS or value in ("initial", "none") else None


def _props(declarations: Declarations) -> Props:
    tiny: Flag | None = None
    invisible: Flag | None = None
    color: ColorValue = None
    fill: ColorValue = None
    background: ColorValue = None
    image: Image = None
    for name, value, _ in declarations:
        if name == "visibility" and value:
            invisible = override(invisible, _visibility(value))
        elif name in ("font-size", "font"):
            size = _font_size(value) if name == "font-size" else _shorthand_size(value)
            tiny = override(tiny, size)
        elif name == "color":
            color = _later(color, _text_color(value, fill=False))
        elif name == "-webkit-text-fill-color":
            fill = _later(fill, _text_color(value, fill=True))
        elif name == "background-color":
            background = _later(background, _background_color(value))
        elif name in ("background", "background-image"):
            parse = _background_shorthand if name == "background" else _background_image
            found, layer = parse(value)
            background, image = _later(background, found), _later_image(image, layer)
    return Props(tiny, invisible, color, background, image, fill)


# --- variables ---------------------------------------------------------------------------------

_VARIABLE_PROPERTIES: Final = frozenset(
    {
        "display",
        "visibility",
        "opacity",
        "mso-hide",
        "clip-path",
        "-webkit-clip-path",
        "clip",
        "content-visibility",
        "font-size",
        "font",
        "overflow",
        "overflow-x",
        "overflow-y",
        *_OFFSET_PROPERTIES,
        *_SIZE_PROPERTIES,
    }
)
# A value no property can read as visible: functions it does not implement fail closed.
_FAILED: Final = "fail-closed()"


def _close_variables(declarations: Declarations) -> Declarations:
    """Make a declaration that reads ``var()`` or ``env()`` in a hiding property fail closed.

    The value of a variable depends on ancestors, case and rule order, so it is not modelled.
    """
    return [
        (name, _FAILED, important)
        if name in _VARIABLE_PROPERTIES and ("var(" in value or "env(" in value)
        else (name, value, important)
        for name, value, important in declarations
    ]


def evaluate(declarations: Declarations) -> Style:
    """Reduce declarations to a ``Style``; later declarations of a property win per importance."""
    declarations = _close_variables(declarations)
    direct = clipped = empty = False
    for name, value, _ in declarations:
        if _hides(name, value):
            direct = True
        elif name in ("overflow", "overflow-x", "overflow-y"):
            clipped = (
                clipped or value == _FAILED or any(word in _CLIPPING for word in value.split())
            )
        elif name in _SIZE_PROPERTIES:
            empty = empty or _empty_size(value)
        if name == "text-indent":  # indented out of a clipping box (positive, so not off-screen)
            empty = empty or any(_beyond(_length(token), 1) for token in _tokens(value))
    return Style(
        direct,
        clipped,
        empty,
        _props([d for d in declarations if not d[2]]),
        _props([d for d in declarations if d[2]]),
    )


# --- stylesheets -----------------------------------------------------------------------------


_SPECIFICITY: Final = {"t": 1, "c": 10, "tc": 11, "i": 100, "ti": 101}  # by selector kind
_Key = tuple[str, str]
# Per selector, the last effect on each inherited property and level: (rule position, value).
_Entries = dict[tuple[bool, str], tuple[int, Props]]


def _single_properties(props: Props) -> list[tuple[str, Props]]:
    """One ``Props`` per declared property, so each can carry the position of its last rule."""
    singles: list[tuple[str, Props]] = []
    if props.tiny is not None:
        singles.append(("tiny", Props(tiny=props.tiny)))
    if props.invisible is not None:
        singles.append(("invisible", Props(invisible=props.invisible)))
    if props.color is not None:
        singles.append(("color", Props(color=props.color)))
    if props.background is not None:
        singles.append(("background", Props(background=props.background)))
    if props.image is not None:
        singles.append(("image", Props(image=props.image)))
    if props.fill is not None:
        singles.append(("fill", Props(fill=props.fill)))
    return singles


class Sheet:
    """Top-level rules whose selector is exactly ``tag``, ``.class``, ``#id``, ``tag.class`` or
    ``tag#id``; every other selector is ignored, never reduced to a part of itself.

    Matching rules are applied in cascade order: specificity, then position in the sheets (all
    ``<style>`` elements in document order), never the order of the ``class`` attribute.
    """

    def __init__(self) -> None:
        self._flags: dict[_Key, Style] = {}
        self._entries: dict[_Key, _Entries] = {}
        self.count = 0  # rules seen: the position of the next one

    def add(self, key: _Key, style: Style, position: int) -> None:
        known = self._flags.get(key, Style())
        self._flags[key] = known.merge(Style(style.direct, style.clipped, style.empty))
        entries = self._entries.setdefault(key, {})
        for important, props in ((False, style.normal), (True, style.important)):
            for name, single in _single_properties(props):
                previous = entries.get((important, name))
                merged = single if previous is None else previous[1].merge(single)
                entries[(important, name)] = (position, merged)

    def update(self, other: Sheet) -> None:
        """Append the rules of a later ``<style>`` element."""
        for key, flags in other._flags.items():
            self._flags[key] = self._flags.get(key, Style()).merge(flags)
        for key, entries in other._entries.items():
            own = self._entries.setdefault(key, {})
            for slot, (position, props) in entries.items():
                previous = own.get(slot)
                merged = props if previous is None else previous[1].merge(props)
                own[slot] = (position + self.count, merged)
        self.count += other.count

    def style_for(self, tag: str, classes: list[str], ident: str | None) -> Style:
        """Merge the matching rules; classes and ids are lower-case, as the sheet is."""
        keys = [("t", tag)]
        keys += [("c", c) for c in classes]
        keys += [("tc", f"{tag}.{c}") for c in classes]
        if ident:
            keys += [("i", ident), ("ti", f"{tag}#{ident}")]
        flags = Style()
        applicable: list[tuple[int, int, bool, Props]] = []
        for key in dict.fromkeys(keys):
            if key in self._flags:
                flags = flags.merge(self._flags[key])
                for (important, _), (position, props) in self._entries[key].items():
                    applicable.append((_SPECIFICITY[key[0]], position, important, props))
        applicable.sort(key=lambda entry: entry[:2])
        normal = important_props = Props()
        for _, _, important, props in applicable:
            if important:
                important_props = important_props.merge(props)
            else:
                normal = normal.merge(props)
        return Style(flags.direct, flags.clipped, flags.empty, normal, important_props)


def _add_rule(sheet: Sheet, prelude: str, body: str) -> None:
    prelude = prelude.strip()
    if not prelude or prelude.startswith("@") or "{" in body:
        return
    declarations, _ = parse_declarations(body)
    style = evaluate(declarations)
    if style == Style():
        return
    position = sheet.count
    sheet.count += 1
    for raw in prelude.split(","):
        match = _SIMPLE_SELECTOR.fullmatch(normalize(raw))
        if match is None or not match.group():
            continue
        tag, kind, name = match.groups()
        if kind is None:
            sheet.add(("t", str(tag)), style, position)
        elif kind == "#":
            sheet.add(("ti", f"{tag}#{name}") if tag else ("i", name), style, position)
        elif tag:
            sheet.add(("tc", f"{tag}.{name}"), style, position)
        else:
            sheet.add(("c", name), style, position)


def parse_stylesheet(css: str) -> Sheet:
    """Read top-level rules; at-rules (with or without a block) and nested rules are skipped."""
    sheet = Sheet()
    text, _ = strip_comments(css)
    text = text.replace("<!--", " ").replace("-->", " ")
    parens = block = start = body_start = 0
    prelude = ""
    for match in _STRUCTURE.finditer(text):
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
                _add_rule(sheet, prelude, text[body_start : match.start()])
                start = match.end()
        elif sym == ";" and block == 0:
            start = match.end()
    return sheet


__all__ = [
    "Color",
    "ColorValue",
    "Declarations",
    "Flag",
    "Props",
    "Sheet",
    "Style",
    "alpha",
    "blend",
    "evaluate",
    "legacy_color",
    "normalize",
    "override",
    "parse_declarations",
    "parse_stylesheet",
    "preprocess",
    "strip_comments",
]
