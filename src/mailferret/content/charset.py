"""Bytes to text: declared charset, then a guarded fallback chain (R§11, T-19)."""

from __future__ import annotations

import codecs
import re
from dataclasses import dataclass
from typing import Final

from mailferret.limits import CHARSET_LABEL_CHARS, Limits

_DEFAULT_LIMITS: Final = Limits()
_SEPARATORS: Final = re.compile(r"[_ -]+")
_UTF8: Final = "utf-8"
_CP1252: Final = "cp1252"
_LATIN1: Final = "iso8859-1"
_LATIN_FAMILY: Final = frozenset({_LATIN1, _CP1252})
# Canonical Python names a label may resolve to: IANA-registered charsets that mail really uses.
# A label is never looked up in Python's codec registry (its alias tables differ by version);
# LABELS is the only way in, and anything unlisted is unusable (T-19: UTF-7 smuggles markup, and
# the non-text codecs transform instead of label).
ALLOWED_CODECS: Final = frozenset(
    {
        "utf-8",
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
        "gbk",
        "gb18030",
        "big5",
        "big5hkscs",
        "euc_jp",
        "cp932",
        "iso2022_jp",
        "iso2022_jp_2",
        "cp949",
        "iso2022_kr",
    }
)

# Label (see normalise_label) to codec: WHATWG Encoding Standard labels plus IANA names. A label is
# remapped to a different Python codec only where that decodes everything the labelled codec did
# (latin1/ascii as cp1252, euc-kr as cp949, shift_jis as cp932, gb2312 as gbk); iso-8859-9,
# iso-8859-11, tis-620 and big5 keep their own codecs, whose WHATWG successors have holes or other
# mappings. `utf-16`/`utf-32` stay BOM-aware (RFC 2781); UCS-2-style labels are absent. The entries
# after `# observed` are in neither standard but occur in real mail.
LABELS: Final[dict[str, str]] = {
    "big5": "big5",
    "cn-big5": "big5",
    "csbig5": "big5",
    "x-x-big5": "big5",
    "big5-hkscs": "big5hkscs",
    "csbig5hkscs": "big5hkscs",
    "cp1250": "cp1250",
    "cswindows1250": "cp1250",
    "windows-1250": "cp1250",
    "x-cp1250": "cp1250",
    "cp1251": "cp1251",
    "cswindows1251": "cp1251",
    "windows-1251": "cp1251",
    "x-cp1251": "cp1251",
    "ansi-x3.4-1968": "cp1252",
    "ansi-x3.4-1986": "cp1252",
    "ascii": "cp1252",
    "cp1252": "cp1252",
    "cp367": "cp1252",
    "cp819": "cp1252",
    "csascii": "cp1252",
    "csisolatin1": "cp1252",
    "cswindows1252": "cp1252",
    "ibm367": "cp1252",
    "ibm819": "cp1252",
    "iso-646.irv:1991": "cp1252",
    "iso-8859-1": "cp1252",
    "iso-8859-1:1987": "cp1252",
    "iso-ir-100": "cp1252",
    "iso-ir-6": "cp1252",
    "iso646-us": "cp1252",
    "iso8859-1": "cp1252",
    "iso88591": "cp1252",
    "l1": "cp1252",
    "latin1": "cp1252",
    "us": "cp1252",
    "us-ascii": "cp1252",
    "windows-1252": "cp1252",
    "x-cp1252": "cp1252",
    "cp1253": "cp1253",
    "cswindows1253": "cp1253",
    "windows-1253": "cp1253",
    "x-cp1253": "cp1253",
    "cp1254": "cp1254",
    "cswindows1254": "cp1254",
    "windows-1254": "cp1254",
    "x-cp1254": "cp1254",
    "cp1255": "cp1255",
    "cswindows1255": "cp1255",
    "windows-1255": "cp1255",
    "x-cp1255": "cp1255",
    "cp1256": "cp1256",
    "cswindows1256": "cp1256",
    "windows-1256": "cp1256",
    "x-cp1256": "cp1256",
    "cp1257": "cp1257",
    "cswindows1257": "cp1257",
    "windows-1257": "cp1257",
    "x-cp1257": "cp1257",
    "cp1258": "cp1258",
    "cswindows1258": "cp1258",
    "windows-1258": "cp1258",
    "x-cp1258": "cp1258",
    "437": "cp437",
    "cp437": "cp437",
    "cspc8codepage437": "cp437",
    "ibm437": "cp437",
    "cp775": "cp775",
    "cspc775baltic": "cp775",
    "ibm775": "cp775",
    "850": "cp850",
    "cp850": "cp850",
    "cspc850multilingual": "cp850",
    "ibm850": "cp850",
    "852": "cp852",
    "cp852": "cp852",
    "cspcp852": "cp852",
    "ibm852": "cp852",
    "855": "cp855",
    "cp855": "cp855",
    "csibm855": "cp855",
    "ibm855": "cp855",
    "857": "cp857",
    "cp857": "cp857",
    "csibm857": "cp857",
    "ibm857": "cp857",
    "ccsid00858": "cp858",
    "cp00858": "cp858",
    "csibm00858": "cp858",
    "ibm00858": "cp858",
    "pc-multilingual-850+euro": "cp858",
    "860": "cp860",
    "cp860": "cp860",
    "csibm860": "cp860",
    "ibm860": "cp860",
    "861": "cp861",
    "cp-is": "cp861",
    "cp861": "cp861",
    "csibm861": "cp861",
    "ibm861": "cp861",
    "862": "cp862",
    "cp862": "cp862",
    "cspc862latinhebrew": "cp862",
    "ibm862": "cp862",
    "863": "cp863",
    "cp863": "cp863",
    "csibm863": "cp863",
    "ibm863": "cp863",
    "cp864": "cp864",
    "csibm864": "cp864",
    "ibm864": "cp864",
    "865": "cp865",
    "cp865": "cp865",
    "csibm865": "cp865",
    "ibm865": "cp865",
    "866": "cp866",
    "cp866": "cp866",
    "csibm866": "cp866",
    "ibm866": "cp866",
    "869": "cp869",
    "cp-gr": "cp869",
    "cp869": "cp869",
    "csibm869": "cp869",
    "ibm869": "cp869",
    "cswindows874": "cp874",
    "dos-874": "cp874",
    "windows-874": "cp874",
    "csshiftjis": "cp932",
    "cswindows31j": "cp932",
    "ms-kanji": "cp932",
    "ms932": "cp932",
    "shift-jis": "cp932",
    "sjis": "cp932",
    "windows-31j": "cp932",
    "x-sjis": "cp932",
    "cseuckr": "cp949",
    "csksc56011987": "cp949",
    "euc-kr": "cp949",
    "iso-ir-149": "cp949",
    "korean": "cp949",
    "ks-c-5601-1987": "cp949",
    "ks-c-5601-1989": "cp949",
    "ksc-5601": "cp949",
    "ksc5601": "cp949",
    "windows-949": "cp949",
    "cseucpkdfmtjapanese": "euc_jp",
    "euc-jp": "euc_jp",
    "x-euc-jp": "euc_jp",
    "csgb18030": "gb18030",
    "gb18030": "gb18030",
    "chinese": "gbk",
    "cp936": "gbk",
    "csgb2312": "gbk",
    "csgbk": "gbk",
    "csiso58gb231280": "gbk",
    "gb-2312": "gbk",
    "gb-2312-80": "gbk",
    "gb2312": "gbk",
    "gbk": "gbk",
    "iso-ir-58": "gbk",
    "ms936": "gbk",
    "windows-936": "gbk",
    "x-gbk": "gbk",
    "csiso2022jp": "iso2022_jp",
    "iso-2022-jp": "iso2022_jp",
    "csiso2022jp2": "iso2022_jp_2",
    "iso-2022-jp-2": "iso2022_jp_2",
    "csiso2022kr": "iso2022_kr",
    "iso-2022-kr": "iso2022_kr",
    "csisolatin6": "iso8859-10",
    "iso-8859-10": "iso8859-10",
    "iso-8859-10:1992": "iso8859-10",
    "iso-ir-157": "iso8859-10",
    "iso8859-10": "iso8859-10",
    "iso885910": "iso8859-10",
    "l6": "iso8859-10",
    "latin6": "iso8859-10",
    "iso-8859-11": "iso8859-11",
    "iso8859-11": "iso8859-11",
    "iso885911": "iso8859-11",
    "csiso885913": "iso8859-13",
    "iso-8859-13": "iso8859-13",
    "iso8859-13": "iso8859-13",
    "iso885913": "iso8859-13",
    "csiso885914": "iso8859-14",
    "iso-8859-14": "iso8859-14",
    "iso-8859-14:1998": "iso8859-14",
    "iso-celtic": "iso8859-14",
    "iso-ir-199": "iso8859-14",
    "iso8859-14": "iso8859-14",
    "iso885914": "iso8859-14",
    "l8": "iso8859-14",
    "latin8": "iso8859-14",
    "csiso885915": "iso8859-15",
    "csisolatin9": "iso8859-15",
    "iso-8859-15": "iso8859-15",
    "iso8859-15": "iso8859-15",
    "iso885915": "iso8859-15",
    "l9": "iso8859-15",
    "latin-9": "iso8859-15",
    "csiso885916": "iso8859-16",
    "iso-8859-16": "iso8859-16",
    "iso-8859-16:2001": "iso8859-16",
    "iso-ir-226": "iso8859-16",
    "l10": "iso8859-16",
    "latin10": "iso8859-16",
    "csisolatin2": "iso8859-2",
    "iso-8859-2": "iso8859-2",
    "iso-8859-2:1987": "iso8859-2",
    "iso-ir-101": "iso8859-2",
    "iso8859-2": "iso8859-2",
    "iso88592": "iso8859-2",
    "l2": "iso8859-2",
    "latin2": "iso8859-2",
    "csisolatin3": "iso8859-3",
    "iso-8859-3": "iso8859-3",
    "iso-8859-3:1988": "iso8859-3",
    "iso-ir-109": "iso8859-3",
    "iso8859-3": "iso8859-3",
    "iso88593": "iso8859-3",
    "l3": "iso8859-3",
    "latin3": "iso8859-3",
    "csisolatin4": "iso8859-4",
    "iso-8859-4": "iso8859-4",
    "iso-8859-4:1988": "iso8859-4",
    "iso-ir-110": "iso8859-4",
    "iso8859-4": "iso8859-4",
    "iso88594": "iso8859-4",
    "l4": "iso8859-4",
    "latin4": "iso8859-4",
    "csisolatincyrillic": "iso8859-5",
    "cyrillic": "iso8859-5",
    "iso-8859-5": "iso8859-5",
    "iso-8859-5:1988": "iso8859-5",
    "iso-ir-144": "iso8859-5",
    "iso8859-5": "iso8859-5",
    "iso88595": "iso8859-5",
    "arabic": "iso8859-6",
    "asmo-708": "iso8859-6",
    "csiso88596e": "iso8859-6",
    "csiso88596i": "iso8859-6",
    "csisolatinarabic": "iso8859-6",
    "ecma-114": "iso8859-6",
    "iso-8859-6": "iso8859-6",
    "iso-8859-6-e": "iso8859-6",
    "iso-8859-6-i": "iso8859-6",
    "iso-8859-6:1987": "iso8859-6",
    "iso-ir-127": "iso8859-6",
    "iso8859-6": "iso8859-6",
    "iso88596": "iso8859-6",
    "csisolatingreek": "iso8859-7",
    "ecma-118": "iso8859-7",
    "elot-928": "iso8859-7",
    "greek": "iso8859-7",
    "greek8": "iso8859-7",
    "iso-8859-7": "iso8859-7",
    "iso-8859-7:1987": "iso8859-7",
    "iso-ir-126": "iso8859-7",
    "iso8859-7": "iso8859-7",
    "iso88597": "iso8859-7",
    "sun-eu-greek": "iso8859-7",
    "csiso88598e": "iso8859-8",
    "csiso88598i": "iso8859-8",
    "csisolatinhebrew": "iso8859-8",
    "hebrew": "iso8859-8",
    "iso-8859-8": "iso8859-8",
    "iso-8859-8-e": "iso8859-8",
    "iso-8859-8-i": "iso8859-8",
    "iso-8859-8:1988": "iso8859-8",
    "iso-ir-138": "iso8859-8",
    "iso8859-8": "iso8859-8",
    "iso88598": "iso8859-8",
    "logical": "iso8859-8",
    "visual": "iso8859-8",
    "csisolatin5": "iso8859-9",
    "iso-8859-9": "iso8859-9",
    "iso-8859-9:1989": "iso8859-9",
    "iso-ir-148": "iso8859-9",
    "iso8859-9": "iso8859-9",
    "iso88599": "iso8859-9",
    "l5": "iso8859-9",
    "latin5": "iso8859-9",
    "cskoi8r": "koi8-r",
    "koi": "koi8-r",
    "koi8": "koi8-r",
    "koi8-r": "koi8-r",
    "cskoi8u": "koi8-u",
    "koi8-ru": "koi8-u",
    "koi8-u": "koi8-u",
    "csmacintosh": "mac-roman",
    "mac": "mac-roman",
    "macintosh": "mac-roman",
    "x-mac-roman": "mac-roman",
    "cstis620": "tis-620",
    "tis-620": "tis-620",
    "csutf16": "utf-16",
    "utf-16": "utf-16",
    "csutf16be": "utf-16-be",
    "utf-16be": "utf-16-be",
    "csutf16le": "utf-16-le",
    "utf-16le": "utf-16-le",
    "csutf32": "utf-32",
    "utf-32": "utf-32",
    "csutf32be": "utf-32-be",
    "utf-32be": "utf-32-be",
    "csutf32le": "utf-32-le",
    "utf-32le": "utf-32-le",
    "csutf8": "utf-8",
    "unicode-1-1-utf-8": "utf-8",
    "unicode11utf8": "utf-8",
    "unicode20utf8": "utf-8",
    "utf-8": "utf-8",
    "utf8": "utf-8",
    "x-unicode20utf8": "utf-8",
    # observed
    "big5hkscs": "big5hkscs",
    "1250": "cp1250",
    "windows1250": "cp1250",
    "1251": "cp1251",
    "windows1251": "cp1251",
    "1252": "cp1252",
    "iso646.irv:1991": "cp1252",
    "iso88591:1987": "cp1252",
    "isoir100": "cp1252",
    "isoir6": "cp1252",
    "latin-1": "cp1252",
    "windows1252": "cp1252",
    "1253": "cp1253",
    "windows1253": "cp1253",
    "1254": "cp1254",
    "windows1254": "cp1254",
    "1255": "cp1255",
    "windows1255": "cp1255",
    "1256": "cp1256",
    "windows1256": "cp1256",
    "1257": "cp1257",
    "windows1257": "cp1257",
    "1258": "cp1258",
    "windows1258": "cp1258",
    "cp858": "cp858",
    "ibm858": "cp858",
    "874": "cp874",
    "cp874": "cp874",
    "ms874": "cp874",
    "windows874": "cp874",
    "932": "cp932",
    "cp932": "cp932",
    "mskanji": "cp932",
    "s-jis": "cp932",
    "shiftjis": "cp932",
    "windows31j": "cp932",
    "949": "cp949",
    "cp949": "cp949",
    "euckr": "cp949",
    "isoir149": "cp949",
    "ks-c-5601": "cp949",
    "ks-x-1001": "cp949",
    "ksx1001": "cp949",
    "ms949": "cp949",
    "uhc": "cp949",
    "windows949": "cp949",
    "eucjp": "euc_jp",
    "extended-unix-code-packed-format-for-japanese": "euc_jp",
    "u-jis": "euc_jp",
    "ujis": "euc_jp",
    "936": "gbk",
    "isoir58": "gbk",
    "windows936": "gbk",
    "iso2022-jp": "iso2022_jp",
    "iso2022jp": "iso2022_jp",
    "iso2022-jp-2": "iso2022_jp_2",
    "iso2022jp2": "iso2022_jp_2",
    "iso2022-kr": "iso2022_kr",
    "iso2022kr": "iso2022_kr",
    "iso885910:1992": "iso8859-10",
    "isoir157": "iso8859-10",
    "latin-6": "iso8859-10",
    "l7": "iso8859-13",
    "latin7": "iso8859-13",
    "iso885914:1998": "iso8859-14",
    "isoceltic": "iso8859-14",
    "isoir199": "iso8859-14",
    "latin9": "iso8859-15",
    "iso8859-16": "iso8859-16",
    "iso885916": "iso8859-16",
    "iso885916:2001": "iso8859-16",
    "isoir226": "iso8859-16",
    "iso88592:1987": "iso8859-2",
    "isoir101": "iso8859-2",
    "latin-2": "iso8859-2",
    "iso88593:1988": "iso8859-3",
    "isoir109": "iso8859-3",
    "latin-3": "iso8859-3",
    "iso88594:1988": "iso8859-4",
    "isoir110": "iso8859-4",
    "latin-4": "iso8859-4",
    "iso88595:1988": "iso8859-5",
    "isoir144": "iso8859-5",
    "iso88596:1987": "iso8859-6",
    "iso88596e": "iso8859-6",
    "iso88596i": "iso8859-6",
    "isoir127": "iso8859-6",
    "iso88597:1987": "iso8859-7",
    "isoir126": "iso8859-7",
    "iso88598:1988": "iso8859-8",
    "iso88598e": "iso8859-8",
    "iso88598i": "iso8859-8",
    "isoir138": "iso8859-8",
    "iso88599:1989": "iso8859-9",
    "isoir148": "iso8859-9",
    "latin-5": "iso8859-9",
    "mac-roman": "mac-roman",
    "macroman": "mac-roman",
    "iso-ir-166": "tis-620",
    "tis620": "tis-620",
    "utf16": "utf-16",
    "utf-16-be": "utf-16-be",
    "utf16be": "utf-16-be",
    "utf-16-le": "utf-16-le",
    "utf16le": "utf-16-le",
    "utf32": "utf-32",
    "utf-32-be": "utf-32-be",
    "utf32be": "utf-32-be",
    "utf-32-le": "utf-32-le",
    "utf32le": "utf-32-le",
    "cp65001": "utf-8",
    "u8": "utf-8",
    "utf": "utf-8",
}


@dataclass(frozen=True, slots=True)
class DecodedText:
    text: str
    charset: str
    fallback: bool
    truncated: bool


def normalise_label(text: str) -> str:
    return _SEPARATORS.sub("-", text.lower())


def resolve_charset(label: str | bytes | None) -> str | None:
    """Return the Python codec name for a declared charset, or ``None`` if unusable."""
    if label is None:
        return None
    try:
        text = label.decode("ascii") if isinstance(label, bytes) else label
        text = text.strip().strip("\"'").strip()
        if not text or len(text) > CHARSET_LABEL_CHARS or not text.isascii():
            return None
    except Exception:  # a non-ASCII or undecodable label
        return None
    return LABELS.get(normalise_label(text))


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
