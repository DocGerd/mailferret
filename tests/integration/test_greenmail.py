"""GreenMail-backed checks (V2). CONDSTORE, ESEARCH and STARTTLS faults live on the fake server."""

from __future__ import annotations

import imaplib
import re
import socket
import ssl
from pathlib import Path

import pytest

from mailferret.auth import AuthMarkers, PasswordAuth, guard_connect
from mailferret.credentials import EntryKey, Secret
from mailferret.credentials.memory import MemoryBackend
from mailferret.imap import ConnectError, TlsMode, build_context
from mailferret.imap import connect as mf_connect
from mailferret.imap.lifecycle import AccountSession
from mailferret.limits import Limits
from tests.fixtures.corpus import committed
from tests.integration.conftest import (
    ACCOUNTS,
    HOST,
    Greenmail,
)

ALICE = "alice@example.com"
BOB = "bob@example.com"
CONTROL_MESSAGE = (
    b"From: a@example.com\r\nTo: alice@example.com\r\nSubject: control\r\n\r\nbody\r\n"
)


def _flags(conn: imaplib.IMAP4, uid_range: str = "1:*") -> list[bytes]:
    _, data = conn.fetch(uid_range, "(FLAGS)")
    return [d for d in data if isinstance(d, bytes)]


def test_ca_file_required_and_sufficient(greenmail: Greenmail) -> None:
    """T-07: verification fails without the CA and passes with it, through the context builder."""
    with pytest.raises(ssl.SSLCertVerificationError):
        greenmail.connect(trusted=False)
    with pytest.raises(ConnectError) as err:
        mf_connect(HOST, greenmail.imaps_port, TlsMode.IMPLICIT, limits=Limits())
    assert err.value.code == "tls_verify_failed"
    mf_connect(
        HOST, greenmail.imaps_port, TlsMode.IMPLICIT, ca_file=greenmail.ca_file, limits=Limits()
    ).close()
    conn = greenmail.connect()
    try:
        assert conn.login(ALICE, ACCOUNTS[ALICE])[0] == "OK"
    finally:
        conn.logout()


def test_hostname_mismatch_rejected(greenmail: Greenmail) -> None:
    """T-07: the CA is trusted but the certificate does not cover this name."""
    with (
        pytest.raises(ssl.SSLCertVerificationError),
        socket.create_connection(("127.0.0.1", greenmail.imaps_port), timeout=10) as raw,
    ):
        build_context(greenmail.ca_file).wrap_socket(raw, server_hostname="example.com")


def test_auth_enabled_rejects_bad_credentials(greenmail: Greenmail) -> None:
    conn = greenmail.connect()
    try:
        with pytest.raises(imaplib.IMAP4.error):
            conn.login(ALICE, "wrong")
    finally:
        conn.logout()
    conn = greenmail.connect()
    try:
        with pytest.raises(imaplib.IMAP4.error):
            conn.login("nobody@example.com", "pw")
    finally:
        conn.logout()


def test_failed_login_does_not_disturb_other_session(greenmail: Greenmail) -> None:
    bob = greenmail.connect(BOB)
    try:
        bad = greenmail.connect()
        try:
            with pytest.raises(imaplib.IMAP4.error):
                bad.login(ALICE, "wrong")
        finally:
            bad.logout()
        assert bob.select("INBOX", readonly=True)[0] == "OK"
        assert bob.noop()[0] == "OK"
    finally:
        bob.logout()


def test_seeded_corpus_and_account_isolation(greenmail: Greenmail) -> None:
    corpus = committed()
    alice = greenmail.connect(ALICE)
    bob = greenmail.connect(BOB)
    try:
        _, count = alice.select("INBOX", readonly=True)
        assert int(count[0]) == len(corpus)
        _, count = bob.select("INBOX", readonly=True)
        assert int(count[0]) == 0
    finally:
        alice.logout()
        bob.logout()


def test_no_mutation_baseline(greenmail: Greenmail) -> None:
    """EXAMINE plus BODY.PEEK leaves flags alone; the snapshot is the before/after pair."""
    conn = greenmail.connect(ALICE)
    try:
        conn.select("INBOX", readonly=True)
        before = _flags(conn)
        assert before
        for _ in range(2):
            conn.select("INBOX", readonly=True)
            conn.fetch("1:*", "(BODY.PEEK[])")
        assert _flags(conn) == before
        assert not any(rb"\Seen" in line for line in before)
    finally:
        conn.logout()


