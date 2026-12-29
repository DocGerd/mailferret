"""``delete_folder`` against GreenMail (PLAN §3.4, T-34)."""

from __future__ import annotations

import imaplib
import re
import time
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mailferret.approval import ApprovalStore, AuditLog, DecisionRecord
from mailferret.imap import TlsMode, connect
from mailferret.limits import Limits
from mailferret.query.deadline import Deadline
from tests.integration.conftest import ACCOUNTS, HOST, Greenmail
from tests.support.write_modules import write_package

USER = "bob@example.com"
OTHER = "alice@example.com"
OP = "delete_folder"
MESSAGE = b"From: user@example.com\r\nSubject: kept\r\n\r\nbody\r\n"

Snapshot = dict[str, tuple[bytes, list[bytes]]]


@pytest.fixture
def w() -> Iterator[SimpleNamespace]:
    with write_package() as modules:
        yield modules


class Mailbox:
    """A raw client of the account, for setting up and looking."""

    def __init__(self, greenmail: Greenmail, user: str = USER) -> None:
        self.greenmail, self.user = greenmail, user
        self.created: list[str] = []
        self.prefix = f"w12-{uuid.uuid4().hex[:8]}"

    def run(self, work: Callable[[imaplib.IMAP4_SSL], Any]) -> Any:
        conn = self.greenmail.connect(self.user)
        try:
            return work(conn)
        finally:
            conn.logout()

    def create(self, suffix: str, *flags: str, messages: int = 0) -> str:
        name = f"{self.prefix}{suffix}"

        def make(conn: imaplib.IMAP4_SSL) -> None:
            assert conn.create(name)[0] == "OK"
            conn.subscribe(name)
            for _ in range(messages):
                joined = f"({' '.join(flags)})"
                assert conn.append(name, joined, None, MESSAGE)[0] == "OK"  # type: ignore[arg-type]

        self.run(make)
        self.created.append(name)
        return name

    def listing(self) -> dict[str, str]:
        """Name to attributes, as the plain LIST gives them."""

        def read(conn: imaplib.IMAP4_SSL) -> dict[str, str]:
            status, lines = conn.list()
            assert status == "OK"
            found = {}
            for line in lines:
                assert isinstance(line, bytes)
                match = re.fullmatch(rb'\((.*?)\) "\." "?(.*?)"?', line)
                assert match, line
                found[match.group(2).decode()] = match.group(1).decode()
            return found

        return dict(self.run(read))

    def snapshot(self) -> Snapshot:
        """Per selectable folder: its STATUS and every UID with its flags."""
        names = [n for n, flags in self.listing().items() if "noselect" not in flags.lower()]

        def read(conn: imaplib.IMAP4_SSL) -> Snapshot:
            snap: Snapshot = {}
            for name in names:
                status, counts = conn.status(f'"{name}"', "(MESSAGES UIDNEXT UIDVALIDITY UNSEEN)")
                assert status == "OK", name
                assert conn.select(f'"{name}"', readonly=True)[0] == "OK", name
                _, data = conn.uid("FETCH", "1:*", "(FLAGS)")
                flags = sorted(
                    d.replace(b"\\Recent", b"").split(b"(", 1)[1]
                    for d in data
                    if isinstance(d, bytes)
                )
                assert isinstance(counts[0], bytes)
                snap[name] = (counts[0].split(b"(", 1)[1], flags)
            return snap

        return dict(self.run(read))

    def clean(self) -> None:
        left = self.listing()
        for name in sorted(self.created, key=len, reverse=True):
            if name in left:
                self.run(lambda conn, name=name: conn.delete(name))


@pytest.fixture
def mailbox(greenmail: Greenmail) -> Iterator[Mailbox]:
    made = Mailbox(greenmail)
    yield made
    made.clean()


class Writer:
    """The engine of one account on GreenMail, as ``server/write_tools`` wires it."""

    def __init__(self, w: SimpleNamespace, greenmail: Greenmail, directory: Path) -> None:
        self.w, self.greenmail = w, greenmail
        self.limits = Limits()
        self.store = ApprovalStore(directory / "approvals")
        policy = w.api.WritePolicy("work", frozenset({OP}), limits=self.limits)
        self.engine = w.engine.Engine(
            {"work": (policy, self)}, self.store, AuditLog(directory / "audit")
        )

    def connect(self, scope: Any, handle: Any, *, deadline: float, started: float) -> Any:
        return self.w.session.connect_write(
            HOST,
            self.greenmail.imaps_port,
            TlsMode.IMPLICIT,
            scope=scope,
            deadline=deadline,
            started=started,
            limits=self.limits,
            ca_file=self.greenmail.ca_file,
            handle=handle,
        )

    def log_in(self, session: Any) -> None:
        session.login(USER, ACCOUNTS[USER])

    def read(self, work: Callable[[Any], Any]) -> Any:
        session = connect(
            HOST,
            self.greenmail.imaps_port,
            TlsMode.IMPLICIT,
            limits=self.limits,
            ca_file=self.greenmail.ca_file,
        )
        try:
            session.login(USER, ACCOUNTS[USER])
            session.refresh_capabilities()
            result = work(session)
            session.logout()
            return result
        finally:
            session.close()

    def propose(self, name: str) -> Any:
        return self.engine.propose(
            "work", OP, name, read=self.read, deadline=Deadline.from_limits(self.limits)
        )

    def approved(self, name: str) -> str:
        proposal_id: str = self.propose(name).proposal_id
        stored = self.store.read_proposal(proposal_id)
        assert stored is not None
        now = datetime.fromtimestamp(int(time.time()), UTC)
        self.store.write_decision(DecisionRecord(proposal_id, "approved", stored.sha256, now))
        return proposal_id


