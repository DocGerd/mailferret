"""T-02: no secret outlives its LOGIN inside the IMAP object (imaplib's command-log ring)."""

from __future__ import annotations

import contextlib
import functools
import gc
import traceback
from pathlib import Path
from typing import Any

import pytest

from mailferret import imap as imap_package
from mailferret.imap import CommandCaps, LimitBreach, ReadOnlyViolation
from mailferret.imap import guard as guard_module
from mailferret.imap.errors import LoginInputRefused, SessionError, SessionTimeout
from mailferret.imap.session import _Credentials
from mailferret.limits import KIB
from tests.support.imap_fake import FakeImapServer, Literal, ReadLine
from tests.unit.imap.conftest import Opener
from tests.unit.imap.support import (
    _chain,
    assert_frames_clean,
    frames_under,
    holds_secret,
    live_run_frames,
    live_run_frames_holding,
    strings,
)

OK = "{tag} OK done\r\n"
USER = "user@example.com"
PASSWORD = "pw-CANARY-7f3a"  # noqa: S105  # pii-check: ignore


def _assert_clean(imap: Any) -> None:
    assert not holds_secret(imap, PASSWORD, USER)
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

    assert any(PASSWORD.encode() in text for text in strings(Holder()))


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


_IMAP_DIR = Path(imap_package.__file__).parent


def _frames_clean(err: BaseException) -> None:
    assert_frames_clean(err, _IMAP_DIR, PASSWORD, USER)


def test_the_frame_walk_finds_a_secret_held_by_a_closure_or_a_slot() -> None:
    class Slotted:
        __slots__ = ("secret",)

        def __init__(self) -> None:
            self.secret = PASSWORD

    def make() -> Any:
        password = PASSWORD
        return lambda: password

    assert any(PASSWORD.encode() in text for text in strings({"call": make()}))
    assert any(PASSWORD.encode() in text for text in strings(Slotted()))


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
        return any(PASSWORD.encode() in text for text in strings(root))

    assert reaches([Authenticator().process])
    assert reaches(functools.partial(print, PASSWORD))
    assert reaches(functools.partial(print, secret=PASSWORD))
    assert reaches(Callable_())
    assert reaches([PASSWORD.encode])
    assert reaches([[PASSWORD].copy])
    assert not reaches([len, print])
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
    _frames_clean(_rejected(session, method))


@pytest.mark.parametrize("method", ["login", "plain_login"])
def test_a_login_on_an_expired_session_leaves_the_secret_in_no_frame_of_its_traceback(
    server: FakeImapServer, opener: Opener, method: str
) -> None:
    session = opener(server)
    session.expire()
    _frames_clean(_rejected(session, method))


@pytest.mark.parametrize(("method", "_why", "user", "password"), _REFUSED)
def test_a_refused_login_input_leaves_the_secret_in_no_frame_of_its_traceback(
    server: FakeImapServer, opener: Opener, method: str, _why: str, user: Any, password: Any
) -> None:
    session = opener(server)
    with pytest.raises(LoginInputRefused) as err:
        getattr(session, method)(user, password)
    _frames_clean(err.value)


def test_the_credential_holder_gives_the_pair_out_once() -> None:
    held = _Credentials(USER, PASSWORD)
    assert held.take() == (USER, PASSWORD)
    with pytest.raises(LoginInputRefused):
        held.take()
    assert not any(PASSWORD.encode() in text for text in strings(held))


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


class _Interrupt(BaseException):
    pass


class _BrokenSocket:
    """Passes ``sendall`` through until the call numbered ``fail_on``, which raises."""

    def __init__(self, sock: Any, fail_on: int) -> None:
        self._sock = sock
        self._left = fail_on

    def sendall(self, data: bytes) -> None:
        if self._left == 0:
            raise _Interrupt
        self._left -= 1
        self._sock.sendall(data)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sock, name)


