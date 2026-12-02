"""Test doubles for the guard mixin: no network, so the same code runs on every minor."""

from __future__ import annotations

import base64
import functools
import gc
import imaplib
import io
import re
import socket
import ssl
import traceback
import types
from collections import deque
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from mailferret.imap.caps import default_caps
from mailferret.imap.guard import GuardMixin, _State
from mailferret.limits import Limits


class _MemoryIO(imaplib.IMAP4):
    """Bytes in, bytes out; stands where imaplib's socket I/O is, below the mixin."""

    sent: list[bytes]
    incoming: list[bytes]
    reads: list[int]

    def send(self, data: bytes) -> None:
        self.sent.append(bytes(data))

    def readline(self) -> bytes:
        return self.incoming.pop(0)

    def read(self, size: int) -> bytes:
        self.reads.append(size)
        data = self.incoming.pop(0)
        return data[:size]


class Sink(GuardMixin, _MemoryIO):
    """A guarded ``IMAP4`` that never connects."""


def make_sink(
    limits: Limits | None = None, incoming: list[bytes] | None = None, *, greeting: bool = True
) -> Sink:
    limits = limits or Limits()
    imap = Sink.__new__(Sink)
    imap._mf = _State(limits=limits, caps=default_caps(limits))
    imap.sent = []
    imap.reads = []
    imap.incoming = list(incoming or [])
    imap.tagpre = b"A"
    imap.tagnum = 0
    imap.tagged_commands = {}
    imap.untagged_responses = {}
    imap._encoding = "ascii"
    imap.tagre = re.compile(rb"(?P<tag>A\d+) (?P<type>[A-Z]+) (?P<data>.*)", re.ASCII)
    imap._mode_ascii()
    imap._idle_capture = False
    imap._idle_responses = []
    imap._cmd_log_len = 10
    imap._cmd_log_idx = 0
    imap._cmd_log = {}
    imap.tagged_commands = {}
    if greeting:
        imap._mf.lines_read = 1
    return imap


def arm(imap: Sink) -> bytes:
    """What imapclient does first: take a tag."""
    tag: bytes = imap._new_tag()
    return tag


def line(tag: bytes, text: bytes) -> bytes:
    return tag + b" " + text


def dead(imap: Any) -> bool:
    return bool(imap.discarded)


def secret_forms(password: str, user: str) -> list[bytes]:
    plain = password.encode()
    sasl = b"\0" + user.encode() + b"\0" + plain
    return [
        plain,
        repr(password).encode(),
        base64.b64encode(plain),
        base64.b64encode(sasl),
        base64.b64encode(user.encode() + b"\0" + plain),
    ]


def _is_io(obj: object) -> bool:
    return isinstance(obj, io.IOBase | socket.socket | ssl.SSLObject | ssl.SSLContext)


def strings(root: object, skip: tuple[type, ...] = ()) -> Iterator[bytes]:
    """Every str and bytes reachable from ``root``'s attributes, containers and instances.

    ``skip`` names holders that keep the secret by design (a credential store), not walked into.
    """
    seen: set[int] = set()
    queue: deque[Any] = deque([root])
    while queue:
        obj = queue.popleft()
        if id(obj) in seen:
            continue
        seen.add(id(obj))
        if isinstance(obj, bytes | bytearray):
            yield bytes(obj)
        elif isinstance(obj, str):
            yield obj.encode("utf-8", "replace")
        elif isinstance(obj, dict):
            queue.extend(obj.keys())
            queue.extend(obj.values())
        elif isinstance(obj, list | tuple | set | frozenset | deque):
            queue.extend(obj)
        elif isinstance(obj, types.MethodType):
            queue.extend((obj.__self__, obj.__func__))
        elif isinstance(obj, types.BuiltinMethodType | types.MethodWrapperType):
            if not isinstance(obj.__self__, types.ModuleType):
                queue.append(obj.__self__)
        elif isinstance(obj, types.FunctionType):
            queue.extend(obj.__closure__ or ())
            queue.extend(obj.__defaults__ or ())
            queue.extend((obj.__kwdefaults__ or {}).values())
        elif isinstance(obj, functools.partial):
            queue.extend((obj.func, *obj.args, *obj.keywords.values()))
        elif isinstance(obj, types.CellType):
            if obj.cell_contents is not None:
                queue.append(obj.cell_contents)
        elif _is_io(obj) or isinstance(obj, (type, types.ModuleType, *skip)):
            continue
        else:
            if hasattr(obj, "__dict__"):
                queue.extend(vars(obj).values())
            for cls in type(obj).__mro__:
                queue.extend(
                    getattr(obj, name)
                    for name in getattr(cls, "__slots__", ())
                    if hasattr(obj, name)
                )


def holds_secret(root: object, password: str, user: str, skip: tuple[type, ...] = ()) -> bool:
    haystack = list(strings(root, skip))
    return any(form in text for form in secret_forms(password, user) for text in haystack)


def _chain(err: BaseException) -> list[BaseException]:
    seen: list[BaseException] = []
    pending: list[BaseException | None] = [err]
    while pending:
        current = pending.pop()
        if current is None or any(current is other for other in seen):
            continue
        seen.append(current)
        pending += [current.__cause__, current.__context__]
    return seen


def frames_under(err: BaseException, root: Path) -> list[types.FrameType]:
    """Traceback frames of ``err`` and its cause/context chain whose file is under ``root``."""
    return [
        frame
        for link in _chain(err)
        for frame, _ in traceback.walk_tb(link.__traceback__)
        if Path(frame.f_code.co_filename).is_relative_to(root)
    ]


def assert_frames_clean(
    err: BaseException, root: Path, password: str, user: str, skip: tuple[type, ...] = ()
) -> list[types.FrameType]:
    """No frame of the traceback chain under ``root`` holds the secret in any local."""
    frames = frames_under(err, root)
    assert frames
    for frame in frames:
        leaked = [
            name
            for name, value in frame.f_locals.items()
            if holds_secret(value, password, user, skip)
        ]
        assert not leaked, (frame.f_code.co_filename, frame.f_code.co_name, leaked)
    return frames


def live_run_frames_holding(path_part: str, password: str, user: str) -> list[types.FrameType]:
    """Frames of ``_run`` in a file matching ``path_part`` that gc still tracks and that hold it."""
    return [
        obj
        for obj in gc.get_objects()
        if isinstance(obj, types.FrameType)
        and obj.f_code.co_name == "_run"
        and path_part in obj.f_code.co_filename
        and any(holds_secret(value, password, user) for value in obj.f_locals.values())
    ]


def live_run_frames(path_part: str) -> list[types.FrameType]:
    """Frames of ``_run`` in a file matching ``path_part`` that gc still tracks."""
    return [
        obj
        for obj in gc.get_objects()
        if isinstance(obj, types.FrameType)
        and obj.f_code.co_name == "_run"
        and path_part in obj.f_code.co_filename
    ]
