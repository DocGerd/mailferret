"""Per-message FETCH line bytes on GreenMail: the measurement behind FETCH_LINE_ALLOWANCE_BYTES.

The figure is what the guard charges (each line plus ``LINE_OVERHEAD_BYTES``), read from its own
counter after a single-message FETCH.
"""

from __future__ import annotations

from typing import Any

from mailferret.imap import LiteralItem, ReadOnlySession, TlsMode, fetch_caps
from mailferret.imap import connect as mf_connect
from mailferret.limits import FETCH_LINE_ALLOWANCE_BYTES, Limits
from tests.fixtures.corpus import charset_cases, committed
from tests.fixtures.generators import deep_nesting_mail, many_parts_mail
from tests.integration.conftest import (
    ACCOUNTS,
    HOST,
    IMAPS_PORT,
    Greenmail,
    connect,
)

ALICE = "alice@example.com"
FOLDER = "measure"
ITEM_SETS: dict[str, tuple[list[str], LiteralItem | None]] = {
    "summary": (["FLAGS", "INTERNALDATE", "RFC822.SIZE", "ENVELOPE"], None),
    "structure": (["BODYSTRUCTURE"], None),
    "alias_headers": (
        ["BODY.PEEK[HEADER.FIELDS (Delivered-To X-Original-To To Cc)]"],
        LiteralItem.HEADER,
    ),
    "message": (
        ["RFC822.SIZE", "FLAGS", "INTERNALDATE", "BODYSTRUCTURE", "BODY.PEEK[HEADER]"],
        LiteralItem.HEADER,
    ),
}


def _named_parts(count: int, name_chars: int) -> bytes:
    name = "f" * name_chars
    part = (
        f'--b\r\nContent-Type: application/octet-stream; name="{name}"\r\n'
        f'Content-Disposition: attachment; filename="{name}"\r\n'
        "Content-Transfer-Encoding: base64\r\n\r\nQUJD\r\n"
    ).encode()
    head = b"From: user@example.com\r\nTo: bob@example.com\r\nMIME-Version: 1.0\r\n"
    head += b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n'
    return head + part * count + b"--b--\r\n"


def _envelope_literals() -> bytes:
    to = ", ".join(f'"Näme {i} ü" <u{i}@example.com>' for i in range(60))
    return (
        "From: Jörg Müller <j@example.com>\r\n"
        f"To: {to}\r\n"
        "Subject: Grüße\r\n aus München\r\n\r\nbody\r\n"
    ).encode()


def _cases() -> dict[str, bytes]:
    cases = {f.name: f.raw for f in [*committed(), *charset_cases()]}
    cases["many_parts_256"] = many_parts_mail(256)
    cases["deep_16"] = deep_nesting_mail(16)
    cases["named_parts_256_x40"] = _named_parts(256, 40)
    cases["named_parts_256_x100"] = _named_parts(256, 100)
    cases["envelope_literals"] = _envelope_literals()
    return cases


def _seed(greenmail: Greenmail) -> list[str]:
    cases = _cases()
    conn = connect(greenmail.ca_file, ALICE)
    try:
        conn.create(FOLDER)
        for raw in cases.values():
            assert conn.append(FOLDER, "", None, raw)[0] == "OK"  # type: ignore[arg-type]
    finally:
        conn.logout()
    return list(cases)


def _charged(session: ReadOnlySession, uid: int, items: list[str], item: LiteralItem | None) -> int:
    limits = Limits()
    caps = fetch_caps(limits, item, 1)
    session.fetch([uid], items, caps=caps)
    state: Any = session._imap._mf
    return int(state.line_budget)


def test_measured_line_bytes_stay_within_the_allowance(greenmail: Greenmail) -> None:
    names = _seed(greenmail)
    limits = Limits()
    session = mf_connect(
        HOST, IMAPS_PORT, TlsMode.IMPLICIT, ca_file=greenmail.ca_file, limits=limits
    )
    try:
        session.login(ALICE, ACCOUNTS[ALICE])
        session.examine(FOLDER)
        worst: dict[str, tuple[int, str]] = {}
        for uid, name in enumerate(names, start=1):
            for label, (items, item) in ITEM_SETS.items():
                charged = _charged(session, uid, items, item)
                if charged > worst.get(label, (0, ""))[0]:
                    worst[label] = (charged, name)
        print({k: (v[0], v[1]) for k, v in worst.items()})
        measured = max(v[0] for v in worst.values())
        assert measured * 1.1 <= FETCH_LINE_ALLOWANCE_BYTES
    finally:
        session.close()
