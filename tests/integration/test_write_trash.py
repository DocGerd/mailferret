"""``trash`` against GreenMail, which names no Trash folder itself (PLAN §3.4)."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from mailferret.approval import ApprovalStore, DecisionRecord
from mailferret.config import Account, Config
from mailferret.credentials import EntryKey, Secret
from mailferret.credentials.memory import MemoryBackend
from mailferret.limits import Limits
from mailferret.server.app import INSTRUCTIONS, build_server
from mailferret.server.runtime import RuntimeHolder, build_runtime
from tests.integration.conftest import ACCOUNTS, HOST, Greenmail
from tests.integration.test_server import _snapshot
from tests.integration.test_write_move import USER, _call, _folder, folders, w

__all__ = ["folders", "w"]


def test_messages_go_to_the_configured_trash_folder(
    w: SimpleNamespace, greenmail: Greenmail, folders: tuple[str, str], tmp_path: Path
) -> None:
    source, trash = folders
    config = Config.model_validate(
        {
            "accounts": {
                "alice": {
                    "host": HOST,
                    "port": greenmail.imaps_port,
                    "tls": "implicit",
                    "login": USER,
                    "ca_file": str(greenmail.ca_file),
                    "write": {"enabled": True, "operations": ["trash"], "trash_folder": trash},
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
        refs = [h["message_ref"] for h in _call(mcp, "search", {"folder": source})["hits"]][:2]
        proposed = _call(mcp, "propose_trash_messages", {"message_refs": refs})
        assert proposed["facts"]["found_by"]["text"] == "config"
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
    for name in after.keys() - {source, trash}:
        assert after[name] == account[name], name
    moved = [m["uid"] for m in done["messages"]]
    assert len(moved) == 2
    assert _folder(greenmail, source) == {u: kept for u, kept in before.items() if u not in moved}
    arrived = _folder(greenmail, trash)
    assert len(arrived) == 2
    for message in done["messages"]:
        assert message["state"] == "moved"
        assert arrived[message["new_uid"]] == before[message["uid"]]
