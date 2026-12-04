"""Tool output models (A§2.3, A§2.4): every mail- or server-derived string is ``Untrusted``.

The plain ``str`` fields are the ones the server makes itself or validates to a fixed shape;
``tests/unit/server/test_outputs.py`` lists them.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from mailferret.content.invisible import strip_invisible
from mailferret.query import (
    AliasListing,
    AttachmentList,
    AttachmentMeta,
    AttachmentText,
    FolderList,
    MessageResult,
    Note,
    OpenFolder,
    SearchPage,
    ThreadResult,
)
from mailferret.server.envelope import Untrusted, UntrustedKind
from mailferret.server.models import ResultNote, ToolResult
from mailferret.server.refs import MessageRef, encode_ref

_SYSTEM_FLAGS: Final = frozenset(
    {"\\Seen", "\\Answered", "\\Flagged", "\\Deleted", "\\Draft", "\\Recent"}
)
_SPECIAL_USE: Final = frozenset(
    {"\\all", "\\archive", "\\drafts", "\\flagged", "\\junk", "\\sent", "\\trash"}
)
_DISPOSITIONS: Final = frozenset({"attachment", "inline"})
_BODY_TYPES: Final = frozenset({"text/plain", "text/html"})


def untrusted(kind: UntrustedKind, text: str | None) -> Untrusted | None:
    return None if text is None else Untrusted(kind=kind, text=text)


def untrusted_list(kind: UntrustedKind, texts: Iterable[str]) -> list[Untrusted]:
    return [Untrusted(kind=kind, text=t) for t in texts]


def notes(items: Iterable[Note]) -> list[ResultNote]:
    return [ResultNote(kind=n.kind, limit=n.limit, part=n.part, uid=n.uid) for n in items]


def system_flags(flags: Iterable[str]) -> list[str]:
    """Only the IMAP system flags: a keyword is set by whoever filed the message."""
    return [f for f in flags if f in _SYSTEM_FLAGS]


def one_of(allowed: frozenset[str], value: str | None) -> str | None:
    """``value`` if it is in the fixed set, else ``None``: a sender picks these strings."""
    return value.lower() if value is not None and value.lower() in allowed else None


def _ref(account: str, folder: OpenFolder, uidvalidity: int, uid: int) -> str:
    """The ref carries the display form of the folder: it is what ``resolve_folder`` accepts."""
    return encode_ref(MessageRef(account, folder.display, uidvalidity, uid))


def folder_name(display: str, *, stripped: bool = False, cut: bool = False) -> Untrusted:
    """A folder name block; a removed control character or an `L-41` cut is noted on it."""
    display, removed = strip_invisible(display)
    stripped = stripped or removed
    found: list[ResultNote] = []
    if stripped:
        found.append(ResultNote(kind="format_stripped"))
    if cut:
        found.append(ResultNote(kind="limit_exceeded", limit="L-41"))
    return Untrusted(kind="folder_name", text=display, truncated=cut, notes=found)


def _open_name(folder: OpenFolder) -> Untrusted:
    return folder_name(folder.display, stripped=folder.stripped)


class AccountInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    usable: bool = True
    host: str | None = None
    port: int | None = None
    tls: str | None = None
    default: bool = False
    aliases_enabled: bool = False


class AccountList(ToolResult):
    accounts: list[AccountInfo]


class FolderInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Untrusted
    selectable: bool
    special_use: str | None = None
    total: int | None = None
    unseen: int | None = None


class FolderListing(ToolResult):
    account: str
    folders: list[FolderInfo]


def folder_listing(account: str, result: FolderList) -> FolderListing:
    folders = [
        FolderInfo(
            name=folder_name(f.name, stripped=f.stripped, cut=f.cut),
            selectable=f.selectable,
            special_use=one_of(_SPECIAL_USE, f.special_use),
            total=f.total,
            unseen=f.unseen,
        )
        for f in result.folders
    ]
    return FolderListing(account=account, folders=folders, truncated=result.truncated)


class HitInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_ref: str
    uid: int
    readable: bool
    flags: list[str] = Field(default_factory=list)
    date: datetime | None = None
    size: int | None = None
    subject: Untrusted | None = None
    sender: list[Untrusted] = Field(default_factory=list)
    to: list[Untrusted] = Field(default_factory=list)
    cc: list[Untrusted] = Field(default_factory=list)


class SearchResult(ToolResult):
    account: str
    folder: Untrusted
    hits: list[HitInfo]
    next_cursor: str | None = None
    considered: int


def search_result(account: str, page: SearchPage) -> SearchResult:
    info = page.folder
    hits = [
        HitInfo(
            message_ref=_ref(account, info, info.uidvalidity, h.uid),
            uid=h.uid,
            readable=h.readable,
            flags=system_flags(h.flags),
            date=h.internal_date,
            size=h.size,
            subject=untrusted("subject", h.subject),
            sender=untrusted_list("address", h.sender),
            to=untrusted_list("address", h.to),
            cc=untrusted_list("address", h.cc),
        )
        for h in page.hits
    ]
    return SearchResult(
        account=account,
        folder=_open_name(info),
        hits=hits,
        next_cursor=page.next_cursor,
        considered=page.considered,
        truncated=page.truncated,
        notes=notes(page.notes),
    )


class AttachmentInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    section: str
    content_type: Untrusted
    size: int | None
    filename: Untrusted | None = None
    disposition: str | None = None
    content_id: Untrusted | None = None


def attachment_info(meta: AttachmentMeta) -> AttachmentInfo:
    return AttachmentInfo(
        section=meta.section,
        content_type=Untrusted(kind="header", text=meta.content_type),
        size=meta.size,
        filename=untrusted("attachment_name", meta.filename),
        disposition=one_of(_DISPOSITIONS, meta.disposition),
        content_id=untrusted("header", meta.content_id),
    )


class MessageOut(ToolResult):
    account: str
    message_ref: str
    folder: Untrusted
    uid: int
    flags: list[str]
    date: datetime | None
    size: int | None
    subject: Untrusted | None
    sender: list[Untrusted]
    to: list[Untrusted]
    cc: list[Untrusted]
    reply_to: list[Untrusted]
    sent: Untrusted | None
    message_id: Untrusted | None
    alias: Untrusted | None
    body: Untrusted | None
    body_type: str | None
    attachments: list[AttachmentInfo]
    attachments_total: int


def _alias(result: MessageResult) -> Untrusted | None:
    """The alias block; its trust label is a server note on the block, never mail text."""
    block = untrusted("address", result.alias)
    if block is not None and result.alias_trust is not None:
        trusted = result.alias_trust == "trusted"
        block.notes.append(ResultNote(kind="alias_trusted" if trusted else "alias_claimed"))
    return block


def message_out(account: str, result: MessageResult) -> MessageOut:
    info, head = result.folder, result.headers
    body = untrusted("body", result.body)
    if body is not None:
        body.truncated = result.truncated
    return MessageOut(
        account=account,
        message_ref=_ref(account, info, info.uidvalidity, result.uid),
        folder=_open_name(info),
        uid=result.uid,
        flags=system_flags(result.flags),
        date=result.internal_date,
        size=result.size,
        subject=untrusted("subject", head.subject),
        sender=untrusted_list("address", head.sender),
        to=untrusted_list("address", head.to),
        cc=untrusted_list("address", head.cc),
        reply_to=untrusted_list("address", head.reply_to),
        sent=untrusted("header", head.date),
        message_id=untrusted("header", head.message_id),
        alias=_alias(result),
        body=body,
        body_type=one_of(_BODY_TYPES, result.body_type),
        attachments=[attachment_info(a) for a in result.attachments],
        attachments_total=result.attachments_total,
        truncated=result.truncated,
        notes=notes(result.notes),
    )


class ThreadMemberInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_ref: str
    uid: int
    readable: bool
    parent_uid: int | None = None
    flags: list[str] = Field(default_factory=list)
    date: datetime | None = None
    size: int | None = None
    subject: Untrusted | None = None
    sender: list[Untrusted] = Field(default_factory=list)
    to: list[Untrusted] = Field(default_factory=list)
    cc: list[Untrusted] = Field(default_factory=list)
    sent: Untrusted | None = None
    message_id: Untrusted | None = None


class ThreadOut(ToolResult):
    account: str
    folder: Untrusted
    uid: int
    messages: list[ThreadMemberInfo]
    candidates: int
    method: str


def thread_out(account: str, result: ThreadResult) -> ThreadOut:
    info = result.folder
    members = [
        ThreadMemberInfo(
            message_ref=_ref(account, info, info.uidvalidity, m.uid),
            uid=m.uid,
            readable=m.readable,
            parent_uid=m.parent_uid,
            flags=system_flags(m.flags),
            date=m.internal_date,
            size=m.size,
            subject=untrusted("subject", m.subject),
            sender=untrusted_list("address", m.sender),
            to=untrusted_list("address", m.to),
            cc=untrusted_list("address", m.cc),
            sent=untrusted("header", m.date),
            message_id=untrusted("header", m.message_id),
        )
        for m in result.messages
    ]
    return ThreadOut(
        account=account,
        folder=_open_name(info),
        uid=result.uid,
        messages=members,
        candidates=result.candidates,
        method=result.method,
        truncated=result.truncated,
        notes=notes(result.notes),
    )


class AttachmentListing(ToolResult):
    account: str
    message_ref: str
    attachments: list[AttachmentInfo]
    total: int


def attachment_listing(account: str, result: AttachmentList) -> AttachmentListing:
    info = result.folder
    return AttachmentListing(
        account=account,
        message_ref=_ref(account, info, info.uidvalidity, result.uid),
        attachments=[attachment_info(a) for a in result.items],
        total=result.total,
        truncated=result.truncated,
        notes=notes(result.notes),
    )


class AttachmentTextOut(ToolResult):
    account: str
    message_ref: str
    attachment: AttachmentInfo
    text: Untrusted | None


def attachment_text_out(account: str, result: AttachmentText) -> AttachmentTextOut:
    info = result.folder
    text = untrusted("attachment_text", result.text)
    if text is not None:
        text.truncated = result.truncated
    return AttachmentTextOut(
        account=account,
        message_ref=_ref(account, info, info.uidvalidity, result.uid),
        attachment=attachment_info(result.attachment),
        text=text,
        truncated=result.truncated,
        notes=notes(result.notes),
    )


class AliasInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    address: Untrusted
    count: int
    trust: Literal["trusted", "claimed"]


class AliasList(ToolResult):
    account: str
    aliases: list[AliasInfo]
    scanned: int


def alias_list(account: str, result: AliasListing) -> AliasList:
    return AliasList(
        account=account,
        aliases=[
            AliasInfo(
                address=Untrusted(
                    kind="address",
                    text=a.address,
                    notes=[ResultNote(kind="alias_confusable")] if a.confusable else [],
                ),
                count=a.count,
                trust=a.trust,
            )
            for a in result.aliases
        ],
        scanned=result.scanned,
        truncated=result.truncated,
        notes=notes(result.notes),
    )


OUTPUT_MODELS: Final[tuple[type[BaseModel], ...]] = (
    AccountList,
    FolderListing,
    SearchResult,
    MessageOut,
    ThreadOut,
    AttachmentListing,
    AttachmentTextOut,
    AliasList,
)
