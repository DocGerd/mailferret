"""``get_message`` on GreenMail: the assembled message, and no ``\\Seen`` ever set (T-05, R§11)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from mailferret.aliases import AliasRules
from mailferret.imap import ReadOnlySession, TlsMode
from mailferret.imap import connect as mf_connect
from mailferret.limits import Limits
from mailferret.query import (
    MessageResult,
    QueryError,
    get_message,
    open_folder,
    resolve_folder,
)
from tests.fixtures.corpus import CANARY, committed
from tests.integration.conftest import ACCOUNTS, HOST, IMAPS_PORT, Greenmail, connect

ALICE = "alice@example.com"
FOLDER = "messages"
RULES = AliasRules.create(domains=["alias.test"])


def _mail(headers: str, body: str | bytes) -> bytes:
    data = body.encode() if isinstance(body, str) else body
    return (
        "From: Alice <alice@example.com>\r\nTo: shop@alias.test\r\nSubject: Greetings\r\n"
        f"Date: Mon, 01 Jan 2024 10:00:00 +0000\r\nMIME-Version: 1.0\r\n{headers}\r\n"
    ).encode() + data


ALTERNATIVE = _mail(
    'Content-Type: multipart/alternative; boundary="b"\r\n',
    "--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nplain version\r\n--b\r\n"
    "Content-Type: text/html; charset=utf-8\r\n\r\n<p>html version</p>\r\n--b--\r\n",
)
ATTACHED = _mail(
    'Content-Type: multipart/mixed; boundary="b"\r\n',
    "--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nsee attached\r\n--b\r\n"
    'Content-Type: application/pdf; name="a.pdf"\r\n'
    'Content-Disposition: attachment; filename="a.pdf"\r\n'
    "Content-Transfer-Encoding: base64\r\n\r\nQUJD\r\n--b--\r\n",
)
LATIN1 = _mail(
    "Content-Type: text/plain; charset=iso-8859-1\r\nContent-Transfer-Encoding: 8bit\r\n",
    "Grüße aus München".encode("latin-1"),
)
LONG = _mail("Content-Type: text/plain; charset=utf-8\r\n", "word " * 4000)
BY_NAME = {f.name: f for f in committed()}
MESSAGES = {
    "alternative": ALTERNATIVE,
    "attached": ATTACHED,
    "latin1": LATIN1,
    "long": LONG,
    "html_hidden": BY_NAME["html_hidden"].raw,
    "cf_controls": BY_NAME["cf_controls"].raw,
}
UIDS = {name: i for i, name in enumerate(MESSAGES, start=1)}


@pytest.fixture(scope="module")
def seeded(greenmail: Greenmail) -> Greenmail:
    alice = connect(greenmail.ca_file, ALICE)
    try:
        alice.create(FOLDER)
        for raw in MESSAGES.values():
            assert alice.append(FOLDER, "", None, raw)[0] == "OK"  # type: ignore[arg-type]
    finally:
        alice.logout()
    return greenmail


@pytest.fixture
def alice(seeded: Greenmail) -> Iterator[ReadOnlySession]:
    session = mf_connect(
        HOST, IMAPS_PORT, TlsMode.IMPLICIT, ca_file=seeded.ca_file, limits=Limits()
    )
    try:
        session.login(ALICE, ACCOUNTS[ALICE])
        session.refresh_capabilities()
        yield session
    finally:
        session.close()


def _get(session: ReadOnlySession, name: str, **kwargs: object) -> MessageResult:
    folder = open_folder(session, resolve_folder(session, FOLDER))
    return get_message(session, FOLDER, UIDS[name], folder.uidvalidity, RULES, **kwargs)  # type: ignore[arg-type]


def test_a_multipart_alternative_gives_the_plain_text_headers_and_alias(
    alice: ReadOnlySession,
) -> None:
    got = _get(alice, "alternative")
    assert got.body == "plain version" and got.body_type == "text/plain"
    assert got.headers.subject == "Greetings"
    assert got.headers.sender == ("Alice <alice@example.com>",)
    assert got.alias == "shop@alias.test"
    assert got.internal_date is not None and got.size is not None and got.size > 0


def test_attachments_are_listed_not_fetched(alice: ReadOnlySession) -> None:
    got = _get(alice, "attached")
    assert got.body == "see attached"
    assert [(a.filename, a.content_type) for a in got.attachments] == [("a.pdf", "application/pdf")]


def test_a_latin1_body_is_decoded(alice: ReadOnlySession) -> None:
    assert _get(alice, "latin1").body == "Grüße aus München"


def test_max_chars_truncates(alice: ReadOnlySession) -> None:
    got = _get(alice, "long", max_chars=100)
    assert got.body is not None and len(got.body) == 100 and got.truncated


def test_hidden_html_content_does_not_reach_the_body(alice: ReadOnlySession) -> None:
    got = _get(alice, "html_hidden")
    assert got.body is not None and "visible" in got.body
    assert CANARY not in got.body
    assert "​" not in got.body and "‮" not in got.body


def test_format_controls_are_stripped_from_headers_and_body(alice: ReadOnlySession) -> None:
    got = _get(alice, "cf_controls")
    texts = [got.body, got.headers.subject, *got.headers.sender]
    for text in texts:
        assert text is not None and not any(c in text for c in "​‮⁦⁩")


def test_a_missing_uid_and_a_stale_uidvalidity_are_refused(alice: ReadOnlySession) -> None:
    folder = open_folder(alice, resolve_folder(alice, FOLDER))
    with pytest.raises(QueryError) as missing:
        get_message(alice, FOLDER, 999, folder.uidvalidity)
    assert missing.value.code == "not_found"
    with pytest.raises(QueryError) as stale:
        get_message(alice, FOLDER, 1, folder.uidvalidity + 1)
    assert stale.value.code == "invalid_input"


def test_no_message_is_marked_seen(alice: ReadOnlySession, seeded: Greenmail) -> None:
    for name in MESSAGES:
        _get(alice, name)
    check = connect(seeded.ca_file, ALICE)
    try:
        assert check.select(FOLDER, readonly=True)[0] == "OK"
        status, data = check.fetch(f"1:{len(MESSAGES)}", "(FLAGS)")
        assert status == "OK" and len(data) == len(MESSAGES)
        assert all(b"\\Seen" not in (d if isinstance(d, bytes) else b"") for d in data)
    finally:
        check.logout()
