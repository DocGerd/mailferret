"""T-21 on GreenMail: the whole corpus through every tool at DEBUG leaves no subject, address,
display name, attachment name or folder name in stderr or in any log record."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from email import message_from_bytes, policy
from typing import Any

import pytest

from mailferret import logging as mflog
from tests.fixtures.corpus import charset_cases, committed
from tests.integration.conftest import ACCOUNTS, Greenmail, connect
from tests.integration.test_server import Served, served  # noqa: F401
from tests.unit.server.test_wire import _captured

ALICE = "alice@example.com"
FOLDER = "Földer Zq3x-corpus"
FOLDER_WIRE = "F&APY-lder Zq3x-corpus"
CORPUS = [*committed(), *charset_cases()]


@pytest.fixture(scope="module")
def seeded(greenmail: Greenmail) -> Greenmail:
    conn = connect(greenmail.ca_file, ALICE)
    try:
        conn.create(f'"{FOLDER_WIRE}"')
        for fixture in CORPUS:
            assert conn.append(f'"{FOLDER_WIRE}"', "", None, fixture.raw)[0] == "OK"  # type: ignore[arg-type]
    finally:
        conn.logout()
    return greenmail


@pytest.fixture(autouse=True)
def _reset_logging() -> Iterator[None]:
    mflog.clear_secrets()
    yield
    mflog.clear_secrets()
    logging.getLogger("mailferret").handlers.clear()
    mflog._handler = None


def _needles() -> set[str]:
    """Mail-derived strings, taken with the stdlib parser and not with mailferret's own."""
    found = {FOLDER, FOLDER_WIRE}
    for fixture in CORPUS:
        message = message_from_bytes(fixture.raw, policy=policy.default)
        raw = message_from_bytes(fixture.raw)
        for name in ("Subject", "From", "To", "Cc", "Reply-To"):
            value = message[name]
            if value is None:
                continue
            found.add(str(value))
            found.add(str(raw[name]))
            for address in getattr(value, "addresses", ()):
                found |= {address.addr_spec, address.display_name}
        found |= {part.get_filename() or "" for part in message.walk()}
    return {n for n in found if len(n) >= 5 and n != ALICE}


def test_the_whole_corpus_through_every_tool_logs_no_mail_text(
    served: Any,  # noqa: F811
    capfd: pytest.CaptureFixture[str],
) -> None:
    alice: Served = served({"alice": ACCOUNTS[ALICE]})
    needles = _needles()
    assert {"MAILFERRET-CANARY subject", FOLDER} <= needles
    shown: list[str] = []
    mflog.configure_logging(logging.DEBUG)

    def call(tool: str, arguments: dict[str, Any] | None = None) -> None:
        result = alice.call(tool, arguments)
        shown.append(" ".join(str(getattr(c, "text", "")) for c in result.content))

    with _captured() as seen:
        call("list_accounts")
        call("list_folders")
        for folder in ("INBOX", FOLDER):
            hits = alice.data("search", {"folder": folder, "page_size": 100})["hits"]
            assert hits
            for hit in hits:
                ref = hit["message_ref"]
                call("get_message", {"message_ref": ref})
                call("get_thread", {"message_ref": ref})
                listing = alice.data("list_attachments", {"message_ref": ref})
                for attachment in listing["attachments"]:
                    call(
                        "get_attachment_text",
                        {"message_ref": ref, "section": attachment["section"]},
                    )
                call("get_attachment_text", {"message_ref": ref, "section": "99"})
            call("search", {"folder": folder, "subject": "MAILFERRET-CANARY", "page_size": 100})
            call("search", {"folder": folder, "sender": "user@example.com", "body": "body"})
            call("list_aliases", {"folder": folder})
        call("search", {"folder": f"Missing {FOLDER}"})

    stderr = capfd.readouterr()
    logged = " ".join(seen.messages)
    assert any(m.startswith("tool_") for m in seen.messages), "no record captured"
    results = " ".join(shown)
    assert {n for n in needles if n in results} >= {"MAILFERRET-CANARY subject", FOLDER}
    for name in sorted(needles):
        assert name not in logged, name
        assert name not in stderr.err + stderr.out, name
