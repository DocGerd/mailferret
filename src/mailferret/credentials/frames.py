"""Clearing the finished frames of an exception and everything it chains to."""

from __future__ import annotations

import traceback


def clear_chain_frames(exc: BaseException) -> None:
    """Clear the frames of ``exc``, its cause and context chain, and group members."""
    seen: set[int] = set()
    pending: list[BaseException | None] = [exc]
    while pending:
        link = pending.pop()
        if link is None or id(link) in seen:
            continue
        seen.add(id(link))
        traceback.clear_frames(link.__traceback__)
        pending += [link.__cause__, link.__context__]
        if isinstance(link, BaseExceptionGroup):
            pending += link.exceptions
