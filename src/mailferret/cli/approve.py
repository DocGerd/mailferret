"""``mailferret approve <id>``: the user's decision on one write proposal (A§2.5.4, T-26, T-31).

It reads only the data dir: no config, credential or connection, and no audit line.

What it needs from the engine that writes the proposal, else it refuses and writes nothing:

    targets = {"folders": [{"role": "source" | "target" | "create" | "delete" | "rename",
                            "name": <server spelling>}, ...],   # not empty
               "count": <int >= 0>}                             # messages; create_folder: folders

A ``create`` folder may also have ``"special_use": "archive" | "drafts" | "sent"``.

The operation ``rename_folder`` has ``rename`` folders only, and no other operation has one. A
``rename`` entry has exactly ``role``, ``name`` (the old name) and ``new_name``, both non-empty
strings; no other role has a ``new_name``. ``count`` is the number of entries, and
``preview.method`` is ``"in_place"`` or ``"new_parent"``. Each entry gets one line with both
names, while the summary holds the first pair, the method and the count only.

Every other key of ``targets`` and ``preview`` is shown, one labelled line per leaf. Keys match
``[a-z][a-z0-9_]{0,31}``, values are str, int, float, bool, null, list or object, containers
nest at most ``MAX_NESTING`` deep. ``preview.messages`` is a list of
``{uid, date, size, subject, sender}``. A ``subject`` or ``sender`` is cut at L-99.
"""

from __future__ import annotations

import base64
import math
import os
import re
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final

import click

from mailferret.approval import (
    ApprovalError,
    ApprovalStore,
    DecisionRecord,
    DecisionValue,
    JsonValue,
    Proposal,
    is_valid_id,
)
from mailferret.cli import terminal
from mailferret.cli.context import deps_of
from mailferret.content.invisible import is_ignorable
from mailferret.limits import MAX_PREVIEW_FIELD_CHARS, PROPOSAL_SET_BACK_SECONDS
from mailferret.registration.runtime import plain

APPROVALS_DIRECTORY: Final = "approvals"
ROLES: Final = ("source", "target", "create", "delete", "rename")
RENAME_METHODS: Final = ("in_place", "new_parent")
SPECIAL_USES: Final = ("archive", "drafts", "sent")
MAX_NESTING: Final = 8
CONTINUATION: Final = "  | "
MIN_COLUMNS: Final = 20
UNKNOWN_COLUMNS: Final = 40

_KEY: Final = re.compile(r"[a-z][a-z0-9_]{0,31}")
_CUT_KEYS: Final = frozenset({"subject", "sender"})

clock: Callable[[], float] = time.time


class Unrenderable(Exception):
    """The proposal holds something that cannot be shown in full."""


def modified_utf7(name: str) -> str:
    """The wire form of a folder name (RFC 3501 5.1.3); lone surrogates are encoded as they are."""
    out: list[str] = []
    pending: list[str] = []

    def flush() -> None:
        if pending:
            raw = "".join(pending).encode("utf-16-be", "surrogatepass")
            encoded = base64.b64encode(raw).decode("ascii").rstrip("=").replace("/", ",")
            out.append(f"&{encoded}-")
            pending.clear()

    for char in name:
        if " " <= char <= "~":
            flush()
            out.append("&-" if char == "&" else char)
        else:
            pending.append(char)
    flush()
    return "".join(out)


def _encodable(char: str, encoding: str) -> bool:
    try:
        char.encode(encoding)
    except (UnicodeError, LookupError):
        return False
    return True


def _escaped(char: str) -> str:
    code = ord(char)
    if code < 0x100:
        return f"\\x{code:02x}"
    return f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}"


def quote(text: str, encoding: str) -> str:
    """``text`` in quotes, with nothing in it that hides, moves or ends a line."""
    out = ['"']
    for char in text:
        if char in '"\\':
            out.append("\\" + char)
        elif char.isprintable() and (
            char.isascii() or (not is_ignorable(char) and _encodable(char, encoding))
        ):
            out.append(char)
        else:
            out.append(_escaped(char))
    out.append('"')
    return "".join(out)


