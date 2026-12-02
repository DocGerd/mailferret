"""Runs the PDF worker in a bounded subprocess and validates its result (T-06, A§10 item 10).

The worker gets the PDF on stdin and nothing else: no network, no files, no secrets, a minimal
environment. The host bounds wall time (``L-10``), stdout bytes and, per OS, memory: the worker
applies ``RLIMIT_AS`` to itself on POSIX (macOS and free-threaded builds do not enforce it), the
host puts the process in a job object with a process memory limit on Windows. Where no memory
limit holds, the bound is the wall time plus the page, char and per-stream caps inside the
worker. The result is treated as untrusted: re-parsed, re-capped and failed closed.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal, get_args

from mailferret.content.mime import Note, NoteKind
from mailferret.content.pdf_worker import RESULT_VERSION, cap_unenforced_here
from mailferret.content.truncate import truncate_chars
from mailferret.limits import PDF_MAX_NOTES, PDF_RESULT_OVERHEAD_BYTES, Limits
from mailferret.subproc import isolated_module_argv
from mailferret.subproc import run_bounded as subproc_run_bounded

_DEFAULT_LIMITS: Final = Limits()
_MAX_CHAR_BYTES: Final = 6
_LIMIT_ID: Final = re.compile(r"L-\d{2}")
_NOTE_KINDS: Final[frozenset[str]] = frozenset(get_args(NoteKind))
_POSIX_ENV: Final[tuple[str, ...]] = ()
_WINDOWS_ENV: Final = ("SYSTEMROOT", "TEMP", "TMP")

WORKER_MODULE: Final = "mailferret.content.pdf_worker"

Status = Literal["exited", "timeout", "output_exceeded"]


@dataclass(frozen=True, slots=True)
class RunResult:
    status: Status
    returncode: int | None
    stdout: bytes = field(default=b"", repr=False)
    job_failed: bool = False


@dataclass(frozen=True, slots=True)
class PdfText:
    """``text`` is ``None`` when nothing could be extracted; ``notes`` say why."""

    text: str | None
    truncated: bool
    notes: tuple[Note, ...] = ()


def _env() -> dict[str, str]:
    names = _WINDOWS_ENV if sys.platform == "win32" else _POSIX_ENV
    return {k: os.environ[k] for k in names if k in os.environ}


def worker_argv(limits: Limits) -> list[str]:
    options = {
        "pages": limits.max_pdf_pages,
        "chars": limits.max_body_chars,
        "stream-bytes": limits.pdf_stream_bytes,
        "memory": limits.pdf_worker_memory_bytes,
        "input-bytes": limits.max_attachment_bytes,
    }
    return isolated_module_argv(
        WORKER_MODULE, [arg for name, value in options.items() for arg in (f"--{name}", str(value))]
    )


def run_bounded(
    argv: Sequence[str],
    data: bytes,
    *,
    deadline: float,
    memory_bytes: int,
    stdout_cap: int,
) -> RunResult:
    """Run ``argv`` with ``data`` on stdin and return within ``deadline`` plus a short grace."""
    result = subproc_run_bounded(
        argv,
        env=_env(),
        cwd=Path(tempfile.gettempdir()),
        deadline=deadline,
        stdout_cap=stdout_cap,
        stderr_cap=0,
        stdin_data=data,
        stderr_must_end=False,
        memory_bytes=memory_bytes,
        job_required=False,
    )
    status: Status = "output_exceeded" if result.status == "limit_exceeded" else result.status
    return RunResult(status, result.returncode, result.stdout, result.job_failed)


def _failed(kind: NoteKind, limit: str | None = None) -> PdfText:
    return PdfText(None, False, (Note(kind, limit),))


def _notes(raw: object) -> tuple[Note, ...] | None:
    if not isinstance(raw, list) or len(raw) > PDF_MAX_NOTES:
        return None
    notes: list[Note] = []
    for item in raw:
        if not isinstance(item, list) or len(item) != 2:
            return None
        kind, limit = item
        if kind not in _NOTE_KINDS:
            return None
        if limit is not None and not (isinstance(limit, str) and _LIMIT_ID.fullmatch(limit)):
            return None
        notes.append(Note(kind, limit))
    return tuple(notes)


def parse_result(stdout: bytes, limits: Limits) -> PdfText:
    """Validate the worker's JSON; anything else is ``part_failed``."""
    try:
        body = json.loads(stdout)
    except (ValueError, RecursionError):
        return _failed("part_failed")
    if not isinstance(body, dict) or body.get("v") != RESULT_VERSION:
        return _failed("part_failed")
    text, truncated, notes = body.get("text"), body.get("truncated"), _notes(body.get("notes"))
    if not isinstance(text, str) or not isinstance(truncated, bool) or notes is None:
        return _failed("part_failed")
    capped = truncate_chars(text, limits.max_body_chars)
    if capped.truncated:
        notes = (*notes, Note("limit_exceeded", "L-03"))
    kept = capped.text.encode("utf-8", "replace").decode("utf-8")
    return PdfText(kept if kept or not notes else None, truncated or capped.truncated, notes)


def _interpret(result: RunResult, limits: Limits) -> PdfText:
    if result.status == "timeout":
        return _failed("limit_exceeded", "L-10")
    if result.status == "output_exceeded":
        return _failed("limit_exceeded", "L-03")
    if result.returncode != 0:
        return _failed("part_failed")
    return parse_result(result.stdout, limits)


def _noting(text: PdfText, job_failed: bool) -> PdfText:
    if not (job_failed or cap_unenforced_here()):
        return text
    if any(n.kind == "memory_cap_unavailable" for n in text.notes):
        return text
    return PdfText(text.text, text.truncated, (*text.notes, Note("memory_cap_unavailable")))


def extract_pdf(
    data: bytes, limits: Limits = _DEFAULT_LIMITS, *, argv: Sequence[str] | None = None
) -> PdfText:
    """Extract the text of a PDF in the worker; never raises."""
    try:
        if len(data) > limits.max_attachment_bytes:
            return _failed("limit_exceeded", "L-08")
        result = run_bounded(
            argv if argv is not None else worker_argv(limits),
            data,
            deadline=float(limits.pdf_worker_seconds),
            memory_bytes=limits.pdf_worker_memory_bytes,
            stdout_cap=_MAX_CHAR_BYTES * limits.max_body_chars + PDF_RESULT_OVERHEAD_BYTES,
        )
        return _noting(_interpret(result, limits), result.job_failed)
    except Exception:  # per-part fault isolation
        return _failed("part_failed")
