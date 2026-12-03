"""Input and scan failures of the query layer; fixed texts, never mail- or user-derived."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

QueryErrorCode = Literal["limit_exceeded", "not_found", "invalid_input", "server_error"]

_MESSAGES: Final[dict[QueryErrorCode, str]] = {
    "limit_exceeded": "an input or response limit was exceeded",
    "not_found": "the folder or message does not exist",
    "invalid_input": "the request is not valid",
    "server_error": "the server sent an unusable response",
}


class QueryError(Exception):
    """``code`` is the tool error code, ``limit`` the L-table ID when a limit applies."""

    def __init__(self, code: QueryErrorCode, limit: str | None = None, detail: str = "") -> None:
        text = _MESSAGES[code] + (f" ({limit})" if limit else "")
        super().__init__(f"{text}: {detail}" if detail else text)
        self.code: QueryErrorCode = code
        self.limit = limit


NoteKind = Literal[
    "limit_exceeded",
    "unusable_structure",
    "unreadable",
    "headers_truncated",
    "alias_trusted",
    "alias_claimed",
    "alias_conflict",
    "alias_confusable",
    "sort_unavailable",
    "malformed",
    "part_failed",
    "charset_fallback",
    "unsupported",
    "extra_text",
    "format_stripped",
    "hidden_content_removed",
    "html_structure_removed",
    "html_comments_removed",
    "html_nesting_limit",
    "memory_cap_unavailable",
    "thread_fallback",
]


@dataclass(frozen=True, slots=True)
class Note:
    """A fact about a result: ``limit`` an L-table ID, ``uid`` a message, ``part`` a section."""

    kind: NoteKind
    limit: str | None = None
    uid: int | None = None
    part: str | None = None
