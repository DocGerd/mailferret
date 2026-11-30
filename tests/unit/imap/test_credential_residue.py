"""T-02: no secret outlives its LOGIN inside the IMAP object (imaplib's command-log ring)."""

from __future__ import annotations

import base64
import io
import socket
import ssl
import traceback
from collections import deque
from collections.abc import Iterator
from typing import Any

import pytest

from mailferret.imap import CommandCaps, LimitBreach, ReadOnlyViolation
from mailferret.imap.errors import SessionError
from mailferret.limits import KIB
from tests.support.imap_fake import FakeImapServer, Literal
from tests.unit.imap.conftest import Opener

OK = "{tag} OK done\r\n"
USER = "user@example.com"
PASSWORD = "pw-CANARY-7f3a"  # noqa: S105  # pii-check: ignore


def _forms(password: str, user: str) -> list[bytes]:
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


def _strings(root: object) -> Iterator[bytes]:
    """Every str and bytes reachable from ``root``'s attributes, containers and instances."""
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
        elif hasattr(obj, "__dict__") and not callable(obj) and not _is_io(obj):
            queue.extend(vars(obj).values())


def _assert_clean(imap: Any) -> None:
    haystack = list(_strings(imap))
    for form in _forms(PASSWORD, USER):
        assert not any(form in text for text in haystack), form
    if hasattr(imap, "_cmd_log"):
        assert imap._cmd_log == {}


@pytest.mark.parametrize("method", ["login", "plain_login"])
def test_the_password_is_nowhere_in_the_imap_object_after_login_and_examine(
    server: FakeImapServer, opener: Opener, method: str
) -> None:
    server.on("EXAMINE", [b"* 3 EXISTS\r\n", OK])
    session = opener(server)
    _assert_clean(session._imap)
    getattr(session, method)(USER, PASSWORD)
    _assert_clean(session._imap)
    session.examine("INBOX")
    session.noop()
    _assert_clean(session._imap)
    _assert_clean(session._client)


def test_the_walk_would_find_a_secret_it_is_looking_for() -> None:
    class Holder:
        def __init__(self) -> None:
            self.ring = {0: (f"> {'A1 LOGIN u ' + PASSWORD!r}", 0.0)}

    assert any(PASSWORD.encode() in text for text in _strings(Holder()))


def test_a_rejected_login_leaves_no_secret_either(server: FakeImapServer, opener: Opener) -> None:
    server.on("LOGIN", ["{tag} NO nope\r\n"])
    session = opener(server)
    with pytest.raises(SessionError):
        session.login(USER, PASSWORD)
    _assert_clean(session._imap)


_LIBRARY_FILES = ("imaplib.py", "imapclient", "guard.py", "grammar.py")


def _library_frames(err: BaseException) -> list[str]:
    return [
        frame.f_code.co_filename
        for frame, _ in traceback.walk_tb(err.__traceback__)
        if any(name in frame.f_code.co_filename for name in _LIBRARY_FILES)
    ]


def _assert_scrubbed(err: SessionError) -> None:
    assert _library_frames(err) == []
    assert err.__cause__ is None
    assert err.__context__ is None


def test_a_gate_refusal_carries_no_library_frame(server: FakeImapServer, opener: Opener) -> None:
    session = opener(server)

    def login_line_with_a_break(client: Any) -> None:
        imap = client._imap
        tag = imap._new_tag()
        imap.send(tag + f' LOGIN "{USER}" "{PASSWORD}\r\nA9 NOOP"\r\n'.encode())

    with pytest.raises(ReadOnlyViolation) as err:
        session._run(None, login_line_with_a_break, login=True)
    _assert_scrubbed(err.value)
    assert (err.value.code, err.value.reason) == ("read_only_violation", "line_break_in_command")
    assert not session.usable


def test_a_limit_breach_carries_no_library_frame(server: FakeImapServer, opener: Opener) -> None:
    server.on("EXAMINE", [b"* 3 EXISTS\r\n", OK])
    server.on("UID FETCH", [Literal(2 * KIB, prefix=b"* 1 FETCH (UID 1 BODY[] "), OK])
    session = opener(server)
    session.login(USER, PASSWORD)
    session.examine("INBOX")
    caps = CommandCaps(literal_cap=KIB, total=10**9, limit="L-02", line_total=10**9)
    with pytest.raises(LimitBreach) as err:
        session.fetch([1], ["BODY.PEEK[]"], caps=caps)
    _assert_scrubbed(err.value)
    assert (err.value.kind, err.value.limit, err.value.code) == (
        "literal_over_cap",
        "L-02",
        "limit_exceeded",
    )
