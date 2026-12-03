"""Per-account alias rules, validated once (A§2.6, R§5)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Final, Protocol, Self

from mailferret.aliases.idn import UNPRINTABLE_CATEGORIES, lower_adds_ascii, to_ascii

DEFAULT_HEADER_PRIORITY: Final = ("Delivered-To", "X-Original-To", "To", "Cc")
# RFC 5322 ftext minus the IMAP atom-specials ( ) { % * " \ ]: names are spliced into FETCH.
_FIELD_NAME: Final = re.compile(r"[!#$&'+,\-./0-9;<=>?@A-Z\[^_`a-z|}~]{1,64}")
_SEPARATOR: Final = re.compile(r"[!-?A-~]{1,8}")


def _plain_domain(domain: str) -> bool:
    return bool(domain) and not any(
        c == "@" or c.isspace() or unicodedata.category(c) in UNPRINTABLE_CATEGORIES for c in domain
    )


class AliasConfig(Protocol):
    """The fields of ``config.schema.Aliases`` the rules read."""

    @property
    def domains(self) -> Iterable[str]: ...

    @property
    def plus_separator(self) -> str | None: ...

    @property
    def header_priority(self) -> Iterable[str]: ...

    @property
    def own_mta(self) -> str | None: ...


def normalize_host(host: str) -> str:
    """Case-fold a host name and convert it to its A-label form, for comparison."""
    return to_ascii(host.strip().lower().rstrip("."))


def validate_own_mta(host: str) -> str:
    """A plain host name: no whitespace, ``@``, angle brackets or control characters."""
    lowered = host.strip().lower().rstrip(".")
    if not _plain_domain(lowered) or any(c in '<>()[]"' for c in lowered) or lower_adds_ascii(host):
        raise ValueError("own_mta must be a plain host name")
    return host.strip()


def validate_header_names(names: Iterable[str]) -> tuple[str, ...]:
    """Accept RFC 5322 field names only: printable ASCII without a colon.

    Non-ASCII names are rejected rather than folded, so a compatibility look-alike
    (NFKC) of ``To`` cannot name a different header. Duplicates, ignoring case, are dropped.
    """
    seen: set[str] = set()
    out: list[str] = []
    for name in names:
        if _FIELD_NAME.fullmatch(name) is None:
            raise ValueError("header_priority entries must be plain ASCII header field names")
        if name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    if not out:
        raise ValueError("header_priority must name at least one header")
    return tuple(out)


@dataclass(frozen=True, slots=True)
class AliasRules:
    domains: frozenset[str]
    plus_separator: str | None
    header_priority: tuple[str, ...]
    own_mta: str | None = None
    canonical_domains: frozenset[str] = field(init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "canonical_domains", frozenset(map(to_ascii, self.domains)))

    @classmethod
    def create(
        cls,
        domains: Iterable[str] = (),
        plus_separator: str | None = None,
        header_priority: Iterable[str] = DEFAULT_HEADER_PRIORITY,
        own_mta: str | None = None,
    ) -> Self:
        cleaned: set[str] = set()
        for domain in domains:
            lowered = domain.strip().lower().rstrip(".")
            if not _plain_domain(lowered):
                raise ValueError("alias domains must be plain domain names")
            cleaned.add(lowered)
        if plus_separator is not None and _SEPARATOR.fullmatch(plus_separator) is None:
            raise ValueError("plus_separator must be 1-8 printable ASCII characters without '@'")
        host = None if own_mta is None else normalize_host(validate_own_mta(own_mta))
        return cls(frozenset(cleaned), plus_separator, validate_header_names(header_priority), host)

    @classmethod
    def from_config(cls, aliases: AliasConfig) -> Self:
        return cls.create(
            aliases.domains, aliases.plus_separator, aliases.header_priority, aliases.own_mta
        )

    @property
    def fetch_headers(self) -> tuple[str, ...]:
        """The fields an alias scan fetches: ``header_priority`` and ``Received``."""
        if any(h.lower() == "received" for h in self.header_priority):
            return self.header_priority
        return (*self.header_priority, "Received")

    @property
    def enabled(self) -> bool:
        """Off when the account has neither alias domains nor a plus separator (A§2.6)."""
        return bool(self.domains) or self.plus_separator is not None