@pytest.fixture
def writer(w: SimpleNamespace, greenmail: Greenmail, tmp_path: Path) -> Iterator[Writer]:
    made = Writer(w, greenmail, tmp_path)
    yield made
    made.engine.close()


def test_an_empty_folder_is_deleted_and_nothing_else_changes(
    mailbox: Mailbox, writer: Writer
) -> None:
    empty = mailbox.create("-empty")
    mailbox.create("-other", messages=2)
    mailbox.create("-emptyer")
    before = mailbox.snapshot()
    other = Mailbox(mailbox.greenmail, OTHER)
    untouched = other.snapshot()

    proposal = writer.approved(empty)
    assert mailbox.snapshot() == before

    result = writer.engine.commit(proposal).outcome

    # GreenMail answers the UNSUBSCRIBE that follows a DELETE with NO.
    assert (result.outcome, result.notes) == ("done", ("unsubscribe_failed",))
    assert [(s.command, s.status) for s in result.steps] == [
        ("DELETE", "ok"),
        ("UNSUBSCRIBE", "refused"),
    ]
    assert [(f.name, f.state) for f in result.folders] == [(empty, "deleted")]
    del before[empty]
    assert mailbox.snapshot() == before
    assert other.snapshot() == untouched
    assert empty not in mailbox.listing()


@pytest.mark.parametrize("flags", [(), ("\\Deleted",)])
def test_a_folder_with_a_message_is_refused(
    w: SimpleNamespace, mailbox: Mailbox, writer: Writer, flags: tuple[str, ...]
) -> None:
    name = mailbox.create("-full", *flags, messages=1)
    before = mailbox.snapshot()
    with pytest.raises(w.api.WriteError) as caught:
        writer.propose(name)
    assert caught.value.code == "refused" and "not empty" in str(caught.value)
    assert mailbox.snapshot() == before


def test_a_folder_with_a_child_is_refused(
    w: SimpleNamespace, mailbox: Mailbox, writer: Writer
) -> None:
    parent = mailbox.create("-parent")
    mailbox.create("-parent.child")
    # GreenMail marks no parent, so only the listed name shows the child.
    assert "children" not in mailbox.listing()[parent].lower()
    before = mailbox.snapshot()
    with pytest.raises(w.api.WriteError) as caught:
        writer.propose(parent)
    assert caught.value.code == "refused" and "below it" in str(caught.value)
    assert mailbox.snapshot() == before


def test_a_commit_without_a_decision_changes_nothing(
    w: SimpleNamespace, mailbox: Mailbox, writer: Writer
) -> None:
    name = mailbox.create("-undecided")
    proposal = writer.propose(name).proposal_id
    before = mailbox.snapshot()
    with pytest.raises(w.api.WriteError) as caught:
        writer.engine.commit(proposal)
    assert caught.value.code == "approval_required"
    assert mailbox.snapshot() == before
    assert name in mailbox.listing()


def test_the_server_has_no_namespace_or_special_use(writer: Writer) -> None:
    capabilities = writer.read(lambda session: session.capabilities)
    assert not capabilities.namespace and not capabilities.special_use


def test_mail_that_arrived_and_left_again_is_state_changed(
    w: SimpleNamespace, mailbox: Mailbox, writer: Writer
) -> None:
    name = mailbox.create("-busy")
    proposal = writer.approved(name)

    def deliver_and_remove(conn: imaplib.IMAP4_SSL) -> None:
        assert conn.append(name, "", None, MESSAGE)[0] == "OK"  # type: ignore[arg-type]
        assert conn.select(name)[0] == "OK"
        conn.store("1:*", "+FLAGS", "(\\Deleted)")
        conn.expunge()

    mailbox.run(deliver_and_remove)
    before = mailbox.snapshot()
    with pytest.raises(w.api.WriteError) as caught:
        writer.engine.commit(proposal)
    assert caught.value.code == "state_changed"
    assert mailbox.snapshot() == before
    assert name in mailbox.listing()