def _folder(name: str, encoding: str) -> str:
    shown = quote(name, encoding)
    if name.isascii():
        return shown
    return f"{shown} (encoded {quote(modified_utf7(name), encoding)})"


def _check_key(key: str) -> None:
    if _KEY.fullmatch(key) is None:
        raise Unrenderable


def _leaves(value: JsonValue, path: str, key: str, depth: int, encoding: str) -> list[str]:
    """One line per leaf of ``value``; ``depth`` counts the containers around and including it."""
    if isinstance(value, dict | list):
        if depth > MAX_NESTING:
            raise Unrenderable
        if not value:
            return [f"{path}: " + ("{} (empty)" if isinstance(value, dict) else "[] (empty)")]
        lines: list[str] = []
        if isinstance(value, dict):
            for name, item in value.items():
                _check_key(name)
                lines += _leaves(item, f"{path}.{name}", name, depth + 1, encoding)
        else:
            for index, item in enumerate(value):
                lines += _leaves(item, f"{path}[{index}]", key, depth + 1, encoding)
        return lines
    if isinstance(value, str):
        cut = key in _CUT_KEYS and len(value) > MAX_PREVIEW_FIELD_CHARS
        if cut:
            value = value[:MAX_PREVIEW_FIELD_CHARS]
        return [f"{path}: {quote(value, encoding)}{' (cut)' if cut else ''}"]
    if value is None:
        return [f"{path}: null"]
    if isinstance(value, bool):
        return [f"{path}: {'true' if value else 'false'}"]
    if isinstance(value, int) or (isinstance(value, float) and math.isfinite(value)):
        try:
            return [f"{path}: {value!r}"]
        except ValueError:  # past the int-to-str digit limit
            raise Unrenderable from None
    raise Unrenderable


def render(proposal: Proposal, encoding: str) -> tuple[list[str], str]:
    """The display above the summary, and the summary; raises ``Unrenderable``."""
    targets = proposal.targets
    folders = targets.get("folders")
    count = targets.get("count")
    if not isinstance(folders, list) or not folders or type(count) is not int or count < 0:
        raise Unrenderable
    renaming = proposal.operation == "rename_folder"
    named: list[tuple[str, str]] = []
    details: list[str] = []
    for index, entry in enumerate(folders):
        if not isinstance(entry, dict):
            raise Unrenderable
        role, name = entry.get("role"), entry.get("name")
        if not isinstance(role, str) or role not in ROLES or not isinstance(name, str) or not name:
            raise Unrenderable
        if (role == "rename") != renaming:
            raise Unrenderable
        shown = _folder(name, encoding)
        if renaming:
            new_name = entry.get("new_name")
            if entry.keys() != {"role", "name", "new_name"}:
                raise Unrenderable
            if not isinstance(new_name, str) or not new_name:
                raise Unrenderable
            shown += f" -> {_folder(new_name, encoding)}"
        elif "new_name" in entry:
            raise Unrenderable
        if "special_use" in entry:
            use = entry["special_use"]
            if role != "create" or not isinstance(use, str) or use not in SPECIAL_USES:
                raise Unrenderable
            shown += f", special use {use}"
        named.append((role, shown))
        for key, item in entry.items():
            _check_key(key)
            if key not in ("role", "name", "new_name", "special_use"):
                # Depth 4: inside targets, the list and the entry.
                details += _leaves(item, f"targets.folders[{index}].{key}", key, 4, encoding)
    method = proposal.preview.get("method")
    if renaming and (method not in RENAME_METHODS or count != len(folders)):
        raise Unrenderable
    for key, item in targets.items():
        _check_key(key)
        if key not in ("folders", "count"):
            details += _leaves(item, f"targets.{key}", key, 2, encoding)
    details += _leaves(proposal.preview, "preview", "preview", 1, encoding)

    lines = [f"Operation: {proposal.operation}", f"Account: {proposal.account}"]
    lines += [f"Folder ({role}): {shown}" for role, shown in named]
    lines += [f"Count: {count}", "Details:", *details]
    where = ", ".join(f"{role} {shown}" for role, shown in named)
    if renaming:
        role, shown = named[0]
        where = f"{role} {shown}, method {method}"
    summary = f"Summary: {proposal.operation} in account {proposal.account}; {where}; count {count}"
    return lines, summary


