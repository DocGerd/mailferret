"""T-02: the secret is in no frame of the traceback chain, on every exit of the login path."""

from __future__ import annotations

from pathlib import Path

import pytest

import mailferret
from mailferret.auth import AuthFailed
from mailferret.credentials import CredentialRejected
from mailferret.credentials.memory import MemoryBackend
from mailferret.imap import DeadlineExceeded, ReadOnlySession
from mailferret.limits import Limits
from tests.support.imap_fake import FakeImapServer, ReadLine, Stall
from tests.unit.auth.conftest import BASE, LOGIN, NON_ASCII, PASSWORD, Maker, Rig
from tests.unit.imap.support import assert_frames_clean

SRC = Path(mailferret.__file__).parent
PLAIN_OFFERED = [*BASE, "AUTH=PLAIN"]
_HOLDERS = (MemoryBackend, FakeImapServer)
NO = "{tag} NO [AUTHENTICATIONFAILED] server-detail\r\n"


class _Interrupt(BaseException):
    pass


def _failure(rig: Rig, limits: Limits | None = None) -> BaseException:
    with pytest.raises(BaseException) as err:
        rig.pool(limits=limits).call(lambda s: s.noop())
    return err.value


def _assert_clean(err: BaseException, secret: str) -> None:
    frames = assert_frames_clean(err, SRC, secret, LOGIN, skip=_HOLDERS)
    assert str(SRC / "auth" / "password.py") in {f.f_code.co_filename for f in frames}


def _reject(rig: Rig) -> None:
    rig.server.on("LOGIN", [NO])
    rig.server.on("AUTHENTICATE", [b"+ \r\n", ReadLine(), NO])


@pytest.mark.parametrize(
    "caps", [BASE, [*BASE, "LOGINDISABLED", "AUTH=PLAIN"]], ids=["login", "plain"]
)
def test_a_rejected_login_leaves_the_secret_in_no_frame(make_rig: Maker, caps: list[str]) -> None:
    rig = make_rig(caps)
    _reject(rig)
    err = _failure(rig)
    assert isinstance(err, AuthFailed)
    _assert_clean(err, PASSWORD)


def test_a_login_only_server_refusing_a_non_ascii_secret_leaves_it_in_no_frame(
    make_rig: Maker,
) -> None:
    rig = make_rig(BASE, secret=NON_ASCII)
    err = _failure(rig)
    assert isinstance(err, AuthFailed)
    assert err.reason == "needs_plain"
    _assert_clean(err, NON_ASCII)


@pytest.mark.parametrize("secret", ["", f"{PASSWORD}\r\n"], ids=["empty", "line-break"])
def test_a_secret_the_gate_refuses_leaves_it_in_no_frame(make_rig: Maker, secret: str) -> None:
    rig = make_rig(PLAIN_OFFERED, secret=secret)
    err = _failure(rig)
    assert isinstance(err, CredentialRejected)
    _assert_clean(err, PASSWORD)


def test_a_deadline_during_login_leaves_the_secret_in_no_frame(make_rig: Maker) -> None:
    rig = make_rig(PLAIN_OFFERED)
    rig.server.on("LOGIN", [Stall()])
    err = _failure(rig, Limits(tool_deadline_seconds=1))
    assert isinstance(err, DeadlineExceeded)
    _assert_clean(err, PASSWORD)


@pytest.mark.parametrize("method", ["login", "plain_login"])
def test_a_base_exception_out_of_login_leaves_the_secret_in_no_frame(
    make_rig: Maker, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    rig = make_rig(
        [*BASE, "AUTH=PLAIN"] if method == "login" else [*BASE, "LOGINDISABLED", "AUTH=PLAIN"]
    )

    def interrupted(self: ReadOnlySession, *args: object) -> None:
        raise _Interrupt

    monkeypatch.setattr(ReadOnlySession, method, interrupted)
    err = _failure(rig)
    assert isinstance(err, _Interrupt)
    _assert_clean(err, PASSWORD)


def test_a_failure_registering_the_secret_leaves_it_in_no_frame(
    make_rig: Maker, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make_rig(PLAIN_OFFERED)

    def refuse(*args: object) -> None:
        raise RuntimeError("redaction unavailable")

    monkeypatch.setattr("mailferret.auth.password.register_secret", refuse)
    err = _failure(rig)
    assert isinstance(err, RuntimeError)
    _assert_clean(err, PASSWORD)
