"""Read-only queries over a guarded session: folders and search (A§2.6, A§3)."""

from mailferret.query.aliases import AliasListing, list_aliases
from mailferret.query.criteria import BuiltCriteria, SearchFilters, build_criteria
from mailferret.query.deadline import Deadline
from mailferret.query.errors import Note, QueryError
from mailferret.query.fetch import FetchResult, batch_size, fetch_batched
from mailferret.query.folders import (
    Folder,
    FolderList,
    OpenFolder,
    list_folders,
    open_folder,
    resolve_folder,
)
from mailferret.query.scan import Order, SortKey
from mailferret.query.search import Hit, SearchPage, SearchRequest, search
from mailferret.query.windows import window_span

__all__ = [
    "AliasListing",
    "BuiltCriteria",
    "Deadline",
    "FetchResult",
    "Folder",
    "FolderList",
    "Hit",
    "Note",
    "OpenFolder",
    "Order",
    "QueryError",
    "SearchFilters",
    "SearchPage",
    "SearchRequest",
    "SortKey",
    "batch_size",
    "build_criteria",
    "fetch_batched",
    "list_aliases",
    "list_folders",
    "open_folder",
    "resolve_folder",
    "search",
    "window_span",
]
