"""``get_thread`` and the attachment tools on GreenMail: real SEARCH by header, real PEEK
fetches of one part, and no ``\\Seen`` ever set (T-05, T-09, R§11). GreenMail has no THREAD, so
the header branch runs here; the THREAD branch is covered on the fake server."""

from __future__ import annotations

import base64
from collections.abc import Iterator

import pytest

from mailferret.imap import ReadOnlySession, TlsMode
from mailferret.imap import connect as mf_connect
from mailferret.limits import Limits
from mailferret.query import (
    QueryError,
    get_attachment_text,
    get_thread,
    list_attachments,
    open_folder,
    resolve_folder,
)
from tests.fixtures import generators
from tests.integration.conftest import ACCOUNTS, HOST, Greenmail

ALICE = "alice@example.com"
FOLDER = "threads"
ROOT, REPLY, SECOND, OTHER, TAIL = (
    f"<{n}@example.com>" for n in ("root", "reply", "second", "other", "tail")
)


def _mail(
    subject: str, mid: str, extra: str = "", content: str = "", body: bytes = b"text"
) -> bytes:
    head = (
        f"From: Alice <alice@example.com>\r\nTo: bob@example.com\r\nSubject: {subject}\r\n"
        f"Message-ID: {mid}\r\nDate: Mon, 01 Jan 2024 10:00:00 +0000\r\nMIME-Version: 1.0\r\n"
        f"{extra}{content or 'Content-Type: text/plain; charset=utf-8' + chr(13) + chr(10)}\r\n"
    )
    return head.encode() + body


def _attached(name: str, kind: str, data: bytes, encoding: str = "base64") -> bytes:
    payload = base64.encodebytes(data) if encoding == "base64" else data
    return _mail(
        "Files",
        f"<{name}@example.com>",
        content='Content-Type: multipart/mixed; boundary="b"\r\n',
        body=(
            b"--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nsee attached\r\n--b\r\n"
            + f'Content-Type: {kind}; name="{name}"\r\n'.encode()
            + f'Content-Disposition: attachment; filename="{name}"\r\n'.encode()
            + f"Content-Transfer-Encoding: {encoding}\r\n\r\n".encode()
            + payload
            + b"\r\n--b--\r\n"
        ),
    )


MESSAGES = {
    "root": _mail("Plan", ROOT),
    "reply": _mail("Re: Plan", REPLY, f"References: {ROOT}\r\nIn-Reply-To: {ROOT}\r\n"),
    "second": _mail("Re: Plan", SECOND, f"References: {ROOT} {REPLY}\r\nIn-Reply-To: {REPLY}\r\n"),
    "other": _mail("Unrelated", OTHER),
    "pdf": _attached(
        "figures.pdf", "application/pdf", generators.plain_pdf(text="Quarterly figures")
    ),
    "text": _attached("notes.txt", "text/plain", b"plain attachment", "7bit"),
    "html": _attached(
        "page.html", "text/html", b"<p>Shown</p><div style='display:none'>CANARY-H</div>", "7bit"
    ),
    "image": _attached("logo.png", "image/png", b"\x89PNG"),
    "tail": _mail("Re: Plan", TAIL, f"In-Reply-To: {SECOND}\r\n"),
}
UIDS = {name: i for i, name in enumerate(MESSAGES, start=1)}


@pytest.fixture(scope="module")
def seeded(greenmail: Greenmail) -> Greenmail:
    alice = greenmail.connect(ALICE)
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
        HOST, seeded.imaps_port, TlsMode.IMPLICIT, ca_file=seeded.ca_file, limits=Limits()
    )
    try:
        session.login(ALICE, ACCOUNTS[ALICE])
        session.refresh_capabilities()
        yield session
    finally:
        session.close()


def _validity(session: ReadOnlySession) -> int:
    return open_folder(session, resolve_folder(session, FOLDER)).uidvalidity


