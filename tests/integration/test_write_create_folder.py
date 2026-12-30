"""``create_folder`` on GreenMail (PLAN §3.4): delimiter ``.``, no NAMESPACE, no SPECIAL-USE."""

from __future__ import annotations

import asyncio
import importlib
import uuid
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp import Client
from mcp.types import CallToolResult

from mailferret.approval import ApprovalStore, DecisionRecord
from mailferret.config import Account, Config
from mailferret.credentials import EntryKey, Secret
from mailferret.credentials.memory import MemoryBackend
from mailferret.limits import Limits
from mailferret.server.app import INSTRUCTIONS, build_server
from mailferret.server.runtime import RuntimeHolder, build_runtime
from tests.integration.conftest import ACCOUNTS, HOST, Greenmail
from tests.integration.test_server import _folder_name, _snapshot
from tests.support.write_modules import write_package

ALICE = "alice@example.com"


@pytest.fixture
def w() -> Iterator[SimpleNamespace]:
    with write_package() as modules:
        modules.tools = importlib.import_module("mailferret.server.write_tools")
        yield modules


class Writer:
    def __init__(self, w: SimpleNamespace, greenmail: Greenmail, data: Path) -> None:
        config = Config.model_validate(
            {
                "accounts": {
                    "alice": {
                        "host": HOST,
                        "port": greenmail.imaps_port,
                        "tls": "implicit",
                        "login": ALICE,
                        "ca_file": str(greenmail.ca_file),
                        "write": {"enabled": True, "operations": ["create_folder"]},
                    }
                }
            }
        )
        backend = MemoryBackend()
        backend.set(EntryKey("alice", ALICE, HOST), Secret(ACCOUNTS[ALICE]))

        def factory(_id: str, _account: Account, _dir: Path, _limits: Limits) -> Any:
            return backend

        self.store = ApprovalStore(data / w.tools.APPROVALS_DIRECTORY)
        self.runtime = build_runtime(config, data_dir=data, backend_factory=factory)
        self.holder = RuntimeHolder(self.runtime)
        self.writes = w.tools.build(config, self.runtime, INSTRUCTIONS)
        self.mcp = build_server(
            self.holder, instructions=self.writes.instructions, register=[self.writes.register]
        )

    def close(self) -> None:
        self.writes.close()
        self.holder.shutdown_builds()
        self.runtime.close()

    def call(self, name: str, arguments: Mapping[str, Any]) -> CallToolResult:
        async def go() -> CallToolResult:
            async with Client(self.mcp) as client:
                return await client.call_tool(name, dict(arguments))

        return asyncio.run(go())

    def propose(self, *path: str, create_parents: bool = False) -> CallToolResult:
        return self.call(
            "propose_create_folder", {"path": list(path), "create_parents": create_parents}
        )

    def create(self, *path: str, create_parents: bool = False) -> dict[str, Any]:
        """Propose, approve and commit."""
        shown = self.propose(*path, create_parents=create_parents).structured_content
        assert shown is not None
        stored = self.store.read_proposal(shown["proposal_id"])
        assert stored is not None
        self.store.write_decision(
            DecisionRecord(
                shown["proposal_id"],
                "approved",
                stored.sha256,
                datetime.now(UTC).replace(microsecond=0),
            )
        )
        result = self.call("commit_write", {"proposal_id": shown["proposal_id"]})
        assert not result.is_error, result.content
        assert result.structured_content is not None
        return result.structured_content


@pytest.fixture
def writer(w: SimpleNamespace, greenmail: Greenmail, tmp_path: Path) -> Iterator[Writer]:
    made = Writer(w, greenmail, tmp_path / "data")
    yield made
    made.close()


def _listed(greenmail: Greenmail, command: str, root: str) -> set[str]:
    conn = greenmail.connect(ALICE)
    try:
        status, data = getattr(conn, command)('""', f'"{root}*"')
        assert status == "OK"
        return {_folder_name(line) for line in data if line}
    finally:
        conn.logout()


@pytest.fixture
def root(greenmail: Greenmail) -> Iterator[str]:
    """A top-level name of this test; whatever lies under it is removed afterwards."""
    name = f"w9-{uuid.uuid4().hex[:8]}"
    yield name
    found = _listed(greenmail, "list", name)
    conn = greenmail.connect(ALICE)
    try:
        for folder in sorted(found, key=len, reverse=True):
            conn.unsubscribe(f'"{folder}"')
            assert conn.delete(f'"{folder}"')[0] == "OK", folder
    finally:
        conn.logout()


def _outside(greenmail: Greenmail, root: str) -> dict[str, Any]:
    return {n: v for n, v in _snapshot(greenmail, ALICE).items() if not n.startswith(root)}


def test_nested_create_and_subscribe(writer: Writer, greenmail: Greenmail, root: str) -> None:
    before = _snapshot(greenmail, ALICE)

    refused = writer.propose(root, "a")
    assert refused.is_error and "create_parents" in str(refused.content)
    proposed = writer.propose(root, "a", create_parents=True)
    assert not proposed.is_error, proposed.content
    assert _snapshot(greenmail, ALICE) == before

    done = writer.create(root, "a", create_parents=True)

    assert done["outcome"] == "done"
    assert [step["status"] for step in done["steps"]] == ["ok"] * 4
    both = {root, f"{root}.a"}
    assert _listed(greenmail, "list", root) == both
    assert _listed(greenmail, "lsub", root) == both
    assert _outside(greenmail, root) == before

    # Below a parent that exists, without the option.
    assert writer.create(root, "b")["outcome"] == "done"
    assert f"{root}.b" in _listed(greenmail, "list", root)
    assert _outside(greenmail, root) == before


def test_a_special_use_is_refused_without_the_capabilities(
    writer: Writer, greenmail: Greenmail, root: str
) -> None:
    before = _snapshot(greenmail, ALICE)
    refused = writer.call("propose_create_folder", {"path": [root], "special_use": "archive"})
    assert refused.is_error and "cannot set a special use" in str(refused.content)
    assert _snapshot(greenmail, ALICE) == before


def test_a_commit_without_a_decision_creates_nothing(
    writer: Writer, greenmail: Greenmail, root: str
) -> None:
    before = _snapshot(greenmail, ALICE)
    shown = writer.propose(root).structured_content
    assert shown is not None
    result = writer.call("commit_write", {"proposal_id": shown["proposal_id"]})
    assert result.is_error and "[approval_required]" in str(result.content)
    assert _snapshot(greenmail, ALICE) == before


def test_encoded_names_and_look_alikes(writer: Writer, greenmail: Greenmail, root: str) -> None:
    name = f"{root} B\u00fcro & {{3}}"
    assert writer.create(name)["outcome"] == "done"
    assert _listed(greenmail, "list", root) == {f"{root} B&APw-ro &- {{3}}"}
    for path in (name, name.upper()):
        refused = writer.propose(path)
        assert refused.is_error and "[refused]" in str(refused.content)
