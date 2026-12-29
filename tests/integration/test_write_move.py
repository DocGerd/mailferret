"""``move`` against GreenMail, by both methods (PLAN §3.4)."""

from __future__ import annotations

import asyncio
import dataclasses
import importlib
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp import Client

from mailferret.approval import ApprovalStore, DecisionRecord
from mailferret.config import Account, Config
from mailferret.credentials import EntryKey, Secret
from mailferret.credentials.memory import MemoryBackend
from mailferret.limits import Limits
from mailferret.server.app import INSTRUCTIONS, build_server
from mailferret.server.runtime import RuntimeHolder, build_runtime
from tests.integration.conftest import ACCOUNTS, HOST, Greenmail
from tests.integration.test_server import _snapshot
from tests.support.write_modules import write_package

USER = "alice@example.com"
Kept = tuple[bytes, bytes, bytes]  # flags, INTERNALDATE, the message


@pytest.fixture
def w(writes_enableable: None) -> Iterator[SimpleNamespace]:
    with write_package() as modules:
        modules.tools = importlib.import_module("mailferret.server.write_tools")
        yield modules


def _folder(gm: Greenmail, name: str) -> dict[int, Kept]:
    conn = gm.connect(USER)
    try:
        assert conn.select(name, readonly=True)[0] == "OK"
        status, data = conn.uid("FETCH", "1:*", "(FLAGS INTERNALDATE BODY.PEEK[])")
        assert status == "OK"
        found: dict[int, Kept] = {}
        for item in data:
            if isinstance(item, tuple):
                head, body = item
                uid = int(head.split(b"UID ")[1].split()[0].rstrip(b")"))
                flags = head.split(b"FLAGS (")[1].split(b")")[0]
                date = head.split(b'INTERNALDATE "')[1].split(b'"')[0]
                stored = b" ".join(sorted(set(flags.split()) - {b"\\Recent"}))
                found[uid] = (stored, date, body)
        return found
    finally:
        conn.logout()


@pytest.fixture
def folders(greenmail: Greenmail) -> Iterator[tuple[str, str]]:
    """A source with three messages and an empty target, removed afterwards."""
    tag = uuid.uuid4().hex[:8]
    source, target = f"MoveFrom{tag}", f"MoveTo{tag}"
    conn = greenmail.connect(USER)
    try:
        assert conn.create(source)[0] == "OK"
        assert conn.create(target)[0] == "OK"
        for number, flags in enumerate(["\\Flagged", "\\Answered \\Seen", ""], start=1):
            raw = f"Subject: move {number}\r\n\r\nbody {number}\r\n".encode()
            when = f'"0{number}-Mar-2024 10:00:00 +0000"'
            assert conn.append(source, f"({flags})", when, raw)[0] == "OK"
        yield source, target
    finally:
        conn.delete(source)
        conn.delete(target)
        conn.logout()


def _call(mcp: Any, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    async def go() -> Any:
        async with Client(mcp) as client:
            return await client.call_tool(tool, args)

    result = asyncio.run(go())
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return dict(result.structured_content)


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.parametrize("fallback", [False, True], ids=["move", "copy"])
def test_messages_move_with_flags_dates_and_bodies(
    w: SimpleNamespace,
    greenmail: Greenmail,
    folders: tuple[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fallback: bool,
    count: int,
) -> None:
    source, target = folders
    probe = greenmail.connect(USER)
    offered = probe.capability()[1][0].split()
    probe.logout()
    assert {b"MOVE", b"UIDPLUS"} <= set(offered)
    if fallback:
        parse = importlib.import_module("mailferret.imap.session").parse_capabilities
        monkeypatch.setattr(
            "mailferret.imap.session.parse_capabilities",
            lambda raw: dataclasses.replace(parse(raw), move=False),
        )
    config = Config.model_validate(
        {
            "accounts": {
                "alice": {
                    "host": HOST,
                    "port": greenmail.imaps_port,
                    "tls": "implicit",
                    "login": USER,
                    "ca_file": str(greenmail.ca_file),
                    "write": {"enabled": True, "operations": ["move"]},
                }
            }
        }
    )
    backend = MemoryBackend()
    backend.set(EntryKey("alice", USER, HOST), Secret(ACCOUNTS[USER]))

    def factory(_id: str, _account: Account, _dir: Path, _limits: Limits) -> Any:
        return backend

    data = tmp_path / "data"
    runtime = build_runtime(config, data_dir=data, backend_factory=factory)
    writes = w.tools.build(config, runtime, INSTRUCTIONS)
    holder = RuntimeHolder(runtime)
    try:
        mcp = build_server(holder, instructions=writes.instructions, register=[writes.register])
        before = _folder(greenmail, source)
        account = _snapshot(greenmail, USER)
        hits = _call(mcp, "search", {"folder": source})["hits"]
        refs = [h["message_ref"] for h in hits if h["subject"]["text"] != "move 3"][:count]
        proposed = _call(
            mcp, "propose_move_messages", {"message_refs": refs, "target_folder": target}
        )
        assert proposed["method"] == ("copy_delete" if fallback else "move")
        assert _folder(greenmail, source) == before

        store = ApprovalStore(data / w.tools.APPROVALS_DIRECTORY, clock=time.time)
        stored = store.read_proposal(proposed["proposal_id"])
        assert stored is not None
        store.write_decision(
            DecisionRecord(
                proposed["proposal_id"],
                "approved",
                stored.sha256,
                datetime.fromtimestamp(int(time.time()), UTC),
            )
        )
        done = _call(mcp, "commit_write", {"proposal_id": proposed["proposal_id"]})
    finally:
        writes.close()
        holder.shutdown_builds()
        runtime.close()

    assert done["outcome"] == "done"
    after = _snapshot(greenmail, USER)
    assert after.keys() == account.keys()
    assert {source, target, "INBOX"} <= after.keys()
    for name in after.keys() - {source, target}:
        assert after[name] == account[name], name
    expected = ["UID MOVE"] if not fallback else ["UID COPY", r"UID STORE +FLAGS.SILENT (\Deleted)"]
    if fallback:
        expected.append("UID EXPUNGE")
    assert [(s["command"], s["status"]) for s in done["steps"]] == [(c, "ok") for c in expected]
    left, arrived = _folder(greenmail, source), _folder(greenmail, target)
    moved = [m["uid"] for m in done["messages"]]
    assert len(moved) == count
    assert left == {uid: kept for uid, kept in before.items() if uid not in moved}
    assert len(arrived) == count
    for message in done["messages"]:
        assert message["state"] == "moved"
        assert arrived[message["new_uid"]] == before[message["uid"]]
