"""T-02: no secret outlives its LOGIN inside the IMAP object (imaplib's command-log ring)."""

from __future__ import annotations

import base64
import functools
import io
import socket
import ssl
import traceback
import types
from collections import deque
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mailferret.imap import CommandCaps, LimitBreach, ReadOnlyViolation
from mailferret.imap.errors import LoginInputRefused, SessionError
from mailferret.imap.session import _Credentials
from mailferret.limits import KIB
from tests.support.imap_fake import FakeImapServer, Literal, ReadLine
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
        elif isinstance(obj, types.MethodType):
            queue.extend((obj.__self__, obj.__func__))
        elif isinstance(obj, types.FunctionType):
            queue.extend(obj.__closure__ or ())
            queue.extend(obj.__defaults__ or ())
            queue.extend((obj.__kwdefaults__ or {}).values())
        elif isinstance(obj, functools.partial):
            queue.extend((obj.func, *obj.args, *obj.keywords.values()))
        elif isinstance(obj, types.CellType):
            if obj.cell_contents is not None:
                queue.append(obj.cell_contents)
        elif _is_io(obj) or isinstance(obj, type | types.ModuleType):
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


def _mailferret_frames(err: BaseException) -> list[types.FrameType]:
    return [
        frame
        for frame, _ in traceback.walk_tb(err.__traceback__)
        if Path(frame.f_code.co_filename).parts[-3:-1] == ("mailferret", "imap")
    ]


def _assert_frames_clean(err: BaseException) -> None:
    frames = _mailferret_frames(err)
    assert frames
    for frame in frames:
        haystack = list(_strings(dict(frame.f_locals)))
        for form in _forms(PASSWORD, USER):
            assert not any(form in text for text in haystack), (frame.f_code.co_name, form)


def test_the_frame_walk_finds_a_secret_held_by_a_closure_or_a_slot() -> None:
    class Slotted:
        __slots__ = ("secret",)

        def __init__(self) -> None:
            self.secret = PASSWORD

    def make() -> Any:
        password = PASSWORD
        return lambda: password

    assert any(PASSWORD.encode() in text for text in _strings({"call": make()}))
    assert any(PASSWORD.encode() in text for text in _strings(Slotted()))


def test_the_walk_follows_bound_methods_partials_and_other_callables() -> None:
    class Authenticator:
        def __init__(self) -> None:
            held = PASSWORD  # pii-check: ignore
            self.authobject = lambda _: held

        def process(self, data: bytes) -> str:
            return str(self.authobject(data))

    class Callable_:
        def __init__(self) -> None:
            self.secret = PASSWORD

        def __call__(self) -> None: ...

    def reaches(root: object) -> bool:
        return any(PASSWORD.encode() in text for text in _strings(root))

    assert reaches([Authenticator().process])
    assert reaches(functools.partial(print, PASSWORD))
    assert reaches(functools.partial(print, secret=PASSWORD))
    assert reaches(Callable_())
    cycle: list[Any] = []
    cycle.append(cycle)
    assert not reaches(cycle)


def _rejected(session: Any, method: str) -> SessionError:
    with pytest.raises(SessionError) as err:
        getattr(session, method)(USER, PASSWORD)
    return err.value


_REFUSED = [
    ("login", "non-ASCII", USER, PASSWORD + "\u00e9"),
    ("login", "non-str", USER, PASSWORD.encode()),
    ("login", "non-str user", USER.encode(), PASSWORD),
    ("plain_login", "non-str", USER, PASSWORD.encode()),
    ("plain_login", "non-str user", USER.encode(), PASSWORD),
]


@pytest.mark.parametrize("method", ["login", "plain_login"])
def test_a_rejected_login_leaves_the_secret_in_no_frame_of_its_traceback(
    server: FakeImapServer, opener: Opener, method: str
) -> None:
    server.on("LOGIN", ["{tag} NO nope\r\n"])
    server.on("AUTHENTICATE", [b"+ \r\n", ReadLine(), "{tag} NO nope\r\n"])
    session = opener(server)
    _assert_frames_clean(_rejected(session, method))


@pytest.mark.parametrize("method", ["login", "plain_login"])
def test_a_login_on_an_expired_session_leaves_the_secret_in_no_frame_of_its_traceback(
    server: FakeImapServer, opener: Opener, method: str
) -> None:
    session = opener(server)
    session.expire()
    _assert_frames_clean(_rejected(session, method))


@pytest.mark.parametrize(("method", "_why", "user", "password"), _REFUSED)
def test_a_refused_login_input_leaves_the_secret_in_no_frame_of_its_traceback(
    server: FakeImapServer, opener: Opener, method: str, _why: str, user: Any, password: Any
) -> None:
    session = opener(server)
    with pytest.raises(LoginInputRefused) as err:
        getattr(session, method)(user, password)
    _assert_frames_clean(err.value)


def test_the_credential_holder_gives_the_pair_out_once() -> None:
    held = _Credentials(USER, PASSWORD)
    assert held.take() == (USER, PASSWORD)
    with pytest.raises(LoginInputRefused):
        held.take()
    assert not any(PASSWORD.encode() in text for text in _strings(held))


def test_a_cleared_credential_holder_gives_nothing_out() -> None:
    held = _Credentials(USER, PASSWORD)
    held.clear()
    with pytest.raises(LoginInputRefused):
        held.take()


def test_a_login_cut_short_by_the_deadline_leaves_no_secret_on_the_literal(
    server: FakeImapServer, opener: Opener
) -> None:
    session = opener(server)
    imap = session._imap
    arm_caps = imap.arm_caps

    def arm_then_expire(caps: CommandCaps) -> None:
        arm_caps(caps)
        session.expire()

    imap.arm_caps = arm_then_expire
    with pytest.raises(SessionError):
        session.plain_login(USER, PASSWORD)
    assert imap.literal is None
    _assert_clean(imap)