@pytest.mark.parametrize(("method", "fail_on"), [("login", 0), ("plain_login", 1)])
def test_a_login_cut_short_by_a_base_exception_leaves_no_secret_in_the_guard_frames(
    server: FakeImapServer, opener: Opener, method: str, fail_on: int
) -> None:
    server.on("AUTHENTICATE", [b"+ \r\n", ReadLine(), OK])
    session = opener(server)
    session._imap.sock = _BrokenSocket(session._imap.sock, fail_on)
    with pytest.raises(_Interrupt) as err:
        getattr(session, method)(USER, PASSWORD)
    guard_frames = [
        frame
        for frame in frames_under(err.value, _IMAP_DIR)
        if frame.f_code.co_filename == guard_module.__file__
    ]
    assert {"_command", "send"} <= {frame.f_code.co_name for frame in guard_frames}
    for frame in guard_frames:
        leaked = [
            name for name, value in frame.f_locals.items() if holds_secret(value, PASSWORD, USER)
        ]
        assert not leaked, (frame.f_code.co_name, leaked)


def _all_frames(err: BaseException) -> list[Any]:
    return [frame for link in _chain(err) for frame, _ in traceback.walk_tb(link.__traceback__)]


def _assert_no_frame_holds_it(err: BaseException) -> None:
    frames = _all_frames(err)
    assert any("imapclient" in f.f_code.co_filename for f in frames)
    for frame in frames:
        leaked = [
            name for name, value in frame.f_locals.items() if holds_secret(value, PASSWORD, USER)
        ]
        assert not leaked, (frame.f_code.co_filename, frame.f_code.co_name, leaked)


@pytest.mark.parametrize("method", ["login", "plain_login"])
def test_the_library_frames_of_a_rejected_login_are_cleared(
    server: FakeImapServer, opener: Opener, method: str
) -> None:
    server.on("LOGIN", ["{tag} NO nope\r\n"])
    server.on("AUTHENTICATE", [b"+ \r\n", ReadLine(), "{tag} NO nope\r\n"])
    session = opener(server)
    caught: list[BaseException] = []
    classify = session._classify

    def record(exc: Exception, *, login: bool, sent: bool) -> SessionError:
        caught.append(exc)
        return classify(exc, login=login, sent=sent)

    session._classify = record  # type: ignore[method-assign]
    failure = _rejected(session, method)
    assert len(caught) == 1
    _assert_no_frame_holds_it(caught[0])
    assert failure.__cause__ is None
    assert failure.__context__ is None


@pytest.mark.parametrize(("method", "fail_on"), [("login", 0), ("plain_login", 1)])
def test_the_library_frames_of_an_interrupted_login_are_cleared(
    server: FakeImapServer, opener: Opener, method: str, fail_on: int
) -> None:
    server.on("AUTHENTICATE", [b"+ \r\n", ReadLine(), OK])
    session = opener(server)
    session._imap.sock = _BrokenSocket(session._imap.sock, fail_on)
    with pytest.raises(_Interrupt) as err:
        getattr(session, method)(USER, PASSWORD)
    _assert_no_frame_holds_it(err.value)


@pytest.mark.parametrize("method", ["login", "plain_login"])
def test_a_rejected_login_leaves_no_run_frame_alive_without_a_gc_pass(
    server: FakeImapServer, opener: Opener, method: str
) -> None:
    server.on("LOGIN", ["{tag} NO nope\r\n"])
    server.on("AUTHENTICATE", [b"+ \r\n", ReadLine(), "{tag} NO nope\r\n"])
    session = opener(server)
    gc.collect()
    gc.disable()
    try:
        with contextlib.suppress(SessionError):
            getattr(session, method)(USER, PASSWORD)
        assert live_run_frames_holding("session.py", PASSWORD, USER) == []
    finally:
        gc.enable()


def _leaky(secret: str) -> None:
    held = secret
    raise ValueError(len(held))


def _raise_group(base: bool) -> None:
    inner: ValueError | None = None
    try:
        _leaky(PASSWORD)
    except ValueError as err:
        inner = err
    assert inner is not None
    if base:
        raise BaseExceptionGroup("group", [inner, _Interrupt()])
    raise ExceptionGroup("group", [inner])


def _inner_frames_hold_nothing(group: BaseException) -> None:
    assert isinstance(group, BaseExceptionGroup)
    frames = [
        frame
        for member in group.exceptions
        for frame, _ in traceback.walk_tb(member.__traceback__)
        if frame.f_code.co_name == "_leaky"
    ]
    assert frames
    for frame in frames:
        assert not holds_secret(dict(frame.f_locals), PASSWORD, USER)


