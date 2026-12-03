"""Resolve the recipient alias from header values in the account's priority (R§5, A§2.6).

Header values are untrusted. Addresses go through ``content.headers.format_address`` field
by field; an address it had to rewrite, strip or cut is skipped, never repaired into a match.
Each alias carries a ``trust`` label, decided by header position alone (A§2.6, T-XX1).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from email.utils import getaddresses
from typing import Final, Literal

from mailferret.aliases.confusables import is_confusable
from mailferret.aliases.idn import lower_adds_ascii, to_ascii
from mailferret.aliases.received import received_by, received_for
from mailferret.aliases.rules import AliasRules
from mailferret.content.headers import format_address
from mailferret.limits import MAX_RECEIVED, Limits

Trust = Literal["trusted", "claimed"]
HeaderValue = str | bytes
# Field name and value in message order, newest first: only this form can earn ``trusted``.
OrderedHeaders = Sequence[tuple[str, HeaderValue]]
HeaderInput = Mapping[str, Sequence[HeaderValue]] | OrderedHeaders

_DEFAULT_LIMITS: Final = Limits()


@dataclass(frozen=True, slots=True)
class Alias:
    address: str
    local: str
    domain: str
    base: str
    tag: str | None
    header: str
    trust: Trust = "claimed"
    confusable: bool = False


def weaker(a: Trust, b: Trust) -> Trust:
    return "trusted" if a == b == "trusted" else "claimed"


@dataclass(frozen=True, slots=True)
class Resolution:
    """The alias, if any, and whether an input bound hid part of the headers read.

    ``conflict``: a trusted and a claimed alias differ. ``received_cut``: no alias was found and
    `L-90` dropped older ``Received`` fields that could have held one.
    """

    alias: Alias | None
    truncated: bool = False
    conflict: bool = False
    received_cut: bool = False


@dataclass(frozen=True, slots=True)
class _Parts:
    name: None
    route: None
    mailbox: str
    host: str


def _text(value: str | bytes, limits: Limits) -> tuple[str, bool]:
    cut = len(value) > limits.max_header_bytes
    if isinstance(value, bytes):
        text = value[: limits.max_header_bytes].decode("utf-8", errors="replace")
    else:
        text = value[: limits.max_header_bytes]
    if len(text) > limits.max_header_value_chars:
        return text[: limits.max_header_value_chars], True
    return text, cut


def _split_top_level(text: str) -> list[str]:
    """Split on commas outside quoted strings, comments and angle brackets (linear)."""
    pieces: list[str] = []
    start = 0
    quoted = False
    angle = False
    depth = 0
    escaped = False
    for index, char in enumerate(text):
        if escaped:
            escaped = False
        elif char == "\\" and (quoted or depth):
            escaped = True
        elif quoted:
            quoted = char != '"'
        elif char == '"' and depth == 0:
            quoted = True
        elif char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        elif depth:
            continue
        elif char == "<":
            angle = True
        elif char == ">":
            angle = False
        elif char == "," and not angle:
            pieces.append(text[start:index])
            start = index + 1
    pieces.append(text[start:])
    return pieces


def _parse_value(text: str, cut: bool) -> list[str]:
    """Raw addresses of one value; a malformed fragment costs only itself.

    Strict ``getaddresses`` returns empty entries for a bad fragment, sometimes for the whole
    value, so the value is then re-parsed piece by piece. The last address of a cut value may
    be incomplete and is dropped.
    """
    pairs = getaddresses([text])
    if any(not addr for _, addr in pairs):
        pairs = [pair for piece in _split_top_level(text) for pair in getaddresses([piece])]
    found = [addr for _, addr in pairs if addr]
    return found[:-1] if cut else found


def _clean(raw: str, limits: Limits) -> str | None:
    local, sep, host = raw.rpartition("@")
    if not sep or not unicodedata.is_normalized("NFC", local):
        return None
    formatted = format_address(_Parts(None, None, local, host), limits)
    if formatted is None or formatted.stripped or formatted.truncated or "?" in formatted.address:
        return None
    if lower_adds_ascii(formatted.address):
        return None
    return formatted.address.lower()


def _header_addresses(
    items: Sequence[tuple[int, HeaderValue]], limits: Limits
) -> tuple[list[tuple[int, str]], bool]:
    """Cleaned addresses with the index of the field each came from."""
    truncated = len(items) > limits.max_header_values
    out: list[tuple[int, str]] = []
    seen = 0
    for index, value in items[: limits.max_header_values]:
        text, cut = _text(value, limits)
        truncated = truncated or cut
        for raw in _parse_value(text, cut):
            if seen >= limits.max_header_addresses:
                return out, True
            seen += 1
            address = _clean(raw, limits)
            if address is not None:
                out.append((index, address))
    return out, truncated


def _qualify(
    address: str, header: str, rules: AliasRules, trust: Trust = "claimed"
) -> Alias | None:
    local, _, domain = address.rpartition("@")
    if not local or not domain:
        return None
    base, tag = local, None
    separator = rules.plus_separator
    if separator is not None:
        head, sep, rest = local.partition(separator)
        if sep and head and rest:
            base, tag = head, rest
    if rules.domains:
        if to_ascii(domain) not in rules.canonical_domains:
            return None
    elif tag is None:
        return None
    return Alias(address, local, domain, base, tag, header, trust)


def _fields(headers: HeaderInput) -> tuple[list[tuple[str, HeaderValue]], bool]:
    """Name (lower case) and value of every field; whether their order is the message's."""
    if isinstance(headers, Mapping):
        return [(n.lower(), v) for n, vs in headers.items() for v in vs], False
    return [(n.lower(), v) for n, v in headers], True


