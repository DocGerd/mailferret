"""``CallToolResult`` builder: both channels from one model, bounded by L-19 (A§2.3, A§2.4)."""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterator, Mapping
from typing import Any, Final

import pydantic_core
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel

from mailferret.limits import Limits
from mailferret.server.envelope import Untrusted, check_nonce, escape, new_nonce, render_block
from mailferret.server.models import ResultNote, ToolResult

_DEFAULT_LIMITS: Final = Limits()
_JOINER: Final = "\u200d"
_MAX_BACKOFF: Final = 32
_TRIM_ORDER: Final = ("body", "attachment_text")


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
) -> CallToolResult:
    """Build the result; on an L-19 breach trim the body, then attachment text, in both channels.

    Raises ``ResponseTooLargeError`` when the response still exceeds L-19 with those emptied.
    """
    nonce = new_nonce() if nonce is None else check_nonce(nonce)
    bound = limits.max_response_bytes
    result = _make(model, nonce)
    if response_size(result) <= bound:
        return result

    work = model.model_copy(deep=True)
    _mark(work)
    targets = _targets(work)
    for target in targets:
        if _fits(work, nonce, bound):
            break
        original = target.text
        if not original:
            continue
        _apply(target, "")
        if not _fits(work, nonce, bound):
            continue
        low, high, best = 0, len(original) - 1, 0
        while low <= high:
            mid = (low + high) // 2
            _apply(target, _cut(original, mid))
            if _fits(work, nonce, bound):
                best, low = mid, mid + 1
            else:
                high = mid - 1
        _apply(target, _cut(original, best))
        break
    result = _make(work, nonce)
    if response_size(result) > bound:
        raise ResponseTooLargeError("response exceeds L-19")
    return result


def _make(model: ToolResult, nonce: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=_sanitize(render_text(model, nonce)))],
        structured_content=model.model_dump(mode="json"),
    )


def _fits(model: ToolResult, nonce: str, bound: int) -> bool:
    return response_size(_make(model, nonce)) <= bound


def _sanitize(text: str) -> str:
    return text.encode("utf-8", errors="replace").decode("utf-8")


def _limit_note() -> ResultNote:
    return ResultNote(kind="limit_exceeded", limit="L-19")


def _add_note(notes: list[ResultNote]) -> None:
    note = _limit_note()
    if note not in notes:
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
    for _ in range(_MAX_BACKOFF):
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
    return escape(json.dumps(plain, ensure_ascii=False))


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
    "render_text",
    "response_size",
]
