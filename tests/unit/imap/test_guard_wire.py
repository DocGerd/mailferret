"""R1-R3, T-10 on the wire: a real session against the recording fake server.

The wire is compared with the allowlist, not with the guard's own log.
"""

from __future__ import annotations

import re
import traceback
from typing import Any

import pytest

from mailferret.imap import (
    CommandRejected,
    LiteralItem,
    LoginInputRefused,
    ReadOnlySession,
    ReadOnlyViolation,
    SessionError,
    fetch_caps,
)
from mailferret.imap.transport import _Client
from mailferret.limits import Limits
from tests.support.imap_fake import FakeImapServer
from tests.unit.imap.conftest import Opener

OK = "{tag} OK done\r\n"

# A§6, written out here on purpose and never imported from the guard, so widening the guard's
# lists cannot make this test pass.
A6_VERBS = frozenset(
    {
        "CAPABILITY",
        "NOOP",
        "LOGOUT",
        "STARTTLS",
        "LOGIN",
        "AUTHENTICATE",
        "ID",
        "NAMESPACE",
        "LIST",
        "LSUB",
        "STATUS",
        "EXAMINE",
        "CLOSE",
        "UNSELECT",
        "SEARCH",
        "FETCH",
        "SORT",
        "THREAD",
    }
)
A6_UID_VERBS = frozenset({"SEARCH", "FETCH", "SORT", "THREAD"})
A6_FETCH_ITEMS = frozenset(
    {"UID", "FLAGS", "INTERNALDATE", "RFC822.SIZE", "ENVELOPE", "BODYSTRUCTURE", "RFC822.HEADER"}
)
_ITEM_TOKEN = re.compile(r"BODY\.PEEK\[[^\]]*\](?:<\d+\.\d+>)?|[A-Za-z0-9.]+(?:\[[^\]]*\])?")


def fetch_items_allowed(line: str) -> bool:
    """Every item after ``FETCH <set>`` is an A§6 item or a ``BODY.PEEK[...]`` with a partial."""
    items = re.split(r"\bFETCH [0-9*:,]+ ", line, maxsplit=1)[-1]
    tokens = _ITEM_TOKEN.findall(items.strip("()"))
    return bool(tokens) and all(t in A6_FETCH_ITEMS or t.startswith("BODY.PEEK[") for t in tokens)


def verb_allowed(verb: str, sub: str | None) -> bool:
    return verb in A6_VERBS if sub is None else verb == "UID" and sub in A6_UID_VERBS


@pytest.mark.parametrize(
    ("line", "allowed"),
    [
        ("A1 UID FETCH 1 (UID FLAGS BODY.PEEK[HEADER.FIELDS (FROM TO)] BODYSTRUCTURE)", True),
        ("A1 FETCH 1:* BODY.PEEK[1.2.MIME]<0.100>", True),
        ("A1 UID FETCH 1 RFC822.TEXT", False),
        ("A1 UID FETCH 1 (UID RFC822.TEXT)", False),
        ("A1 UID FETCH 1 RFC822", False),
        ("A1 UID FETCH 1 BODY[]", False),
        ("A1 UID FETCH 1 (FLAGS BODY[TEXT])", False),
    ],
)
def test_the_wire_checker_itself_denies_what_a6_denies(line: str, allowed: bool) -> None:
    assert fetch_items_allowed(line) is allowed


def _script(server: FakeImapServer) -> None:
    server.on("LIST", [b'* LIST () "/" INBOX\r\n', OK])
    server.on("STATUS", [b"* STATUS INBOX (MESSAGES 3)\r\n", OK])
    server.on("NAMESPACE", [b'* NAMESPACE (("" "/")) NIL NIL\r\n', OK])
    server.on("EXAMINE", [b"* 3 EXISTS\r\n* OK [UIDVALIDITY 7] ok\r\n", OK])
    server.on("UID SEARCH", [b"* SEARCH 1 2 3\r\n", OK])
    server.on("UID SORT", [b"* SORT 3 2 1\r\n", OK])
    server.on("UID THREAD", [b"* THREAD (1 2)(3)\r\n", OK])
    server.on("UID FETCH", [b"* 1 FETCH (UID 1 FLAGS (\\Seen))\r\n", OK])
    server.on("LOGIN", [OK])


