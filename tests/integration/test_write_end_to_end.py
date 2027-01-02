"""The writes on GreenMail through ``serve`` and ``approve`` (T-25, T-30, T-35).

Both are real ``mailferret`` processes; ``approve`` runs on a pseudo-terminal. They share the
config and the data directory through the environment alone.
"""

from __future__ import annotations

import asyncio
import os
import re
import select
import subprocess
import sys
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from mcp import Client, StdioServerParameters
from mcp.types import CallToolResult

from tests.integration.conftest import ACCOUNTS, HOST, Greenmail
from tests.integration.test_write_move import USER, _folder

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX pseudo-terminal")

TIMEOUT_SECONDS = 180
STEP_SECONDS = 60
QUESTION = b"[y/N]: "
CLI = [sys.executable, "-m", "mailferret"]


def _environment(tmp_path: Path, config: Path) -> dict[str, str]:
    """Built from nothing, so no agent variable of the caller reaches ``approve``."""
    home = tmp_path / "home"
    home.mkdir()
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_DATA_HOME": str(home / "data"),
        "LANG": "C.UTF-8",
        "MAILFERRET_CONFIG": str(config),
    }


def _config(greenmail: Greenmail, path: Path, trash: str) -> None:
    get = [sys.executable, "-c", f"print({ACCOUNTS[USER]!r})"]
    keep = [sys.executable, "-c", "import sys; sys.stdin.read()"]
    path.write_text(
        "schema_version = 1\n"
        "[accounts.alice]\n"
        f'host = "{HOST}"\nport = {greenmail.imaps_port}\ntls = "implicit"\n'
        f"login = \"{USER}\"\nca_file = '{greenmail.ca_file}'\n"
        'credential_backend = "command"\n'
        "[accounts.alice.credential_command]\n"
        f"get = {_toml_list(get)}\nset = {_toml_list(keep)}\n"
        "[accounts.alice.write]\nenabled = true\n"
        'operations = ["move", "trash", "create_folder", "delete_folder", "rename_folder"]\n'
        f'trash_folder = "{trash}"\n',
        encoding="utf-8",
    )


def _toml_list(items: list[str]) -> str:
    assert not any("'''" in item for item in items)
    return "[" + ", ".join(f"'''{item}'''" for item in items) + "]"


def _approve(env: dict[str, str], proposal_id: str) -> None:
    """Answers only once the question is on the screen: earlier input is discarded."""
    import termios

    master, slave = os.openpty()
    termios.tcsetwinsize(slave, (50, 200))
    process = subprocess.Popen(  # noqa: S603
        [*CLI, "approve", proposal_id], stdin=slave, stdout=slave, stderr=slave, env=env
    )
    os.close(slave)
    output, answered = b"", False
    deadline = time.monotonic() + STEP_SECONDS
    try:
        while True:
            ready = select.select([master], [], [], max(0.0, deadline - time.monotonic()))[0]
            assert ready, f"timed out after {output!r}"
            try:
                chunk = os.read(master, 4096)
            except OSError:  # EIO: the child is gone
                break
            if not chunk:
                break
            output += chunk
            if not answered and QUESTION in output:
                os.write(master, b"y\n")
                answered = True
        assert process.wait(timeout=STEP_SECONDS) == 0, output
        assert answered and re.search(rb"\napproved\r\n", output), output
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        os.close(master)


def _names(greenmail: Greenmail) -> set[str]:
    conn = greenmail.connect(USER)
    try:
        status, lines = conn.list()
        assert status == "OK"
        found = set()
        for line in lines:
            assert isinstance(line, bytes)
            found.add(line.rsplit(b" ", 1)[1].strip(b'"').decode())
        return found
    finally:
        conn.logout()


def _bodies(greenmail: Greenmail, folder: str) -> list[bytes]:
    return sorted(body for _flags, _date, body in _folder(greenmail, folder).values())


def _make(greenmail: Greenmail, folder: str, *, messages: int = 0) -> None:
    conn = greenmail.connect(USER)
    try:
        assert conn.create(folder)[0] == "OK"
        for number in range(messages):
            raw = f"Subject: in {folder}\r\n\r\nbody {number}\r\n".encode()
            assert conn.append(folder, "", None, raw)[0] == "OK"  # type: ignore[arg-type]
    finally:
        conn.logout()


@pytest.fixture
def seeded(greenmail: Greenmail) -> Iterator[tuple[str, str, str]]:
    """A source with two messages, a Trash folder and a name that is still free.

    Every folder a test makes starts with one of the three, so the cleanup finds it.
    """
    tag = uuid.uuid4().hex[:8]
    source, trash, made = f"E2eFrom{tag}", f"E2eTrash{tag}", f"E2eMade{tag}"
    conn = greenmail.connect(USER)
    try:
        assert conn.create(source)[0] == "OK"
        assert conn.create(trash)[0] == "OK"
        for number in (1, 2):
            raw = f"Subject: end to end {number}\r\n\r\nbody {number}\r\n".encode()
            assert conn.append(source, "", None, raw)[0] == "OK"  # type: ignore[arg-type]
        yield source, trash, made
    finally:
        # Whatever a rename called them; folders below go first.
        for name in sorted(_names(greenmail), key=len, reverse=True):
            if tag in name:
                conn.delete(name)
        conn.logout()


