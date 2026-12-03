"""Bijective IDN label conversion by punycode alone: no mapping, no nameprep (A§2.6).

A label converts only when the result converts back to exactly the input. Anything else
stays as written, so a conversion never widens what a domain matches.
"""

from __future__ import annotations

import unicodedata
from typing import Final

UNPRINTABLE_CATEGORIES: Final = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_ACE: Final = "xn--"
# RFC 1035 label maximum: a protocol constant, not a policy limit.
DNS_LABEL_MAX: Final = 63
_DOT_EQUIVALENTS: Final = frozenset(map(chr, (0x3002, 0xFF0E, 0xFF61)))


def _clean_unicode(label: str) -> bool:
    return (
        not label.isascii()
        and unicodedata.is_normalized("NFC", label)
        and label.lower() == label
        and not any(
            c.isspace()
            or c in _DOT_EQUIVALENTS
            or unicodedata.category(c) in UNPRINTABLE_CATEGORIES
            for c in label
        )
    )


def _label_to_ascii(label: str) -> str:
    if label.isascii() or len(label) > DNS_LABEL_MAX or not _clean_unicode(label):
        return label
    try:
        payload = label.encode("punycode").decode("ascii")
    except (UnicodeError, ValueError):
        return label
    encoded = _ACE + payload
    return encoded if len(encoded) <= DNS_LABEL_MAX else label


def _label_to_unicode(label: str) -> str:
    if not label.startswith(_ACE) or not label.isascii():
        return label
    payload = label[len(_ACE) :]
    if not payload or len(label) > DNS_LABEL_MAX:
        return label
    try:
        decoded = payload.encode("ascii").decode("punycode")
        if not _clean_unicode(decoded) or decoded.encode("punycode").decode("ascii") != payload:
            return label
    except (UnicodeError, ValueError):
        return label
    return decoded


def to_ascii(domain: str) -> str:
    """The domain with each convertible U-label as its A-label; other labels as written."""
    return ".".join(_label_to_ascii(label) for label in domain.split("."))


def to_unicode(domain: str) -> str:
    """The domain with each round-tripping A-label as its U-label; other labels as written."""
    return ".".join(_label_to_unicode(label) for label in domain.split("."))


def lower_adds_ascii(text: str) -> bool:
    """Whether ``lower()`` gives a non-ASCII character ASCII (U+212A KELVIN SIGN, U+0130)."""
    return any(x.isascii() for c in text if not c.isascii() for x in c.lower())