def _boundary(
    by_name: Mapping[str, list[tuple[int, HeaderValue]]], rules: AliasRules, limits: Limits
) -> int | None:
    """Index of the topmost ``Received`` when the account's own MTA added it, else ``None``.

    A cut, unparsable or foreign topmost field gives ``None``: every alias is then ``claimed``.
    """
    if rules.own_mta is None:
        return None
    top = by_name.get("received")
    if not top:
        return None
    index, value = top[0]
    text, cut = _text(value, limits)
    by = None if cut else received_by(text)
    if by is None or lower_adds_ascii(by):
        return None
    return index if to_ascii(by.lower().rstrip(".")) == rules.own_mta else None


def _from_received(
    received: Sequence[tuple[int, HeaderValue]], rules: AliasRules, limits: Limits
) -> Alias | None:
    for _, value in received:
        text, cut = _text(value, limits)
        raw = None if cut else received_for(text)
        address = None if raw is None else _clean(raw, limits)
        alias = None if address is None else _qualify(address, "Received", rules)
        if alias is not None:
            return alias
    return None


_TRUSTED_HEADERS: Final = frozenset({"delivered-to", "x-original-to", "envelope-to"})


def resolve_alias(
    headers: HeaderInput,
    rules: AliasRules,
    limits: Limits = _DEFAULT_LIMITS,
) -> Resolution:
    """First qualifying address of the first header, in ``rules.header_priority``, that has one.

    ``headers`` is the fields as ``(name, value)`` pairs in message order, or a mapping of field
    names (any case) to raw values, which has no cross-field order and so never yields
    ``trusted``. With alias domains set, an address qualifies by domain whatever the separator;
    with only a plus separator, by carrying a non-empty tag. ``truncated`` is set when L-04,
    L-05, L-30 or L-31 hid input from a header read before the result. When no configured
    header has an alias, ``Received ... for`` is read as a last fallback (``claimed``, `L-90`).

    An address of ``Delivered-To``, ``X-Original-To`` or ``Envelope-To`` is ``trusted`` only
    when it sits above the topmost ``Received`` and that field's ``by`` is ``rules.own_mta``.
    """
    if not rules.enabled:
        return Resolution(None)
    fields, ordered = _fields(headers)
    by_name: dict[str, list[tuple[int, HeaderValue]]] = {}
    for index, (name, value) in enumerate(fields):
        by_name.setdefault(name, []).append((index, value))
    boundary = _boundary(by_name, rules, limits) if ordered else None
    truncated = False
    hit: Alias | None = None
    trusted: set[str] = set()
    claimed: set[str] = set()
    for header in rules.header_priority:
        key = header.lower()
        addresses, cut = _header_addresses(by_name.get(key, ()), limits)
        reading = hit is None
        truncated = truncated or (reading and cut)
        eligible = boundary is not None and key in _TRUSTED_HEADERS
        first: dict[Trust, str] = {}
        for index, address in addresses:
            trust: Trust = "trusted" if eligible and index < (boundary or 0) else "claimed"
            alias = _qualify(address, header, rules, trust)
            if alias is None:
                continue
            if hit is None:
                hit = alias
            first.setdefault(trust, alias.address)
            if boundary is None or len(first) == 2:
                break
        if boundary is None and hit is not None:
            break
        if "trusted" in first:
            trusted.add(first["trusted"])
        if "claimed" in first:
            claimed.add(first["claimed"])
    conflict = bool(trusted) and bool(claimed - trusted)
    if hit is not None:
        marked = replace(hit, confusable=is_confusable(hit.local, hit.domain))
        return Resolution(marked, truncated, conflict)
    received = by_name.get("received", [])
    alias = _from_received(received[:MAX_RECEIVED], rules, limits)
    if alias is not None:
        marked = replace(alias, confusable=is_confusable(alias.local, alias.domain))
        return Resolution(marked, truncated)
    return Resolution(None, truncated, received_cut=len(received) > MAX_RECEIVED)