def test_the_writes_through_serve_and_approve(
    greenmail: Greenmail, seeded: tuple[str, str, str], tmp_path: Path
) -> None:
    source, trash, made = seeded
    config = tmp_path / "config.toml"
    _config(greenmail, config, trash)
    env = _environment(tmp_path, config)
    bound = subprocess.run(  # noqa: S603
        [*CLI, "auth", "set", "alice", "--stdin"],
        input=ACCOUNTS[USER] + "\n",
        env=env,
        capture_output=True,
        text=True,
        timeout=STEP_SECONDS,
        check=False,
    )
    assert bound.returncode == 0, bound.stdout + bound.stderr
    sent = _bodies(greenmail, source)
    assert len(sent) == 2

    async def go() -> None:
        params = StdioServerParameters(command=CLI[0], args=[*CLI[1:], "serve"], env=env)
        async with Client(params) as client:

            async def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
                result = await client.call_tool(name, args)
                assert not result.is_error, result.content
                assert result.structured_content is not None
                return dict(result.structured_content)

            async def refs(folder: str) -> list[str]:
                hits = (await call("search", {"folder": folder}))["hits"]
                return [hit["message_ref"] for hit in hits]

            async def write(tool: str, args: dict[str, Any]) -> None:
                proposal = (await call(tool, args))["proposal_id"]
                await asyncio.to_thread(_approve, env, proposal)
                done = await call("commit_write", {"proposal_id": proposal})
                assert done["outcome"] == "done", done

            early = (await call("propose_create_folder", {"path": [made]}))["proposal_id"]
            refused = await client.call_tool("commit_write", {"proposal_id": early})
            assert refused.is_error
            text = str(refused.content[0].text)  # type: ignore[union-attr]
            assert text.startswith("[approval_required] "), text
            assert made not in _names(greenmail)
            await asyncio.to_thread(_approve, env, early)
            assert (await call("commit_write", {"proposal_id": early}))["outcome"] == "done"
            assert made in _names(greenmail)
            assert _folder(greenmail, made) == {}

            await write(
                "propose_move_messages",
                {"message_refs": await refs(source), "target_folder": made},
            )
            assert _bodies(greenmail, made) == sent
            assert _folder(greenmail, source) == {}

            await write("propose_trash_messages", {"message_refs": await refs(made)})
            assert _bodies(greenmail, trash) == sent
            assert _folder(greenmail, made) == {}

            async def rename(args: dict[str, Any]) -> CallToolResult:
                proposal = (await call("propose_rename_folder", args))["proposal_id"]
                await asyncio.to_thread(_approve, env, proposal)
                return await client.call_tool("commit_write", {"proposal_id": proposal})

            def states(result: CallToolResult) -> list[str]:
                assert result.structured_content is not None
                return [folder["state"] for folder in result.structured_content["folders"]]

            # In place, with a folder below.
            old, new = f"{made}Old", f"{made}New"
            _make(greenmail, old, messages=1)
            _make(greenmail, f"{old}.sub", messages=1)
            held = _bodies(greenmail, old), _bodies(greenmail, f"{old}.sub")
            done = await rename({"folder": old, "new_name": new})
            assert not done.is_error, done.content
            assert states(done) == ["renamed", "renamed"]
            assert (_bodies(greenmail, new), _bodies(greenmail, f"{new}.sub")) == held
            assert not {old, f"{old}.sub"} & _names(greenmail)

            # A top-level folder below an existing one.
            moved, parent = f"{made}Moved", f"{made}Parent"
            _make(greenmail, moved, messages=1)
            _make(greenmail, parent)
            held_moved = _bodies(greenmail, moved)
            done = await rename({"folder": moved, "new_parent": parent})
            assert not done.is_error, done.content
            assert states(done) == ["renamed"]
            assert _bodies(greenmail, f"{parent}.{moved}") == held_moved
            assert moved not in _names(greenmail)

            # A nested folder to the top level: GreenMail answers OK and does something else.
            nested, top = f"{parent}.child", f"{made}Top"
            _make(greenmail, nested)
            wrong = await rename({"folder": nested, "new_name": top, "to_top_level": True})
            assert wrong.is_error, wrong.content
            assert wrong.structured_content is not None
            assert wrong.structured_content["outcome"] == "unknown"
            assert [(s["command"], s["status"]) for s in wrong.structured_content["steps"]] == [
                ("RENAME", "ok")
            ]
            assert states(wrong) == ["unknown"]
            assert "subscriptions_unchanged" in wrong.structured_content["write_notes"]
            assert top not in _names(greenmail)

            await write("propose_delete_folder", {"folder": made})
            assert made not in _names(greenmail)
            assert {source, trash} <= _names(greenmail)
            assert _bodies(greenmail, trash) == sent

    asyncio.run(asyncio.wait_for(go(), TIMEOUT_SECONDS))

    # Both processes used the data directory of the environment given to them.
    [audit] = [p for p in (tmp_path / "home").rglob("audit") if p.is_dir()]
    assert any(path.name.startswith("commits.") for path in audit.iterdir())
