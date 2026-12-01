"""Filenames shown as bare names (T-04, T-05)."""

from __future__ import annotations

import pytest

from mailferret.content.mime import PartInfo
from mailferret.limits import Limits
from mailferret.query.attachment_meta import attachment_meta, safe_filename
from mailferret.query.errors import Note
from mailferret.query.message_text import Notes


def _name(raw: str, limits: Limits | None = None) -> tuple[str | None, list[Note]]:
    notes = Notes()
    return safe_filename(raw, limits or Limits(), notes, "2"), notes.items


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("report.pdf", "report.pdf"),
        ("../../etc/passwd", "passwd"),
        ("D:\\docs\\invoice.pdf", "invoice.pdf"),
        ("a/b\\c/d.txt", "d.txt"),
        ("dir/", "dir"),
    ],
)
def test_a_path_is_reduced_to_its_last_component(raw: str, shown: str) -> None:
    name, notes = _name(raw)
    assert name == shown
    assert (Note("malformed", part="2") in notes) == (raw != shown)


@pytest.mark.parametrize("raw", ["..", ".", "/", "\\..\\", "...", "   "])
def test_a_name_without_a_component_is_dropped(raw: str) -> None:
    assert _name(raw)[0] is None


def test_a_right_to_left_override_cannot_disguise_the_extension() -> None:
    name, notes = _name("invoice\u202egpj.exe\u200b")
    assert name == "invoicegpj.exe"
    assert Note("format_stripped", part="2") in notes


def test_a_long_name_is_cut_at_l04_and_noted() -> None:
    name, notes = _name("x" * 100, Limits(max_header_value_chars=16))
    assert name == "x" * 16
    assert Note("limit_exceeded", "L-04", part="2") in notes


def test_the_listing_carries_the_cleaned_name_and_the_rest_unchanged() -> None:
    part = PartInfo("2", "application/pdf", "base64", 10, 1, None, "attachment", "../a.pdf", "<c>")
    notes = Notes()
    meta = attachment_meta(part, Limits(), notes)
    assert (meta.section, meta.content_type, meta.size) == ("2", "application/pdf", 10)
    assert (meta.filename, meta.disposition, meta.content_id) == ("a.pdf", "attachment", "<c>")


def test_a_name_or_content_id_cleaned_upstream_is_noted() -> None:
    part = PartInfo("2", "application/pdf", "base64", 10, 1, filename="a.pdf", stripped=True)
    notes = Notes()
    meta = attachment_meta(part, Limits(), notes)
    assert meta.filename == "a.pdf"
    assert notes.items == [Note("format_stripped", part="2")]


def test_an_untouched_part_gets_no_stripped_note() -> None:
    part = PartInfo("2", "application/pdf", "base64", 10, 1, filename="a.pdf")
    notes = Notes()
    attachment_meta(part, Limits(), notes)
    assert notes.items == []
