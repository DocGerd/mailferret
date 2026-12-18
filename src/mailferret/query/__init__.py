"""Read-only queries over a guarded session: folders, search and messages (A§2.6, A§3)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mailferret.query.aliases import AliasListing, list_aliases
from mailferret.query.attachment_meta import AttachmentMeta
from mailferret.query.criteria import BuiltCriteria, SearchFilters, build_criteria
from mailferret.query.deadline import Deadline
from mailferret.query.errors import Note, QueryError
from mailferret.query.fetch import FetchResult, batch_size, fetch_batched
from mailferret.query.folders import (
    Folder,
    FolderEntries,
    FolderEntry,
    FolderList,
    OpenFolder,
    folder_entries,
    list_folders,
    open_folder,
    resolve_folder,
)
from mailferret.query.message import MessageHeaders, MessageResult, get_message
from mailferret.query.scan import Order, SortKey
from mailferret.query.search import Hit, SearchPage, SearchRequest, search, summaries
from mailferret.query.thread import ThreadMessage, ThreadResult, get_thread
from mailferret.query.windows import window_span

if TYPE_CHECKING:
    from mailferret.query.attachments import (
        AttachmentList,
        AttachmentText,
        get_attachment_text,
        list_attachments,
    )


_LAZY = frozenset({"AttachmentList", "AttachmentText", "get_attachment_text", "list_attachments"})


# Resolved on first use so importing a query module does not load the PDF host.
def __getattr__(name: str) -> Any:
    if name in _LAZY:
        from mailferret.query import attachments

        value = getattr(attachments, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), *_LAZY})


__all__ = [
    "AliasListing",
    "AttachmentList",
    "AttachmentMeta",
    "AttachmentText",
    "BuiltCriteria",
    "Deadline",
    "FetchResult",
    "Folder",
    "FolderEntries",
    "FolderEntry",
    "FolderList",
    "Hit",
    "MessageHeaders",
    "MessageResult",
    "Note",
    "OpenFolder",
    "Order",
    "QueryError",
    "SearchFilters",
    "SearchPage",
    "SearchRequest",
    "SortKey",
    "ThreadMessage",
    "ThreadResult",
    "batch_size",
    "build_criteria",
    "fetch_batched",
    "folder_entries",
    "get_attachment_text",
    "get_message",
    "get_thread",
    "list_aliases",
    "list_attachments",
    "list_folders",
    "open_folder",
    "resolve_folder",
    "search",
    "summaries",
    "window_span",
]
