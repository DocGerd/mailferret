"""``CallToolResult`` builder: both channels from one model, bounded by L-19 (A§2.3, A§2.4)."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterator, Mapping
from typing import Any, Final

import pydantic_core
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel

from mailferret.imap import DeadlineExceeded
from mailferret.limits import MAX_BACKOFF, Limits
from mailferret.query import Deadline
from mailferret.server.envelope import Untrusted, check_nonce, escape, new_nonce, render_block
from mailferret.server.models import ResultNote, ToolResult

_DEFAULT_LIMITS: Final = Limits()
_JOINER: Final = "\u200d"
_TRIM_ORDER: Final = ("body", "attachment_text")
_KEPT_KINDS: Final = frozenset({"folder_name"})
_JSON_RAW: Final = re.compile(r"[\x7f-\x9f\u2028\u2029]")


class ResponseTooLargeError(Exception):
    """The response exceeds L-19 with every trimmable string emptied."""


def render_text(model: BaseModel, nonce: str) -> str:
    """Render ``model`` as the text channel: one line per value, each ``Untrusted`` as a block."""
    lines: list[str] = []
    _render(model, "", nonce, lines)
    return "\n".join(lines)


def response_size(result: CallToolResult) -> int:
    """UTF-8 bytes of the serialized ``structured_content`` plus every text content (L-19)."""
    size = 0
    if result.structured_content is not None:
        size += len(pydantic_core.to_json(result.structured_content))
    for item in result.content:
        if isinstance(item, TextContent):
            size += len(item.text.encode("utf-8"))
    return size


def build_result(
    model: ToolResult,
    limits: Limits = _DEFAULT_LIMITS,
    *,
    nonce: str | None = None,
    deadline: Deadline | None = None,
) -> CallToolResult:
    """Build the result; on an L-19 breach trim the body, then attachment text, in both channels.

    If that is not enough, the largest list items (hits, thread members, attachments) are reduced
    to their ids, largest first, each noted with its uid; then items are dropped from the end of
    a list (a folder list, say), never a folder name. Raises ``ResponseTooLargeError`` when the
    response still exceeds L-19 after all of that. Raises ``DeadlineExceeded`` once ``deadline``
    (L-13) has passed. The build works on a copy and never changes ``model``.
    """
    nonce = new_nonce() if nonce is None else check_nonce(nonce)
    bound = limits.max_response_bytes
    check_deadline(deadline)
    result = _make(model, nonce)
    if response_size(result) <= bound:
        return result

    work = model.model_copy(deep=True)
    _mark(work)
    targets = _targets(work)
    for target in targets:
        if _fits(work, nonce, bound, deadline):
            break
        original = target.text
        if not original:
            continue
        _apply(target, "")
        if not _fits(work, nonce, bound, deadline):
            continue
        low, high, best = 0, len(original) - 1, 0
        while low <= high:
            mid = (low + high) // 2
            _apply(target, _cut(original, mid))
            if _fits(work, nonce, bound, deadline):
                best, low = mid, mid + 1
            else:
                high = mid - 1
        _apply(target, _cut(original, best))
        break
    if not _fits(work, nonce, bound, deadline):
        _degrade_items(work, nonce, bound, deadline)
    if not _fits(work, nonce, bound, deadline):
        _drop_items(work, nonce, bound, deadline)
    result = _make(work, nonce)
    if response_size(result) > bound:
        raise ResponseTooLargeError("response exceeds L-19")
    return result


def _items(model: BaseModel) -> Iterator[tuple[str, list[BaseModel]]]:
    """The list fields of ``model`` that hold items (models other than a bare string block)."""
    for name in type(model).model_fields:
        value = getattr(model, name)
        if isinstance(value, list) and value and all(_is_item(v) for v in value):
            yield name, value


def _is_item(value: object) -> bool:
    return isinstance(value, BaseModel) and not isinstance(value, Untrusted | ResultNote)


def _bare(item: BaseModel) -> BaseModel:
    """``item`` without the text of its strings: an optional one is unset, a list is emptied and a
    required one is blank; a folder name stays, it is a key. Ids and counts are kept."""
    update: dict[str, object] = {}
    for name, field in type(item).model_fields.items():
        value = getattr(item, name)
        if isinstance(value, Untrusted) and value.kind not in _KEPT_KINDS:
            update[name] = (
                value.model_copy(update={"text": "", "truncated": True})
                if field.is_required()
                else None
            )
        elif isinstance(value, list) and value and all(isinstance(v, Untrusted) for v in value):
            update[name] = []
    return item.model_copy(update=update)


def _degrade_items(work: ToolResult, nonce: str, bound: int, deadline: Deadline | None) -> None:
    """Reduce as few list items as fit to their ids, largest first, each noted with its uid."""
    for name, items in list(_items(work)):
        bare = [_bare(item) for item in items]
        order = sorted(
            (i for i, item in enumerate(items) if bare[i] != item),
            key=lambda i: len(items[i].model_dump_json()),
            reverse=True,
        )
        if not order:
            continue

        def fits(
            count: int,
            name: str = name,
            items: list[BaseModel] = items,
            bare: list[BaseModel] = bare,
            order: list[int] = order,
        ) -> bool:
            chosen = set(order[:count])
            shown = [bare[i] if i in chosen else item for i, item in enumerate(items)]
            object.__setattr__(work, name, shown)
            return _fits(work, nonce, bound, deadline)

        low, high = 1, len(order)
        while low < high:
            mid = (low + high) // 2
            if fits(mid):
                high = mid
            else:
                low = mid + 1
        fits(low)
        _mark(work)
        seen = {_note_key(n) for n in work.notes}
        for i in order[:low]:
            uid = getattr(items[i], "uid", None)
            _add_note(work.notes, ResultNote(kind="limit_exceeded", limit="L-19", uid=uid), seen)
        if _fits(work, nonce, bound, deadline):
            return


def _drop_items(work: ToolResult, nonce: str, bound: int, deadline: Deadline | None) -> None:
    """Drop items from the end of each list until the response fits."""
    for name, items in list(_items(work)):
        if _fits(work, nonce, bound, deadline):
            return
        low, high, best = 0, len(items) - 1, 0
        while low <= high:
            mid = (low + high) // 2
            object.__setattr__(work, name, items[:mid])
            if _fits(work, nonce, bound, deadline):
                best, low = mid, mid + 1
            else:
                high = mid - 1
        object.__setattr__(work, name, items[:best])
        _mark(work)
        if hasattr(work, "next_cursor"):
            object.__setattr__(work, "next_cursor", None)


def check_deadline(deadline: Deadline | None) -> None:
    if deadline is not None and deadline.remaining() <= 0:
        raise DeadlineExceeded


def _make(model: ToolResult, nonce: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=_sanitize(render_text(model, nonce)))],
        structured_content=model.model_dump(mode="json"),
    )


def _fits(model: ToolResult, nonce: str, bound: int, deadline: Deadline | None = None) -> bool:
    check_deadline(deadline)
    return response_size(_make(model, nonce)) <= bound


def _sanitize(text: str) -> str:
    return text.encode("utf-8", errors="replace").decode("utf-8")


def _limit_note() -> ResultNote:
    return ResultNote(kind="limit_exceeded", limit="L-19")


def _note_key(note: ResultNote) -> tuple[str, str | None, str | None, int | None]:
    return (note.kind, note.limit, note.part, note.uid)


def _add_note(
    notes: list[ResultNote],
    note: ResultNote | None = None,
    seen: set[tuple[str, str | None, str | None, int | None]] | None = None,
) -> None:
    """Append ``note`` unless present. A caller adding many passes ``seen``, the keys of ``notes``,
    which this keeps current."""
    note = note or _limit_note()
    if seen is None:
        if note in notes:
            return
    else:
        key = _note_key(note)
        if key in seen:
            return
        seen.add(key)
    notes.append(note)


def _mark(model: ToolResult) -> None:
    object.__setattr__(model, "truncated", True)
    _add_note(model.notes)


def _apply(target: Untrusted, text: str) -> None:
    object.__setattr__(target, "text", text)
    object.__setattr__(target, "truncated", True)
    _add_note(target.notes)


def _targets(model: BaseModel) -> list[Untrusted]:
    found = list(_walk(model))
    ordered: list[Untrusted] = []
    for kind in _TRIM_ORDER:
        ordered.extend(reversed([u for u in found if u.kind == kind]))
    return ordered


def _walk(value: object) -> Iterator[Untrusted]:
    if isinstance(value, Untrusted):
        yield value
    elif isinstance(value, BaseModel):
        for name in type(value).model_fields:
            yield from _walk(getattr(value, name))
    elif isinstance(value, Mapping):
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _walk(item)


def _cut(text: str, count: int) -> str:
    """The first ``count`` codepoints, backed off so no joiner or mark sequence is split."""
    if count >= len(text):
        return text
    for _ in range(MAX_BACKOFF):
        if count <= 0:
            break
        if not (unicodedata.category(text[count]).startswith("M") or text[count] == _JOINER) and (
            text[count - 1] != _JOINER
        ):
            break
        count -= 1
    return text[:count]


def _scalar(value: object) -> str:
    plain: Any = pydantic_core.to_jsonable_python(value)
    dumped = json.dumps(plain, ensure_ascii=False)
    return escape(_JSON_RAW.sub(lambda m: f"\\u{ord(m.group()):04x}", dumped))


def _render(value: object, path: str, nonce: str, lines: list[str]) -> None:
    if isinstance(value, Untrusted):
        lines.append(f"{path}:")
        lines.append(render_block(value.kind, value.text, nonce))
        if value.truncated:
            _render(value.truncated, f"{path}.truncated", nonce, lines)
        if value.notes:
            _render(value.notes, f"{path}.notes", nonce, lines)
    elif isinstance(value, BaseModel):
        for name in type(value).model_fields:
            _render(getattr(value, name), f"{path}.{name}" if path else name, nonce, lines)
    elif isinstance(value, Mapping):
        if not value:
            lines.append(f"{path}: {{}}")
        for key, item in value.items():
            _render(item, f"{path}[{_scalar(key)}]", nonce, lines)
    elif isinstance(value, list | tuple):
        if not value:
            lines.append(f"{path}: []")
        for index, item in enumerate(value):
            _render(item, f"{path}[{index}]", nonce, lines)
    else:
        lines.append(f"{path}: {_scalar(value)}")


__all__ = [
    "ResponseTooLargeError",
    "build_result",
    "check_deadline",
    "render_text",
    "response_size",
]