def _verbs(server: FakeImapServer) -> list[str]:
    return [f"UID {c.sub}" if c.sub else c.verb for c in server.commands]


def test_wire_survey_every_session_method_stays_on_the_allowlist(
    server: FakeImapServer, opener: Opener
) -> None:
    _script(server)
    session = opener(server)
    session.login("user@example.com", "secret")
    session.noop()
    session.namespace()
    session.list_folders()
    session.folder_status("INBOX", ["MESSAGES"])
    session.examine("INBOX")
    session.search(["ALL"])
    session.sort(["DATE"], ["ALL"])
    session.thread("REFERENCES", ["ALL"])
    session.fetch(
        [1],
        ["UID", "FLAGS", "BODY.PEEK[HEADER.FIELDS (FROM TO)]", "BODYSTRUCTURE"],
        caps=fetch_caps(Limits(), LiteralItem.HEADER, 1),
    )
    session.close_folder()
    session.logout()
    verbs = _verbs(server)
    assert "EXAMINE" in verbs
    assert all(verb_allowed(c.verb, c.sub) for c in server.commands)
    assert "SELECT" not in verbs
    fetches = [c.line for c in server.commands if "FETCH" in (c.verb, c.sub)]
    assert fetches
    assert all(fetch_items_allowed(line) for line in fetches)
    assert any("BODY.PEEK[HEADER.FIELDS (FROM TO)]" in line for line in server.wire)


def test_no_session_method_can_reach_a_write_verb() -> None:
    public = {name for name in dir(ReadOnlySession) if not name.startswith("_")}
    for forbidden in ("select", "store", "append", "copy", "move", "delete", "expunge"):
        assert not any(forbidden in name for name in public)
    assert not hasattr(ReadOnlySession, "client")
    assert not hasattr(ReadOnlySession, "_client_public")


def test_examine_never_selects(server: FakeImapServer, opener: Opener) -> None:
    _script(server)
    session = opener(server)
    session.login("user@example.com", "secret")
    session.examine("INBOX")
    assert [c.verb for c in server.commands if c.verb in {"SELECT", "EXAMINE"}] == ["EXAMINE"]


def test_literal_plus_is_hidden_from_imapclient_but_not_from_our_flags(
    tls_material: Any, opener: Opener
) -> None:
    caps = ["IMAP4rev1", "LITERAL+"]
    with FakeImapServer(
        tls=tls_material, implicit_tls=True, capabilities=caps, literal_plus=True
    ) as server:
        _script(server)
        session = opener(server)
        assert "LITERAL+" in session.capabilities.raw
        assert session._client.has_capability("LITERAL+") is False
        assert session._client.has_capability(b"literal+") is False
        assert session._client.has_capability("IMAP4rev1") is True
        session.login("user@example.com", "secret")
        session.search(["TEXT", "café"], charset="UTF-8")
        assert any(line.startswith("<literal 5>") for line in server.wire)
        assert not any("+}" in line for line in server.wire)
        sent = [c for c in server.commands if c.sub == "SEARCH"]
        assert len(sent) == 1
        literal_at = server.wire.index(next(w for w in server.wire if w.startswith("<literal")))
        assert any("{5}" in w for w in server.wire[:literal_at])