def _width(char: str) -> int:
    # Every non-ASCII character counts double: wrapping early is harmless, late is not.
    return 1 if char.isascii() else 2


def wrap(line: str, columns: int) -> list[str]:
    """``line`` cut so no terminal wraps it; every further piece starts with ``CONTINUATION``."""
    limit = columns - 1
    pieces: list[str] = []
    current: list[str] = []
    used = 0
    for char in line:
        if used + _width(char) > limit:
            pieces.append("".join(current))
            current, used = [CONTINUATION], len(CONTINUATION)
        current.append(char)
        used += _width(char)
    pieces.append("".join(current))
    return pieces


def terminal_columns() -> int:
    # The terminal itself, not COLUMNS: an offered command line must not widen the wrap.
    try:
        return os.get_terminal_size(sys.stdout.fileno()).columns or UNKNOWN_COLUMNS
    except (OSError, ValueError):
        # NUL passes isatty on Windows.
        raise click.ClickException(
            "stdout is not a terminal with a size; run this in your own terminal"
        ) from None


def _show(lines: list[str], columns: int) -> None:
    for line in lines:
        for piece in wrap(line, columns):
            click.echo(piece)


@click.command(context_settings={"ignore_unknown_options": True})
@click.argument("ids", nargs=-1, type=click.UNPROCESSED, metavar="ID")
@click.pass_context
def approve(ctx: click.Context, ids: tuple[str, ...]) -> None:
    """Show a proposed change and record your yes or no.

    Run this in your own terminal. It changes nothing in the mailbox itself.
    """
    terminal.require_terminal()
    if not terminal.stdout_is_tty():
        raise click.ClickException("stdout is not a terminal; run this in your own terminal")
    terminal.require_one_terminal()
    if len(ids) != 1 or not is_valid_id(ids[0]):
        raise click.ClickException("expected one proposal id: 16 lowercase hex digits")
    wanted = ids[0]
    directory = deps_of(ctx).directory() / APPROVALS_DIRECTORY
    store = ApprovalStore(directory)
    try:
        stored = store.read_proposal(wanted)
    except ApprovalError as error:
        raise click.ClickException(f"cannot read the proposal: {error.reason}") from None
    if stored is None:
        raise click.ClickException(
            f"no such proposal in {plain(str(directory))}. A server running in WSL, or a packaged "
            "(MSIX) Claude Desktop that redirects AppData, uses another data directory; run this "
            "where that directory is"
        )
    proposal = stored.proposal
    now = clock()
    if (
        now >= proposal.expires_at.timestamp()
        or now < proposal.created_at.timestamp() - PROPOSAL_SET_BACK_SECONDS
    ):
        raise click.ClickException(
            "that proposal has expired (or this clock was set back); nothing changed"
        )
    columns = terminal_columns()
    if columns < MIN_COLUMNS:
        raise click.ClickException("the terminal is too narrow; widen it and run this again")
    try:
        lines, summary = render(proposal, sys.stdout.encoding or "ascii")
    except Unrenderable:
        raise click.ClickException(
            "this proposal cannot be shown in full; nothing changed"
        ) from None
    _show(lines, columns)
    approved = terminal.ask(f"Approve proposal {wanted}?", lambda: _show([summary], columns))
    value: DecisionValue = "approved" if approved else "declined"
    try:
        store.write_decision(
            DecisionRecord(wanted, value, stored.sha256, datetime.fromtimestamp(int(clock()), UTC))
        )
    except ApprovalError as error:
        raise click.ClickException(f"cannot record the decision: {error.reason}") from None
    click.echo(value)
