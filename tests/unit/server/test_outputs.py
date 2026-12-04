"""T-04 as a class test: no output field carries a bare string unless it is made by the server
or validated to a fixed shape."""

from __future__ import annotations

import types
import typing
from typing import Any

from pydantic import BaseModel

from mailferret.server import outputs
from mailferret.server.envelope import Untrusted
from mailferret.server.models import ResultNote
from mailferret.server.outputs import OUTPUT_MODELS, folder_name

# Per model, so a new bare string field cannot hide behind another model's name.
# Server-made or shape-validated: ids from the config, refs and cursors the server encodes, IMAP
# system flags (a fixed pattern), a fixed set of special-use flags, MIME tokens (a fixed pattern),
# BODYSTRUCTURE section numbers, the config's host and tls, the grouping method.
# Disposition and body type are cut to a fixed set; a MIME type is an `Untrusted` header.
PLAIN_STRINGS: dict[str, set[str]] = {
    "AccountInfo": {"id", "host", "tls"},
    "FolderListing": {"account"},
    "FolderInfo": {"special_use"},
    "SearchResult": {"account", "next_cursor"},
    "HitInfo": {"message_ref", "flags"},
    "MessageOut": {"account", "message_ref", "flags", "body_type"},
    "AttachmentInfo": {"section", "disposition"},
    "ThreadOut": {"account", "method"},
    "ThreadMemberInfo": {"message_ref", "flags"},
    "AttachmentListing": {"account", "message_ref"},
    "AttachmentTextOut": {"account", "message_ref"},
    "AliasList": {"account"},
}


def _models() -> list[type[BaseModel]]:
    found: dict[str, type[BaseModel]] = {}

    def visit(model: type[BaseModel]) -> None:
        if model.__name__ in found:
            return
        found[model.__name__] = model
        for field in model.model_fields.values():
            for arg in _leaves(field.annotation):
                if isinstance(arg, type) and issubclass(arg, BaseModel) and arg is not Untrusted:
                    visit(arg)

    for model in OUTPUT_MODELS:
        visit(model)
    return list(found.values())


def _leaves(annotation: Any) -> list[Any]:
    args = typing.get_args(annotation)
    if not args or isinstance(annotation, types.GenericAlias | types.UnionType):
        origin = typing.get_origin(annotation)
        if origin is None and not args:
            return [annotation]
    out: list[Any] = []
    for arg in args:
        out.extend(_leaves(arg))
    return out


def test_every_bare_string_field_is_a_known_server_made_one() -> None:
    found = {
        model.__name__: {n for n, f in model.model_fields.items() if str in _leaves(f.annotation)}
        for model in _models()
        if model is not ResultNote
    }
    assert {n: names for n, names in found.items() if names} == PLAIN_STRINGS


def test_mail_text_fields_are_untrusted_models() -> None:
    expect = {
        "HitInfo": {"subject", "sender", "to", "cc"},
        "MessageOut": {"folder", "subject", "sender", "to", "cc", "reply_to", "sent", "body"},
        "AttachmentInfo": {"filename", "content_id", "content_type"},
        "FolderInfo": {"name"},
        "AliasInfo": {"address"},
        "AttachmentTextOut": {"text"},
    }
    for model_name, names in expect.items():
        model = getattr(outputs, model_name)
        for name in names:
            assert Untrusted in _leaves(model.model_fields[name].annotation), (model_name, name)


def test_result_notes_hold_only_fixed_kinds_and_ids() -> None:
    assert set(ResultNote.model_fields) == {"kind", "limit", "part", "uid"}


def test_a_note_about_a_message_keeps_its_uid_and_a_plain_note_has_none() -> None:
    from mailferret.query import Note

    kept = outputs.notes([Note("format_stripped", uid=4), Note("sort_unavailable")])
    assert [n.model_dump(mode="json") for n in kept] == [
        {"kind": "format_stripped", "limit": None, "part": None, "uid": 4},
        {"kind": "sort_unavailable", "limit": None, "part": None},
    ]


def test_a_folder_name_with_format_controls_is_cleaned_wherever_it_is_built() -> None:
    from mailferret.query import Folder, FolderList
    from mailferret.server.result import build_result

    dirty = "Inbox‮txt.exe​"
    listing = outputs.folder_listing("one", FolderList((Folder(dirty, "/", True, None),), False))
    result = build_result(listing)
    text = str(result.content[0].text)  # type: ignore[union-attr]
    assert "‮" not in text and "​" not in text
    name = listing.folders[0].name
    assert name.text == "Inboxtxt.exe" and [n.kind for n in name.notes] == ["format_stripped"]


def test_a_folder_name_with_controls_is_one_clean_line_in_both_channels() -> None:
    from mailferret.query import Folder, FolderList
    from mailferret.server.result import build_result

    names = ["a\x1b]52;c;eA==\x07b", "n\x85l", "l\u2028s", "d\x7fl", "x\ny"]
    listing = outputs.folder_listing(
        "one", FolderList(tuple(Folder(n, "/", False, None) for n in names), False)
    )
    result = build_result(listing)
    text = str(result.content[0].text)  # type: ignore[union-attr]
    assert not any(c in text for c in ("\x1b", "\x07", "\x85", "\u2028", "\x7f"))
    assert result.structured_content is not None
    shown = [f["name"]["text"] for f in result.structured_content["folders"]]
    assert shown == [
        "a\ufffd]52;c;eA==\ufffdb",
        "n\ufffdl",
        "l\ufffds",
        "d\ufffdl",
        "x\ufffdy",
    ]
    assert all(f["selectable"] is False for f in result.structured_content["folders"])


def test_folder_name_strips_the_invisible_set_not_only_cf() -> None:
    result = folder_name(f"Ar{chr(0xFE0F)}chi{chr(0x3164)}ve{chr(0xE0100)}")
    assert result.text == "Archive"
    assert [n.kind for n in result.notes] == ["format_stripped"]


def test_the_alias_block_carries_the_servers_trust_label_as_a_note() -> None:
    from types import SimpleNamespace

    def block(text: str | None, trust: str | None) -> Untrusted | None:
        result: Any = SimpleNamespace(alias=text, alias_trust=trust)
        return outputs._alias(result)

    claimed = block("shop@example.com", "claimed")
    trusted = block("shop@example.com", "trusted")
    assert claimed is not None and [n.kind for n in claimed.notes] == ["alias_claimed"]
    assert trusted is not None and [n.kind for n in trusted.notes] == ["alias_trusted"]
    assert block(None, None) is None


def test_list_aliases_rows_carry_trust() -> None:
    from mailferret.aliases import AliasCount
    from mailferret.query import AliasListing

    listing = AliasListing((AliasCount("shop@example.com", 2, "trusted"),), 2, False, ())
    out = outputs.alias_list("work", listing)
    assert [(a.address.text, a.count, a.trust) for a in out.aliases] == [
        ("shop@example.com", 2, "trusted")
    ]
    assert out.aliases[0].address.notes == []
    flagged = AliasListing((AliasCount("shop@example.com", 1, "claimed", True),), 1, False, ())
    note = outputs.alias_list("work", flagged).aliases[0].address.notes
    assert [n.kind for n in note] == ["alias_confusable"]
