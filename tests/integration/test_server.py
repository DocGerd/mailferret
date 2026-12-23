"""The served tools on GreenMail: every tool, two accounts, and nothing marked seen
(T-04, T-10, T-14)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult

from mailferret import logging as mflog
from mailferret.config import Account, Config
from mailferret.credentials import EntryKey, Secret
from mailferret.credentials.memory import MemoryBackend
from mailferret.limits import Limits
from mailferret.server.app import build_server
from mailferret.server.runtime import Runtime, build_runtime
from tests.fixtures.corpus import committed
from tests.integration.conftest import ACCOUNTS, HOST, Greenmail
from tests.integration.test_thread_attachments import (
    MESSAGES as THREAD_MESSAGES,
)
from tests.support.pdf import pdf_refused_here
from tests.unit.server.test_wire import _captured

ALICE = "alice@example.com"
BOB = "bob@example.com"
FOLDER = "served"
BOB_ONLY = (
    b"From: Carol <carol@example.com>\r\nTo: bob@example.com\r\nSubject: For Bob\r\n\r\nhi\r\n"
)


@pytest.fixture(scope="module")
def seeded(greenmail: Greenmail) -> Greenmail:
    for user, messages in ((ALICE, list(THREAD_MESSAGES.values())), (BOB, [BOB_ONLY])):
        conn = greenmail.connect(user)
        try:
            conn.create(FOLDER)
            for raw in messages:
                assert conn.append(FOLDER, "", None, raw)[0] == "OK"  # type: ignore[arg-type]
        finally:
            conn.logout()
    return greenmail


class Served:
    def __init__(self, runtime: Runtime, mcp: MCPServer) -> None:
        self.runtime = runtime
        self.mcp = mcp

    def call(self, name: str, arguments: Mapping[str, Any] | None = None) -> CallToolResult:
        async def go() -> CallToolResult:
            async with Client(self.mcp) as client:
                return await client.call_tool(name, dict(arguments or {}))

        return asyncio.run(go())

    def data(self, name: str, arguments: Mapping[str, Any] | None = None) -> dict[str, Any]:
        result = self.call(name, arguments)
        assert not result.is_error, result.content
        assert result.structured_content is not None
        return result.structured_content

    def error(self, name: str, arguments: Mapping[str, Any] | None = None) -> str:
        result = self.call(name, arguments)
        assert result.is_error
        return str(result.content[0].text)  # type: ignore[union-attr]


@pytest.fixture
def served(seeded: Greenmail, tmp_path: Path) -> Iterator[Any]:
    built: list[Runtime] = []

    def make(passwords: Mapping[str, str | None]) -> Served:
        users = {"alice": ALICE, "bob": BOB}
        config = Config.model_validate(
            {
                "accounts": {
                    name: {
                        "host": HOST,
                        "port": seeded.imaps_port,
                        "tls": "implicit",
                        "login": users[name],
                        "ca_file": str(seeded.ca_file),
                        "aliases": {"domains": ["alias.test"]},
                    }
                    for name in passwords
                }
            }
        )
        backend = MemoryBackend()
        for name, password in passwords.items():
            if password is not None:
                backend.set(EntryKey(name, users[name], HOST), Secret(password))

        def factory(_id: str, _account: Account, _dir: Path, _limits: Limits) -> Any:
            return backend

        runtime = build_runtime(config, data_dir=tmp_path / "data", backend_factory=factory)
        built.append(runtime)
        return Served(runtime, build_server(runtime))

    yield make
    for runtime in built:
        runtime.close()


def _flags(gm: Greenmail, user: str) -> list[bytes]:
    conn = gm.connect(user)
    try:
        assert conn.select(FOLDER, readonly=True)[0] == "OK"
        status, data = conn.fetch("1:*", "(FLAGS)")
        assert status == "OK"
        return [d for d in data if isinstance(d, bytes)]
    finally:
        conn.logout()


def _folder_name(line: bytes) -> str:
    match = re.fullmatch(rb'\(.*?\) (?:"."|NIL) (?:"(.*)"|(\S+))', line)
    assert match, line
    return (match.group(1) or match.group(2)).decode()


Snapshot = dict[str, tuple[tuple[str, ...], list[tuple[int, tuple[str, ...]]]]]


def _snapshot(gm: Greenmail, user: str) -> Snapshot:
    """Per folder: STATUS (counts, UIDNEXT, UIDVALIDITY) and every message's UID and FLAGS.

    ``\\Recent`` is session state that EXAMINE reports, not stored flag state.
    """
    conn = gm.connect(user)
    try:
        status, listing = conn.list()
        assert status == "OK"
        snap: Snapshot = {}
        for name in (_folder_name(line) for line in listing if isinstance(line, bytes)):
            assert conn.select(f'"{name}"', readonly=True)[0] == "OK", name
            _, counts = conn.status(f'"{name}"', "(MESSAGES UIDNEXT UIDVALIDITY UNSEEN)")
            _, data = conn.uid("FETCH", "1:*", "(FLAGS)")
            messages = []
            for line in (d for d in data if isinstance(d, bytes)):
                match = re.fullmatch(rb"\d+ \(FLAGS \((.*?)\) UID (\d+)\)", line)
                assert match, line
                flags = tuple(sorted(set(match.group(1).decode().split()) - {"\\Recent"}))
                messages.append((int(match.group(2)), flags))
            snap[name] = (tuple(counts[0].decode().split("(", 1)[1].rstrip(")").split()), messages)
        return snap
    finally:
        conn.logout()


def test_every_tool_works_and_nothing_is_marked_seen(served: Any, seeded: Greenmail) -> None:
    alice: Served = served({"alice": ACCOUNTS[ALICE]})
    assert alice.data("list_accounts")["accounts"][0]["id"] == "alice"
    folders = alice.data("list_folders")["folders"]
    assert FOLDER in [f["name"]["text"] for f in folders]

    plan = alice.data("search", {"folder": FOLDER, "subject": "Plan"})
    assert len(plan["hits"]) == 4
    reply = next(h for h in plan["hits"] if h["subject"]["text"] == "Re: Plan")
    message = alice.data("get_message", {"message_ref": reply["message_ref"]})
    assert message["body"]["text"].strip() == "text"
    thread = alice.data("get_thread", {"message_ref": reply["message_ref"]})
    assert len(thread["messages"]) >= 3
    assert all(m["message_ref"] for m in thread["messages"])

    files = alice.data("search", {"folder": FOLDER, "subject": "Files", "has_attachment": True})
    refs = [h["message_ref"] for h in files["hits"]]
    pdfs = []
    for ref in refs:
        listing = alice.data("list_attachments", {"message_ref": ref})
        pdfs += [
            (ref, a)
            for a in listing["attachments"]
            if a["content_type"]["text"] == "application/pdf"
        ]
    ref, attachment = pdfs[0]
    text = alice.data("get_attachment_text", {"message_ref": ref, "section": attachment["section"]})
    if pdf_refused_here():
        assert not text.get("text")
        assert {n["kind"] for n in text["notes"]} == {"unsupported", "memory_cap_unavailable"}
    else:
        assert text["text"]["kind"] == "attachment_text"
        assert "Quarterly figures" in text["text"]["text"]

    aliases = alice.data("list_aliases", {"folder": FOLDER})
    assert aliases["scanned"] >= 1

    flags = _flags(seeded, ALICE)
    assert flags and all(b"\\Seen" not in f for f in flags)


def test_two_accounts_do_not_mix(served: Any) -> None:
    both: Served = served({"alice": ACCOUNTS[ALICE], "bob": ACCOUNTS[BOB]})
    assert both.error("list_folders").startswith("[invalid_input] ")

    alice_hit = both.data("search", {"account": "alice", "folder": FOLDER, "subject": "Plan"})
    ref = alice_hit["hits"][0]["message_ref"]
    for tool in ("get_message", "get_thread", "list_attachments"):
        text = both.error(tool, {"account": "bob", "message_ref": ref})
        assert text.startswith("[invalid_input] "), tool

    bob_hit = both.data("search", {"account": "bob", "folder": FOLDER})
    assert [h["subject"]["text"] for h in bob_hit["hits"]] == ["For Bob"]
    own = both.data(
        "get_message", {"account": "bob", "message_ref": bob_hit["hits"][0]["message_ref"]}
    )
    assert own["body"]["text"].strip() == "hi"


def test_one_failing_account_leaves_the_other_working(served: Any) -> None:
    both: Served = served({"alice": ACCOUNTS[ALICE], "bob": "not-the-password"})
    assert both.error("list_folders", {"account": "bob"}).startswith("[auth_failed] ")
    assert not both.call("list_folders", {"account": "alice"}).is_error
    assert both.error("list_folders", {"account": "bob"}).startswith("[auth_failed] ")
    assert not both.call("list_folders", {"account": "alice"}).is_error


def test_an_account_without_a_secret_is_not_configured_and_the_other_works(served: Any) -> None:
    both: Served = served({"alice": ACCOUNTS[ALICE], "bob": None})
    text = both.error("list_folders", {"account": "bob"})
    assert text.startswith("[not_configured] ") and "mailferret auth set bob" in text
    assert not both.call("list_folders", {"account": "alice"}).is_error


def test_no_mutation(served: Any, seeded: Greenmail) -> None:
    """T-10: the whole read tool suite leaves every folder's flags, counts and UIDs as found."""
    users = {"alice": ALICE, "bob": BOB}
    before = {name: _snapshot(seeded, user) for name, user in users.items()}
    assert before == {name: _snapshot(seeded, user) for name, user in users.items()}
    assert len(before["alice"]["INBOX"][1]) == len(committed())
    assert {FOLDER, "INBOX"} <= before["alice"].keys()

    both: Served = served({"alice": ACCOUNTS[ALICE], "bob": ACCOUNTS[BOB]})
    both.data("list_accounts")
    touched = 0
    for account in users:
        listed = both.data("list_folders", {"account": account})["folders"]
        assert {"INBOX", FOLDER} <= {f["name"]["text"] for f in listed}
        for folder in ("INBOX", FOLDER):
            hits = both.data("search", {"account": account, "folder": folder})["hits"]
            for hit in hits:
                args = {"account": account, "message_ref": hit["message_ref"]}
                both.data("get_message", args)
                both.data("get_thread", args)
                for attachment in both.data("list_attachments", args)["attachments"]:
                    both.data("get_attachment_text", {**args, "section": attachment["section"]})
                touched += 1
            both.data("list_aliases", {"account": account, "folder": folder})
    assert touched >= len(committed())

    after = {name: _snapshot(seeded, user) for name, user in users.items()}
    assert after == before


