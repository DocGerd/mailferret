"""Aggregation for ``list_aliases`` (R§5): aliases seen with their message counts."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from mailferret.aliases.resolver import HeaderInput, Trust, resolve_alias, weaker
from mailferret.aliases.rules import AliasRules
from mailferret.limits import Limits

_DEFAULT_LIMITS: Final = Limits()


@dataclass(frozen=True, slots=True)
class AliasCount:
    address: str
    count: int
    trust: Trust = "claimed"
    confusable: bool = False


@dataclass(frozen=True, slots=True)
class Aggregation:
    aliases: list[AliasCount]
    scanned: int
    truncated: bool


def aggregate_aliases(
    messages: Iterable[HeaderInput],
    rules: AliasRules,
    limits: Limits = _DEFAULT_LIMITS,
) -> Aggregation:
    """Count the resolved alias per message, most frequent first, ties by address.

    Stops after ``max_alias_scan`` (L-17) messages. ``truncated`` is set when more remain or a
    message's headers were cut by an input bound (L-04, L-05, L-30, L-31). An address is
    ``trusted`` only if every message that counted it had it ``trusted``, and ``confusable`` if any
    did.
    """
    counts: Counter[str] = Counter()
    trust: dict[str, Trust] = {}
    confusable: set[str] = set()
    scanned = 0
    truncated = False
    for headers in messages:
        if scanned >= limits.max_alias_scan:
            truncated = True
            break
        scanned += 1
        resolution = resolve_alias(headers, rules, limits)
        truncated = truncated or resolution.truncated
        if resolution.alias is not None:
            address = resolution.alias.address
            counts[address] += 1
            if resolution.alias.confusable:
                confusable.add(address)
            trust[address] = weaker(trust.get(address, "trusted"), resolution.alias.trust)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return Aggregation(
        [AliasCount(a, n, trust[a], a in confusable) for a, n in ranked], scanned, truncated
    )