def test_seen_control_fetch_body_sets_seen(greenmail: Greenmail) -> None:
    """Control: a mutating read does set \\Seen here, so the no-mutation test can fail.

    Raw connection in its own folder, outside the INBOX snapshot above.
    """
    conn = greenmail.connect(ALICE)
    try:
        assert conn.create("control")[0] == "OK"
        assert conn.append("control", "", None, CONTROL_MESSAGE)[0] == "OK"  # type: ignore[arg-type]
        conn.select("control")
        assert not any(rb"\Seen" in line for line in _flags(conn))
        conn.fetch("1", "(BODY[])")
        assert any(rb"\Seen" in line for line in _flags(conn))
    finally:
        conn.logout()


class _CountingBackend(MemoryBackend):
    def __init__(self) -> None:
        super().__init__()
        self.gets = 0

    def get(self, key: EntryKey) -> Secret:
        self.gets += 1
        return super().get(key)


def _starttls_connect(
    port: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ca_file: Path | None = None
) -> tuple[ConnectError | None, bytes, int]:
    """Connect in STARTTLS mode and authenticate; return the error, wire and backend gets."""
    sent: list[bytes] = []
    real_send = imaplib.IMAP4.send

    def recording_send(self: imaplib.IMAP4, data: bytes) -> None:
        sent.append(bytes(data))
        real_send(self, data)

    monkeypatch.setattr(imaplib.IMAP4, "send", recording_send)
    key = EntryKey("acct", ALICE, HOST)
    backend = _CountingBackend()
    backend.set(key, Secret(ACCOUNTS[ALICE]))
    auth = PasswordAuth(AuthMarkers(tmp_path / "data"))
    limits = Limits()
    pool = AccountSession(
        guard_connect(
            auth,
            key,
            lambda handle: mf_connect(
                HOST, port, TlsMode.STARTTLS, ca_file=ca_file, limits=limits, handle=handle
            ),
        ),
        lambda session: auth.authenticate(session, key, backend),
        limits,
    )
    error: ConnectError | None = None
    try:
        pool.call(lambda session: session.noop())
    except ConnectError as exc:
        error = exc
    finally:
        pool.close()
    assert sent, "the connect path ran"
    return error, b"".join(sent), backend.gets


def _starttls_connect_fails(
    port: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> ConnectError:
    error, wire, gets = _starttls_connect(port, monkeypatch, tmp_path)
    assert error is not None
    assert not re.search(rb"(?i)\bLOGIN\b|\bAUTHENTICATE\b", wire)
    assert gets == 0
    return error


def _raw_exchange(sock: socket.socket, command: bytes, until: bytes) -> bytes:
    sock.sendall(command)
    data = b""
    while until not in data:
        chunk = sock.recv(4096)
        assert chunk, f"connection closed before {until!r}: {data!r}"
        data += chunk
    return data


def test_plaintext_port_has_no_starttls_and_no_login_sent(
    greenmail: Greenmail, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """T-07: no STARTTLS on the real server -> hard error before any LOGIN; backend untouched."""
    err = _starttls_connect_fails(greenmail.plain_port, monkeypatch, tmp_path)
    assert err.code == "starttls_unavailable"

    with socket.create_connection((HOST, greenmail.plain_port), timeout=10) as sock:
        sock.settimeout(10)
        caps = _raw_exchange(sock, b"a1 CAPABILITY\r\n", b"a1 OK").upper()
        assert b"STARTTLS" not in caps
        assert b"IMAP4REV1" in caps
        # imaplib.starttls() refuses client-side; send the command raw.
        refusal = _raw_exchange(sock, b"a2 STARTTLS\r\n", b"BAD")
        assert b"* BAD" in refusal


def test_starttls_offered_with_untrusted_certificate_is_rejected(
    greenmail: Greenmail, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """T-07: STARTTLS offered but the certificate is not trusted -> tls_verify_failed, no LOGIN."""
    err = _starttls_connect_fails(greenmail.imap_port, monkeypatch, tmp_path)
    assert err.code == "tls_verify_failed"


def test_starttls_with_trusted_certificate_reaches_login(
    greenmail: Greenmail, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Control: LOGIN shows on the wire after a successful STARTTLS, so negative checks can fail."""
    error, wire, gets = _starttls_connect(
        greenmail.imap_port, monkeypatch, tmp_path, greenmail.ca_file
    )
    assert error is None
    assert re.search(rb"(?i)\bLOGIN\b", wire)
    assert gets == 1


def test_corpus_is_all_fetchable(greenmail: Greenmail) -> None:
    corpus = committed()
    conn = greenmail.connect(ALICE)
    try:
        conn.select("INBOX", readonly=True)
        for i, fixture in enumerate(corpus, start=1):
            _, data = conn.fetch(str(i), "(BODY.PEEK[])")
            assert isinstance(data[0], tuple)
            assert data[0][1], fixture.name
    finally:
        conn.logout()