SPECIAL = 'pw"q\\z-CANARY-3d9e'  # pii-check: ignore


@pytest.fixture
def _reset_logging() -> Iterator[None]:
    mflog._clear_secrets()
    yield
    mflog._clear_secrets()
    logging.getLogger("mailferret").handlers.clear()
    mflog._handler = None


@pytest.mark.parametrize("secret", [ACCOUNTS[ALICE], SPECIAL])
@pytest.mark.usefixtures("_reset_logging")
def test_login_redaction(served: Any, capfd: pytest.CaptureFixture[str], secret: str) -> None:
    """T-03, LOGIN leg: the accepted and the rejected login at DEBUG.

    GreenMail's users are fixed, so the secret holding `"` and `\\` is rejected; the AUTHENTICATE
    PLAIN leg is on the fake server.
    """
    alice: Served = served({"alice": secret})
    mflog.configure_logging(logging.DEBUG)
    with _captured() as seen:
        result = alice.call("list_folders")
    assert result.is_error == (secret == SPECIAL)
    if result.is_error:
        assert str(result.content[0].text).startswith("[auth_failed] ")  # type: ignore[union-attr]
        assert any(m.startswith("tool_auth_failed") for m in seen.messages)
    quoted = secret.replace("\\", "\\\\").replace('"', '\\"')
    blob = base64.b64encode(f"\0{ALICE}\0{secret}".encode()).decode()
    assert (quoted != secret) == (secret == SPECIAL)
    captured = capfd.readouterr()
    shown = json.dumps([c.model_dump() for c in result.content]) + json.dumps(
        result.structured_content
    )
    for text in (shown, captured.out, captured.err, " ".join(seen.messages)):
        for form in (secret, quoted, blob):
            assert form not in text