def test_a_thread_is_found_by_header_from_any_of_its_messages(alice: ReadOnlySession) -> None:
    validity = _validity(alice)
    members = ("root", "reply", "second", "tail")
    for name in members:
        got = get_thread(alice, FOLDER, UIDS[name], validity)
        assert got.method == "headers" and not got.truncated
        assert [m.uid for m in got.messages] == [UIDS[n] for n in members]
        assert [m.parent_uid for m in got.messages] == [
            None,
            UIDS["root"],
            UIDS["reply"],
            UIDS["second"],
        ]
        assert got.messages[0].subject == "Plan" and got.messages[0].message_id == ROOT


def test_an_unrelated_message_is_a_thread_of_one(alice: ReadOnlySession) -> None:
    got = get_thread(alice, FOLDER, UIDS["other"], _validity(alice))
    assert [m.uid for m in got.messages] == [UIDS["other"]]


def test_the_thread_is_cut_at_l16(alice: ReadOnlySession) -> None:
    limits = Limits(max_thread_messages=2)
    got = get_thread(alice, FOLDER, UIDS["root"], _validity(alice), limits)
    assert len(got.messages) == 2 and got.truncated and got.candidates >= 3


def test_a_missing_message_and_a_stale_uidvalidity_are_refused(alice: ReadOnlySession) -> None:
    validity = _validity(alice)
    with pytest.raises(QueryError) as missing:
        get_thread(alice, FOLDER, 999, validity)
    assert missing.value.code == "not_found"
    with pytest.raises(QueryError) as stale:
        get_thread(alice, FOLDER, 1, validity + 1)
    assert stale.value.code == "invalid_input"


def test_attachments_are_listed_with_their_declared_sizes(alice: ReadOnlySession) -> None:
    got = list_attachments(alice, FOLDER, UIDS["pdf"], _validity(alice))
    assert [(a.section, a.filename, a.content_type) for a in got.items] == [
        ("2", "figures.pdf", "application/pdf")
    ]
    assert got.items[0].size is not None and got.items[0].size > 0


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("pdf", "Quarterly figures"),
        ("text", "plain attachment"),
        ("html", "Shown"),
    ],
)
def test_the_text_of_an_attachment_is_extracted(
    alice: ReadOnlySession, name: str, expected: str, request: pytest.FixtureRequest
) -> None:
    if name == "pdf":
        request.getfixturevalue("pdf_extraction")
    got = get_attachment_text(alice, FOLDER, UIDS[name], _validity(alice), "2")
    assert got.text is not None and expected in got.text
    assert "CANARY" not in got.text


def test_an_image_has_no_text_and_a_note(alice: ReadOnlySession) -> None:
    got = get_attachment_text(alice, FOLDER, UIDS["image"], _validity(alice), "2")
    assert got.text is None and any(n.kind == "unsupported" for n in got.notes)


def test_an_attachment_over_l08_is_not_downloaded(alice: ReadOnlySession) -> None:
    limits = Limits(max_attachment_bytes=50)
    got = get_attachment_text(alice, FOLDER, UIDS["pdf"], _validity(alice), "2", limits)
    assert got.text is None and any(n.limit == "L-08" for n in got.notes)


def test_the_body_part_is_not_an_attachment(alice: ReadOnlySession) -> None:
    with pytest.raises(QueryError) as caught:
        get_attachment_text(alice, FOLDER, UIDS["pdf"], _validity(alice), "1")
    assert caught.value.code == "not_found"


def test_no_message_is_marked_seen(alice: ReadOnlySession, seeded: Greenmail) -> None:
    validity = _validity(alice)
    for uid in UIDS.values():
        get_thread(alice, FOLDER, uid, validity)
        list_attachments(alice, FOLDER, uid, validity)
    for name in ("pdf", "text", "html", "image"):
        get_attachment_text(alice, FOLDER, UIDS[name], validity, "2")
    check = seeded.connect(ALICE)
    try:
        assert check.select(FOLDER, readonly=True)[0] == "OK"
        status, data = check.fetch(f"1:{len(MESSAGES)}", "(FLAGS)")
        assert status == "OK" and len(data) == len(MESSAGES)
        assert all(b"\\Seen" not in (d if isinstance(d, bytes) else b"") for d in data)
    finally:
        check.logout()
