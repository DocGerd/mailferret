"""Mixed-script and ASCII look-alike detection after UTS #39 (A§2.6, T-XX2).

A note only: the result never changes matching or trust. The tables are generated from the
Unicode data files by ``scripts/gen_confusables.py`` (``uts39_data``); nothing is read at run
time. The scan covers an alias already cut to `L-04` characters.
"""

from __future__ import annotations

from typing import Final

from mailferret.aliases import uts39_data as data
from mailferret.aliases.idn import to_unicode

_COMMON: Final = frozenset({data.SCRIPTS.index("Zyyy"), data.SCRIPTS.index("Zinh")})
_CODE: Final = {name: i for i, name in enumerate(data.SCRIPTS)}
# UTS #39 §5.1 augmented script sets: Han, Hiragana, Katakana, Hangul and Bopomofo combine in the
# writing systems of Japanese, Korean and Chinese.
_HAN: Final = _CODE["Hani"]
_JPAN, _KORE, _HANB = -1, -2, -3
_AUGMENT: Final = {
    _HAN: (_JPAN, _KORE, _HANB),
    _CODE["Hira"]: (_JPAN,),
    _CODE["Kana"]: (_JPAN,),
    _CODE["Hang"]: (_KORE,),
    _CODE["Bopo"]: (_HANB,),
}
_SCRIPT_STARTS: Final = [row[0] for row in data.SCRIPT_RANGES]
_EXTENSION_STARTS: Final = [row[0] for row in data.EXTENSION_RANGES]
_CONFUSABLE_CODES: Final = frozenset(code for code, _ in data.CONFUSABLES)
_UNKNOWN: Final = len(data.SCRIPTS)


def _bisect_right(values: list[int], target: int) -> int:
    low, high = 0, len(values)
    while low < high:
        middle = (low + high) // 2
        if target < values[middle]:
            high = middle
        else:
            low = middle + 1
    return low


def _lookup(starts: list[int], rows: tuple[tuple[int, int, int], ...], code: int) -> int | None:
    at = _bisect_right(starts, code) - 1
    if at >= 0 and rows[at][0] <= code <= rows[at][1]:
        return rows[at][2]
    return None


def _script_set(char: str) -> frozenset[int] | None:
    """Script_Extensions of ``char`` with the augmentation; ``None`` for Common and Inherited."""
    code = ord(char)
    extension = _lookup(_EXTENSION_STARTS, data.EXTENSION_RANGES, code)
    if extension is not None:
        scripts = set(data.EXTENSION_SETS[extension])
    else:
        script = _lookup(_SCRIPT_STARTS, data.SCRIPT_RANGES, code)
        scripts = {_UNKNOWN if script is None else script}
    if scripts <= _COMMON:
        return None
    scripts -= _COMMON
    extra = {added for s in scripts for added in _AUGMENT.get(s, ())}
    return frozenset(scripts | extra)


def mixed_script(text: str) -> bool:
    """Whether the characters share no script (UTS #39 §5.2); Common and Inherited fit any."""
    common: frozenset[int] | None = None
    for char in text:
        found = _script_set(char)
        if found is None:
            continue
        common = found if common is None else common & found
        if not common:
            return True
    return False


def ascii_lookalike(text: str) -> bool:
    """Whether a non-ASCII character has an ASCII prototype in the confusables table."""
    return any(ord(c) in _CONFUSABLE_CODES for c in text if not c.isascii())


def is_confusable(local: str, domain: str) -> bool:
    """Mixed scripts within the local part or a domain label, or an ASCII look-alike anywhere."""
    if local.isascii() and domain.isascii() and "xn--" not in domain:
        return False
    labels = to_unicode(domain).split(".")
    return (
        mixed_script(local)
        or any(mixed_script(label) for label in labels)
        or ascii_lookalike(local)
        or any(ascii_lookalike(label) for label in labels)
    )