def test_literal_plus_is_refused_by_the_gate_even_when_imapclient_would_send_it(
    tls_material: Any, opener: Opener, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the ``has_capability`` hide disabled, the gate alone stops ``{n+}``."""
    monkeypatch.setattr(_Client, "has_capability", lambda self, cap: cap == "LITERAL+")
    with FakeImapServer(
        tls=tls_material, implicit_tls=True, capabilities=["IMAP4rev1", "LITERAL+"]
    ) as server:
        _script(server)
        session = opener(server)
        session.login("user@example.com", "secret")
        with pytest.raises(ReadOnlyViolation) as err:
            session.search(["TEXT", "café"], charset="UTF-8")
        assert err.value.reason in {"literal_plus_refused", "line_break_in_command"}
        assert not any(w.startswith("<literal") for w in server.wire)
        assert not session.usable


@pytest.mark.parametrize(
    "atom", ["{00000000005+}", "{" + "0" * 40 + "5+}", "{" + "0" * 5000 + "5+}"]
)
def test_a_padded_literal_plus_atom_in_search_text_never_reaches_the_wire(
    tls_material: Any, opener: Opener, atom: str
) -> None:
    """imapclient leaves such an atom unquoted; the gate refuses it by its shape alone."""
    with FakeImapServer(
        tls=tls_material, implicit_tls=True, capabilities=["IMAP4rev1", "LITERAL+"]
    ) as server:
        _script(server)
        session = opener(server)
        session.login("user@example.com", "secret")
        with pytest.raises(ReadOnlyViolation) as err:
            session.search(["TEXT", atom])
        assert err.value.reason == "literal_plus_refused"
        assert not any("SEARCH" in c.line for c in server.commands)
        assert not any("+}" in w for w in server.wire)
        assert not session.usable


def test_literal_plus_is_refused_when_the_server_does_not_advertise_it(
    tls_material: Any, opener: Opener, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_Client, "has_capability", lambda self, cap: cap == "LITERAL+")
    with FakeImapServer(tls=tls_material, implicit_tls=True) as server:
        _script(server)
        session = opener(server)
        session.login("user@example.com", "secret")
        assert "LITERAL+" not in session.capabilities.raw
        with pytest.raises(ReadOnlyViolation):
            session.search(["TEXT", "café"], charset="UTF-8")
        assert not any(w.startswith("<literal") for w in server.wire)


def test_a_search_literal_carrying_a_store_never_reaches_the_wire_as_a_command(
    tls_material: Any, opener: Opener
) -> None:
    """The issue #7 probe against a server that rejects literals with a tagged BAD."""
    with FakeImapServer(
        tls=tls_material, implicit_tls=True, capabilities=["IMAP4rev1"], literals=False
    ) as server:
        _script(server)
        session = opener(server)
        session.login("user@example.com", "secret")
        assert "LITERAL+" not in session.capabilities.raw
        probe = "é\r\nA9 UID STORE 1:* +FLAGS (\\Seen)\r\n"
        with pytest.raises(SessionError):
            session.search(["TEXT", probe], charset="UTF-8")
        assert not any("STORE" in c.line for c in server.commands)
        assert not any("STORE" in w for w in server.wire if w.startswith("<literal"))


def test_embedded_crlf_in_a_login_is_stopped_by_the_gate_not_by_imaplib(
    server: FakeImapServer, opener: Opener, capfd: pytest.CaptureFixture[str]
) -> None:
    """Straight through ``_new_tag`` + ``send`` of a live session: imaplib's own control-character
    refusal (``login``, 3.13 and later) is never reached, so only the gate can stop the line."""
    _script(server)
    session = opener(server)
    secret = "hunter2-CANARY"  # noqa: S105  # pii-check: ignore
    imap = session._imap
    tag = imap._new_tag()
    with pytest.raises(ReadOnlyViolation) as err:
        imap.send(tag + f' LOGIN "user" "{secret}\r\nA9 NOOP"\r\n'.encode())
    shown = "".join(traceback.format_exception(err.value)) + repr(err.value) + str(err.value)
    assert secret not in shown
    assert err.value.reason == "line_break_in_command"
    assert not any(c.verb in ("NOOP", "LOGIN") for c in server.commands)
    captured = capfd.readouterr()
    assert secret not in captured.out + captured.err
    assert server.wire_of(1).count("A9 NOOP") == 0
    assert not session.usable


def test_embedded_crlf_in_a_login_via_imaplib_never_becomes_a_second_command(
    server: FakeImapServer, opener: Opener
) -> None:
    """Imaplib's own refusal (3.13 and later, the floor); the gate above is the guarantee."""
    _script(server)
    session = opener(server)
    with pytest.raises((ReadOnlyViolation, ValueError)):
        session._imap.login("user", "pw\r\nA9 NOOP")
    assert not any(c.verb == "NOOP" for c in server.commands)
    assert server.wire_of(1).count("A9 NOOP") == 0


def test_embedded_crlf_through_the_session_is_refused_before_any_byte(
    server: FakeImapServer, opener: Opener
) -> None:
    """imapclient refuses CR/LF in arguments first; the session maps it to a fixed error."""
    _script(server)
    session = opener(server)
    before = len(server.commands)
    with pytest.raises(SessionError) as err:
        session.login("user", "pw\r\nA9 NOOP")
    assert "A9" not in repr(err.value) + str(err.value)
    assert len(server.commands) == before


@pytest.mark.parametrize(
    ("login", "secret"),
    [("usér", "pw-CANARY-1"), ("user", "sécret-CANARY"), ("user", "üñî")],
)
def test_login_takes_ascii_str_only_and_sends_nothing_otherwise(
    server: FakeImapServer,
    opener: Opener,
    login: str,
    secret: str,
    capfd: pytest.CaptureFixture[str],
) -> None:
    _script(server)
    session = opener(server)
    before = len(server.commands)
    with pytest.raises(LoginInputRefused) as err:
        session.login(login, secret)
    shown = "".join(traceback.format_exception(err.value)) + repr(err.value) + str(err.value)
    shown += repr(err.value.args)
    assert secret not in shown
    assert err.value.__context__ is None and err.value.__cause__ is None
    captured = capfd.readouterr()
    assert secret not in captured.out + captured.err
    assert len(server.commands) == before
    assert session.usable


@pytest.mark.parametrize("bad", [b"secret", bytearray(b"x"), None, 5])
def test_login_refuses_anything_but_str(server: FakeImapServer, opener: Opener, bad: Any) -> None:
    session = opener(server)
    with pytest.raises(LoginInputRefused):
        session.login("user", bad)
    with pytest.raises(LoginInputRefused):
        session.login(bad, "secret")


def test_plain_login_carries_utf8_through_the_gate(server: FakeImapServer, opener: Opener) -> None:
    session = opener(server)
    session.plain_login("usér", "sécret")
    assert any(c.verb == "AUTHENTICATE" for c in server.commands)
    assert session.usable


def test_a_tagged_no_after_login_keeps_the_session(server: FakeImapServer, opener: Opener) -> None:
    server.on("EXAMINE", ["{tag} NO café-Needle missing\r\n"], once=True)
    _script(server)
    session = opener(server)
    session.login("user@example.com", "secret")
    with pytest.raises(CommandRejected) as err:
        session.examine("Nope")
    assert err.value.completion == "NO"
    assert "Needle" not in str(err.value) + repr(err.value.args)
    assert session.usable
    session.noop()


def _close_wire(server: FakeImapServer, opener: Opener) -> list[str]:
    _script(server)
    session = opener(server)
    session.login("user@example.com", "secret")
    session.refresh_capabilities()
    session.examine("INBOX")
    server.commands.clear()
    session.close_folder()
    return _verbs(server)


def test_close_folder_uses_unselect_when_advertised(server: FakeImapServer, opener: Opener) -> None:
    server.capabilities = [*server.capabilities, "UNSELECT"]
    verbs = _close_wire(server, opener)
    assert "UNSELECT" in verbs
    assert "CLOSE" not in verbs
    assert all(verb_allowed(v, None) for v in verbs)


def test_close_folder_falls_back_to_close_without_unselect(
    server: FakeImapServer, opener: Opener
) -> None:
    verbs = _close_wire(server, opener)
    assert "CLOSE" in verbs
    assert "UNSELECT" not in verbs


@pytest.mark.parametrize(("cap", "verb"), [("UNSELECT", "UNSELECT"), (None, "CLOSE")])
def test_close_folder_maps_a_tagged_no_the_same_for_both_commands(
    server: FakeImapServer, opener: Opener, cap: str | None, verb: str
) -> None:
    if cap:
        server.capabilities = [*server.capabilities, cap]
    server.on(verb, ["{tag} NO café-Needle gone\r\n"])
    _script(server)
    session = opener(server)
    session.login("user@example.com", "secret")
    session.refresh_capabilities()
    session.examine("INBOX")
    server.commands.clear()
    with pytest.raises(CommandRejected) as err:
        session.close_folder()
    assert err.value.completion == "NO"
    assert "Needle" not in str(err.value) + repr(err.value.args)
    assert [c.verb for c in server.commands] == [verb]
