"""Removal of characters that hide or reorder displayed text (T-04, T-21)."""

from __future__ import annotations

import functools
import re
import unicodedata
from typing import Final

# Not Cf, but blank when rendered: grapheme joiner, Hangul and Khmer fillers, the Braille blank,
# the object replacement character, and the supplementary variation selectors (a covert
# 256-symbol channel).
_BLANKS: Final = dict.fromkeys(
    [0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2800, 0x3164, 0xFFA0, 0xFFFC]
)
_BLANKS.update(dict.fromkeys(range(0xE0100, 0xE01F0)))
_VS16: Final = chr(0xFE0F)
_SELECTORS: Final = re.compile(f"[{chr(0xFE00)}-{_VS16}]+")


def strip_format(text: str) -> tuple[str, bool]:
    """Remove Cf characters (bidi controls, zero-width, BOM, tags); report whether any went."""
    if text.isascii():
        return text, False
    kept = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return kept, len(kept) != len(text)


# Emoji bases that are not symbols (``S*``), and what a keycap sequence starts with.
_EMOJI_BASES: Final = frozenset("\u203c\u2049\u2139\u3030\u303d")
_KEYCAP_BASES: Final = frozenset("0123456789#*")
_KEYCAP: Final = chr(0x20E3)


def _selector_run(match: re.Match[str]) -> str:
    """Keep one emoji presentation selector after a symbol or keycap base; drop any other run."""
    text, start = match.string, match.start()
    if match.group() != _VS16 or start == 0:
        return ""
    before = text[start - 1]
    keycap = before in _KEYCAP_BASES and text[match.end() : match.end() + 1] == _KEYCAP
    symbol = not before.isascii() and (
        unicodedata.category(before).startswith("S") or before in _EMOJI_BASES
    )
    return _VS16 if keycap or symbol else ""


_LAST_CODE_POINT: Final = 0x10FFFF
_UNRENDERED: Final = frozenset({"Cc", "Cf", "Cn", "Cs", "Co", "Mn", "Me"})
_DEFAULT_IGNORABLE: Final = (
    range(0x180B, 0x1810),
    range(0x2060, 0x2070),
    range(0xFE00, 0xFE10),
    range(0xFFF0, 0xFFF9),
    range(0xE0000, 0xE1000),
)


def _unrendered(char: str) -> bool:
    code = ord(char)
    return (
        unicodedata.category(char) in _UNRENDERED
        or code in _BLANKS
        or any(code in r for r in _DEFAULT_IGNORABLE)
    )


def is_ignorable(char: str) -> bool:
    """Whether ``char`` shows nothing, or only marks, once decomposed (NFKD): the superset used to
    judge whether text still reads as a delimiter. Fails closed: unassigned, private-use and
    surrogate code points count."""
    return _unrendered(char) or (
        not char.isascii() and all(map(_unrendered, unicodedata.normalize("NFKD", char)))
    )


@functools.cache
def ignorable_class() -> str:
    """The body of a regex character class (no brackets) matching exactly ``is_ignorable``; built
    once, on first use, so matching a gap is a C-speed scan."""
    ranges: list[str] = []
    start = -1
    for code in range(_LAST_CODE_POINT + 2):
        hit = code <= _LAST_CODE_POINT and is_ignorable(chr(code))
        if hit and start < 0:
            start = code
        elif not hit and start >= 0:
            ranges.append(rf"\U{start:08x}-\U{code - 1:08x}")
            start = -1
    return "".join(ranges)


def strip_invisible(text: str) -> tuple[str, bool]:
    """Remove Cf characters, blank fillers and stray variation selectors; report any change."""
    if text.isascii():
        return text, False
    kept, _ = strip_format(text)
    kept = _SELECTORS.sub(_selector_run, kept.translate(_BLANKS))
    return kept, kept != text


# C0 and C1 controls other than tab, LF and CR (as headers._CONTROLS), plus noncharacters.
_CONTROLS: Final = dict.fromkeys(
    [0x00, *range(0x01, 0x09), 0x0B, 0x0C, *range(0x0E, 0x20), *range(0x7F, 0xA0), 0xFFFE, 0xFFFF],
    " ",
)


def clean_text(text: str) -> tuple[str, bool]:
    """Replace control characters, then strip Cf and invisibles; report any change.

    The one cleaner for body and attachment text.
    """
    spaced = text.translate(_CONTROLS)
    kept, removed = strip_invisible(spaced)
    return kept, removed or spaced != text
