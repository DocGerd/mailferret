"""``rename_folder`` against GreenMail (PLAN §3.4, T-35)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mailferret.approval import AuditLog, DecisionRecord
from mailferret.query.deadline import Deadline
from tests.integration.conftest import Greenmail
from tests.integration.test_write_delete_folder import Mailbox, Writer
from tests.support.write_modules import write_package

OP = "rename_folder"


@pytest.fixture
def w() -> Iterator[SimpleNamespace]:
    with write_package() as modules:
        yield modules


class Rig:
    def __init__(self, mailbox: Mailbox, w: SimpleNamespace, directory: Path) -> None:
        self.w, self.mailbox = w, mailbox
        # Every change of parent needs a configured one: GreenMail has no SPECIAL-USE.
        trash = mailbox.create("-trash")
        # ``Writer`` for its connection and store; its engine enables another operation.
        self.writer = Writer(w, mailbox.greenmail, directory)
        policy = w.api.WritePolicy(
            "work", frozenset({OP}), trash_folder=trash, limits=self.writer.limits
        )
        self.engine = w.engine.Engine(
            {"work": (policy, self.writer)}, self.writer.store, AuditLog(directory / "rename-audit")
        )

    def commit(self, folder: str, **change: Any) -> Any:
        proposed = self.engine.propose(
            "work",
            OP,
            self.w.rename_folder.RenameRequest(folder, **change),
            read=self.writer.read,
            deadline=Deadline.from_limits(self.writer.limits),
        )
        store = self.writer.store
        stored = store.read_proposal(proposed.proposal_id)
        assert stored is not None
        now = datetime.fromtimestamp(int(time.time()), UTC)
        store.write_decision(DecisionRecord(proposed.proposal_id, "approved", stored.sha256, now))
        return self.engine.commit(proposed.proposal_id).outcome

    def subscribed(self) -> set[str]:
        def read(conn: Any) -> set[str]:
            status, lines = conn.lsub('""', '"*"')
            assert status == "OK"
            return {
                line.rsplit(b" ", 1)[1].strip(b'"').decode()
                for line in lines
                if isinstance(line, bytes)
            }

        return {n for n in self.mailbox.run(read) if n.startswith(self.mailbox.prefix)}


@pytest.fixture
def rig(greenmail: Greenmail, w: SimpleNamespace, tmp_path: Path) -> Iterator[Rig]:
    mailbox = Mailbox(greenmail)
    made = Rig(mailbox, w, tmp_path)
    yield made
    made.engine.close()
    made.writer.engine.close()
    # Whatever a rename called them.
    for name in sorted(mailbox.listing(), key=len, reverse=True):
        if mailbox.prefix in name:
            mailbox.run(lambda conn, name=name: conn.delete(name))


def _outside(snapshot: dict[str, Any], *roots: str) -> dict[str, Any]:
    return {
        name: value
        for name, value in snapshot.items()
        if not any(name == root or name.startswith(root + ".") for root in roots)
    }


def test_a_rename_in_place_with_folders_below_and_subscriptions(rig: Rig) -> None:
    box = rig.mailbox
    source = box.create("-old", messages=2)
    box.create("-old.a", messages=1)
    box.create("-old.a.b")
    box.create("-oldest", messages=1)
    target = f"{box.prefix}-new"
    before = box.snapshot()

    result = rig.commit(source, new_name=target)

    assert (result.outcome, [f.state for f in result.folders]) == ("done", ["renamed"] * 3)
    after = box.snapshot()
    assert _outside(after, target) == _outside(before, source)
    for suffix in ("", ".a", ".a.b"):
        # GreenMail keeps messages and flags; the UIDVALIDITY is not asserted.
        assert after[target + suffix][1] == before[source + suffix][1]
    assert not any(n == source or n.startswith(source + ".") for n in box.listing())
    assert {n for n in rig.subscribed() if "-new" in n} == {target, f"{target}.a", f"{target}.a.b"}


def test_a_top_level_folder_moves_below_an_existing_one(rig: Rig) -> None:
    box = rig.mailbox
    source = box.create("-move", messages=1)
    parent = box.create("-parent")

    result = rig.commit(source, new_parent=parent)

    assert result.outcome == "done", result
    assert f"{parent}.{source}" in box.listing()
    assert source not in box.listing()


def test_a_nested_folder_moved_to_the_top_level_is_unknown(rig: Rig) -> None:
    box = rig.mailbox
    box.create("-parent")
    source = box.create("-parent.child")

    result = rig.commit(source, new_name=f"{box.prefix}-top", to_top_level=True)

    assert result.outcome == "unknown", result
    assert [(s.command, s.status) for s in result.steps] == [("RENAME", "ok")]
    assert "subscriptions_unchanged" in result.notes
