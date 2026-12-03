"""``list_aliases``: the aliases seen in a period, from a bounded scan (R§5, L-17, A§2.6).

The candidate UIDs are cut to `L-17` before any header is fetched, so the aggregation never asks
for a message beyond the scan limit; one extra UID is looked up only to know whether the scan was
cut. ``truncated`` also covers every message left out of the count (deadline, unreadable,
malformed); ``scanned`` counts only the messages aggregated.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from mailferret.aliases import AliasCount, AliasRules, aggregate_aliases
from mailferret.imap import LiteralItem, ReadOnlySession
from mailferret.limits import Limits
from mailferret.query.deadline import Deadline
from mailferret.query.errors import Note, QueryError
from mailferret.query.fetch import fetch_batched
from mailferret.query.folders import open_folder, resolve_folder
from mailferret.query.guarded import guarded_resolve_alias
from mailferret.query.postfilter import fields_block, header_item, parse_header_fields
from mailferret.query.scan import Order, window_uids
from mailferret.query.windows import window_below, window_span


@dataclass(frozen=True, slots=True)
class AliasListing:
    aliases: tuple[AliasCount, ...]
    scanned: int
    truncated: bool
    notes: tuple[Note, ...]


def list_aliases(
    session: ReadOnlySession,
    folder: str,
    rules: AliasRules,
    limits: Limits | None = None,
    *,
    period_days: int | None = None,
    today: date | None = None,
    deadline: Deadline | None = None,
) -> AliasListing:
    limits = limits or Limits()
    deadline = deadline or Deadline.from_limits(limits)
    days = period_days if period_days is not None else limits.default_alias_period_days
    if type(days) is not int or days < 1:
        raise QueryError("invalid_input", detail="period_days")
    if days > limits.max_alias_period_days:
        raise QueryError("limit_exceeded", "L-17")
    if not rules.enabled:
        raise QueryError("invalid_input", detail="aliases are not configured")
    since = (today or date.today()) - timedelta(days=days)
    info = open_folder(session, resolve_folder(session, folder, limits), limits)
    span = window_span(limits)
    keys = ("SINCE", since)
    found: list[int] = []
    cut = False
    window = window_below(info.uidnext - 1, span)
    while window is not None and not cut:
        if deadline.near():
            cut = True
            break
        uids = window_uids(session, keys, None, window, Order(), use_sort=session.capabilities.sort)
        found.extend(uids)
        cut = len(found) > limits.max_alias_scan
        window = window_below(window[0] - 1, span)
    wanted = found[: limits.max_alias_scan]
    got = fetch_batched(
        session,
        wanted,
        [header_item(rules.fetch_headers)],
        LiteralItem.HEADER,
        limits,
        deadline,
    )
    messages: list[tuple[int, list[tuple[str, bytes]]]] = []
    notes = [Note("unreadable", uid=u) for u in sorted(got.failed)]
    dropped = bool(got.skipped or got.failed)
    for uid in wanted:
        if uid not in got.data:
            continue
        block = fields_block(got.data[uid])
        if block is None:
            notes.append(Note("unreadable", uid=uid))
            dropped = True
        else:
            messages.append((uid, parse_header_fields(block)))
    try:
        aggregation = aggregate_aliases((m for _, m in messages), rules, limits)
    except Exception:  # a header value the parser cannot take costs only its own message
        good = []
        for uid, headers in messages:
            if guarded_resolve_alias(headers, rules, limits) is None:
                notes.append(Note("malformed", uid=uid))
                dropped = True
            else:
                good.append(headers)
        aggregation = aggregate_aliases(good, rules, limits)
    truncated = cut or aggregation.truncated or dropped
    return AliasListing(tuple(aggregation.aliases), aggregation.scanned, truncated, tuple(notes))
