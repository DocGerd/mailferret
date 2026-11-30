"""Generic building blocks for tool results (A§2.3)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from mailferret.query.errors import NoteKind


class ResultNote(BaseModel):
    """A fact about the result; ``limit`` is an L-table ID, ``part`` an IMAP section, ``uid`` the
    message it is about."""

    model_config = ConfigDict(extra="forbid")

    kind: NoteKind
    limit: str | None = None
    part: str | None = None
    uid: int | None = Field(default=None, exclude_if=lambda v: v is None)


class ToolResult(BaseModel):
    """Base of every tool output model; ``truncated`` is true when any content was cut."""

    model_config = ConfigDict(extra="forbid")

    truncated: bool = False
    notes: list[ResultNote] = Field(default_factory=list)
