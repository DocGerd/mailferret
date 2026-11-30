"""Query-vocabulary notes for ``content.mime`` notes (A§3 step 8)."""

from __future__ import annotations

import pytest

from mailferret.content.extractors import HTML_NOTES
from mailferret.content.mime import Note as ContentNote
from mailferret.content.mime import NoteKind
from mailferret.query.message_text import content_note

HTML_KINDS: list[NoteKind] = [
    "hidden_content_removed",
    "html_structure_removed",
    "html_comments_removed",
    "html_nesting_limit",
]


@pytest.mark.parametrize("kind", HTML_KINDS)
def test_the_html_note_kinds_keep_their_own_name(kind: NoteKind) -> None:
    note = content_note(ContentNote(kind, part="2"))
    assert (note.kind, note.part) == (kind, "2")


def test_every_note_the_html_extractor_can_give_has_a_query_kind() -> None:
    for known in HTML_NOTES.values():
        assert content_note(known).kind == known.kind
