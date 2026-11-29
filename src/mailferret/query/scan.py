"""One window's SEARCH or SORT, with the answer validated (T-08, A§2.6)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final, Literal

from mailferret.imap import ReadOnlySession

SortKey = Literal["arrival", "date", "from", "subject", "size"]
SORT_KEYS: Final[dict[str, str]] = {
    "arrival": "ARRIVAL",
    "date": "DATE",
    "from": "FROM",
    "subject": "SUBJECT",
    "size": "SIZE",
}


@dataclass(frozen=True, slots=True)
class Order:
    """How each window is ordered; windows themselves always run newest first."""

    key: SortKey = "arrival"
    reverse: bool = True

    @property
    def ascending(self) -> bool:
        """Only arrival, forward, runs upward; every other order is taken newest UID first."""
        return self.key == "arrival" and not self.reverse

    @property
    def by_uid(self) -> bool:
        """Arrival is UID order: UIDs rise with arrival, so SEARCH gives it with no server sort."""
        return self.key == "arrival"


def window_uids(
    session: ReadOnlySession,
    keys: tuple[Any, ...],
    charset: str | None,
    window: tuple[int, int],
    order: Order,
    *,
    use_sort: bool,
) -> list[int]:
    """UIDs matching ``keys`` inside ``window``, ordered; only plain ints within the window.

    The UID range is a key of its own, so the response holds at most one number per UID of the
    window. A number outside the window, a repeat or a non-int is dropped, never trusted.
    """
    lo, hi = window
    criteria = [*keys, "UID", f"{lo}:{hi}"]
    if use_sort:
        tokens = ([] if not order.reverse else ["REVERSE"]) + [SORT_KEYS[order.key]]
        raw = session.sort(tokens, criteria, "UTF-8")
        return list(dict.fromkeys(i for i in raw if type(i) is int and lo <= i <= hi))
    raw = session.search(criteria, charset)
    valid = {i for i in raw if type(i) is int and lo <= i <= hi}
    return sorted(valid, reverse=not order.ascending)
