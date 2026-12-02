"""Bytes to text: declared charset, then a guarded fallback chain (R§11, T-19)."""

from __future__ import annotations

import codecs
from dataclasses import dataclass
from typing import Final

from mailferret.limits import CHARSET_LABEL_CHARS, Limits

_DEFAULT_LIMITS: Final = Limits()
_UTF8: Final = "utf-8"
_CP1252: Final = "cp1252"
_LATIN1: Final = "iso8859-1"
_LATIN_FAMILY: Final = frozenset({"ascii", _LATIN1, _CP1252})
# Canonical Python names (``codecs.lookup(label).name``) of IANA-registered charsets that mail
# really uses. IANA names and aliases reach them through Python's alias table; any label whose
# codec is not listed, however it is spelt, is unusable (T-19: UTF-7 smuggles markup, and the
# non-text codecs transform instead of label).
ALLOWED_CODECS: Final = frozenset(
    {
        "utf-8",
        "ascii",
        "utf-16",
        "utf-16-be",
        "utf-16-le",
        "utf-32",
        "utf-32-be",
        "utf-32-le",
        *(f"iso8859-{n}" for n in (*range(1, 12), *range(13, 17))),
        *(f"cp125{n}" for n in range(9)),
        "koi8-r",
        "koi8-u",
        "tis-620",
        "cp874",
        "mac-roman",
        "cp437",
        "cp775",
        "cp850",
        "cp852",
        "cp855",
        "cp857",
        "cp858",
        *(f"cp86{n}" for n in range(7)),
        "cp869",
        "gb2312",
        "gbk",
        "gb18030",
        "big5",
        "big5hkscs",
        "euc_jp",
        "shift_jis",
        "cp932",
        "iso2022_jp",
        "iso2022_jp_2",
        "euc_kr",
        "cp949",
        "iso2022_kr",
    }
)


@dataclass(frozen=True, slots=True)
class DecodedText:
    text: str
    charset: str
    fallback: bool
    truncated: bool


def resolve_charset(label: str | bytes | None) -> str | None:
    """Return the Python codec name for a declared charset, or ``None`` if unusable."""
    if label is None:
        return None
    try:
        text = label.decode("ascii") if isinstance(label, bytes) else label
        text = text.strip().strip("\"'").strip()
        if not text or len(text) > CHARSET_LABEL_CHARS or not text.isascii():
            return None
        name = codecs.lookup(text).name
        if name not in ALLOWED_CODECS:
            return None
    except Exception:  # CPython codecs can raise outside the documented errors
        return None
    return name


def _attempt(data: bytes, codec: str, errors: str, *, final: bool) -> tuple[str, bool] | None:
    """The text and whether a UTF-8 tail was held back unread, or ``None`` if it cannot decode."""
    try:
        decoder = codecs.getincrementaldecoder(codec)(errors=errors)
        text = decoder.decode(data, final=final)
        return text, codec == _UTF8 and not final and bool(decoder.getstate()[0])
    except Exception:  # CPython codecs can raise outside the documented errors
        return None


def decode_text(
    data: bytes,
    charset: str | bytes | None = None,
    *,
    partial: bool = False,
    limits: Limits = _DEFAULT_LIMITS,
) -> DecodedText:
    """Decode ``data`` to text; never raises and never trusts the label.

    ``partial`` marks data cut at an arbitrary byte (a partial fetch): an incomplete
    trailing sequence is dropped, not read as a mislabel. Input over ``max_part_bytes``
    (L-02) is cut and counts as partial.
    """
    truncated = len(data) > limits.max_part_bytes
    if truncated:
        data = data[: limits.max_part_bytes]
    final = not (partial or truncated)

    declared = resolve_charset(charset)
    if declared is None or declared in _LATIN_FAMILY:
        order = [_UTF8, _CP1252, _LATIN1]
    elif declared == _UTF8:
        order = [_UTF8]
    else:
        order = [declared, _UTF8]

    for codec in order:
        attempt = _attempt(data, codec, "strict", final=final)
        if attempt is None:
            continue
        text, held_back = attempt
        # A held-back tail after pure ASCII is no sign of UTF-8: a Latin label reads it as a
        # byte; with no label it stays dropped, but flagged; a UTF-8 label vouches for it.
        unproven = held_back and text.isascii()
        if unproven and declared in _LATIN_FAMILY:
            continue
        unproven = unproven and declared is None
        same_family = codec in _LATIN_FAMILY and declared in _LATIN_FAMILY
        fallback = (
            bool(charset) and codec != declared and not same_family and not data.isascii()
        ) or unproven
        return DecodedText(text, codec, fallback, truncated)

    codec = _UTF8 if declared is None or declared in _LATIN_FAMILY else declared
    attempt = _attempt(data, codec, "replace", final=final)
    if attempt is None:
        codec = _UTF8
        attempt = _attempt(data, _UTF8, "replace", final=final)
    return DecodedText(attempt[0] if attempt else "", codec, True, truncated)
