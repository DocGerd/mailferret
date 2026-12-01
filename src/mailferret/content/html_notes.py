"""The ``content.html`` note names in the ``content.mime`` vocabulary.

Kept apart from ``extractors`` so the body path does not load the PDF host.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from mailferret.content.html import (
    NOTE_COMMENTS,
    NOTE_FORMAT,
    NOTE_HIDDEN,
    NOTE_LIMIT_BODY,
    NOTE_LIMIT_DEADLINE,
    NOTE_LIMIT_PART,
    NOTE_NESTING,
    NOTE_PARSE_FAILED,
    NOTE_STRUCTURE,
)
from mailferret.content.mime import Note

HTML_NOTES: Final[Mapping[str, Note]] = MappingProxyType(
    {
        NOTE_HIDDEN: Note("hidden_content_removed"),
        NOTE_STRUCTURE: Note("html_structure_removed"),
        NOTE_COMMENTS: Note("html_comments_removed"),
        NOTE_FORMAT: Note("format_stripped"),
        NOTE_PARSE_FAILED: Note("part_failed"),
        NOTE_NESTING: Note("html_nesting_limit"),
        NOTE_LIMIT_PART: Note("limit_exceeded", "L-02"),
        NOTE_LIMIT_BODY: Note("limit_exceeded", "L-03"),
        NOTE_LIMIT_DEADLINE: Note("limit_exceeded", "L-13"),
    }
)