def test_the_frames_of_an_exception_group_members_are_cleared(
    server: FakeImapServer, opener: Opener
) -> None:
    session = opener(server)
    caught: list[BaseException] = []
    classify = session._classify

    def record(exc: Exception, *, login: bool, sent: bool) -> SessionError:
        caught.append(exc)
        return classify(exc, login=login, sent=sent)

    session._classify = record  # type: ignore[method-assign]
    with pytest.raises(SessionError):
        session._run(None, lambda _c: _raise_group(False))
    assert len(caught) == 1
    _inner_frames_hold_nothing(caught[0])


def test_the_members_of_a_base_exception_group_are_cleared_on_the_interrupt_path(
    server: FakeImapServer, opener: Opener
) -> None:
    session = opener(server)
    with pytest.raises(BaseExceptionGroup) as err:
        session._run(None, lambda _c: _raise_group(True))
    _inner_frames_hold_nothing(err.value)


def test_a_classify_that_raises_still_clears_the_library_frames(
    server: FakeImapServer, opener: Opener
) -> None:
    server.on("LOGIN", ["{tag} NO nope\r\n"])
    session = opener(server)
    caught: list[BaseException] = []

    def broken(exc: Exception, *, login: bool, sent: bool) -> SessionError:
        caught.append(exc)
        raise RuntimeError

    session._classify = broken  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        session.login(USER, PASSWORD)
    assert len(caught) == 1
    _assert_no_frame_holds_it(caught[0])
    assert not session.usable


def _fail_limit(session: Any, server: FakeImapServer) -> None:
    server.on("EXAMINE", [b"* 3 EXISTS\r\n", OK])
    server.on("UID FETCH", [Literal(2 * KIB, prefix=b"* 1 FETCH (UID 1 BODY[] "), OK])
    session.login(USER, PASSWORD)
    session.examine("INBOX")
    caps = CommandCaps(literal_cap=KIB, total=10**9, limit="L-02", line_total=10**9)
    session.fetch([1], ["BODY.PEEK[]"], caps=caps)


def _timed_out(secret: str) -> None:
    held = secret
    raise TimeoutError(len(held))


def _fail_timeout(session: Any, server: FakeImapServer) -> None:
    session._run(None, lambda _c: _timed_out(PASSWORD))


def _fail_interrupt(session: Any, server: FakeImapServer) -> None:
    session._imap.sock = _BrokenSocket(session._imap.sock, 0)
    session.login(USER, PASSWORD)


def _fail_group(session: Any, server: FakeImapServer) -> None:
    session._run(None, lambda _c: _raise_group(False))


def _fail_base_group(session: Any, server: FakeImapServer) -> None:
    session._run(None, lambda _c: _raise_group(True))


def test_a_timeout_raised_inside_the_call_takes_the_classify_path(
    server: FakeImapServer, opener: Opener
) -> None:
    session = opener(server)
    caught: list[BaseException] = []
    classify = session._classify

    def record(exc: Exception, *, login: bool, sent: bool) -> SessionError:
        caught.append(exc)
        return classify(exc, login=login, sent=sent)

    session._classify = record  # type: ignore[method-assign]
    try:
        with pytest.raises(SessionTimeout):
            _fail_timeout(session, server)
    finally:
        session._classify = classify
    assert not session.usable
    assert len(caught) == 1
    frames = [f for f, _ in traceback.walk_tb(caught[0].__traceback__)]
    assert "_timed_out" in {f.f_code.co_name for f in frames}
    for frame in frames:
        assert not holds_secret(dict(frame.f_locals), PASSWORD, USER)


@pytest.mark.parametrize(
    "fail",
    [_fail_limit, _fail_timeout, _fail_interrupt, _fail_group, _fail_base_group],
    ids=lambda f: f.__name__,
)
def test_no_run_frame_stays_alive_without_a_gc_pass_after_a_failure(
    server: FakeImapServer, opener: Opener, fail: Any
) -> None:
    session = opener(server)
    gc.collect()
    gc.disable()
    try:
        before = live_run_frames("session.py")
        with contextlib.suppress(BaseException):
            fail(session, server)
        left = [f for f in live_run_frames("session.py") if all(f is not b for b in before)]
        assert left == []
    finally:
        gc.enable()
