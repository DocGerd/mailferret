"""imapclient's parser quirks the session absorbs, pinned on every minor (A§2.2, T-08)."""

from __future__ import annotations

import pytest

from mailferret.imap import ReadOnlySession, ServerError, fetch_caps
from mailferret.limits import Limits
from tests.support.imap_fake import FakeImapServer
from tests.unit.imap.conftest import Opener

OK = "{tag} OK done\r\n"
LEAF = '("TEXT" "PLAIN" NIL NIL NIL "7BIT" 1 1 NIL NIL NIL NIL)'


def _selected(server: FakeImapServer, opener: Opener) -> ReadOnlySession:
    server.on("EXAMINE", ["* 3 EXISTS\r\n* OK [UIDVALIDITY 7] ok\r\n", OK])
    session = opener(server)
    session.login("user@example.com", "secret")
    session.examine("INBOX")
    return session


def test_a_structure_too_deep_for_the_parser_keeps_the_session(
    server: FakeImapServer, opener: Opener
) -> None:
    """The whole response was read before the parser recursed, so nothing is left unread."""
    depth = 3000
    structure = "(" * depth + LEAF + ' "MIXED" NIL NIL NIL)' * depth
    server.on("UID FETCH", [f"* 1 FETCH (UID 1 BODYSTRUCTURE {structure})\r\n", OK])
    session = _selected(server, opener)
    caps = fetch_caps(Limits(), None, 1)
    with pytest.raises(ServerError) as err:
        session.fetch([1], ["BODYSTRUCTURE"], caps=caps)
    assert err.value.session_usable
    assert session.usable
    assert session.noop() is None


def test_a_sort_answered_with_only_ok_is_an_empty_result_and_the_session_lives(
    server: FakeImapServer, opener: Opener
) -> None:
    """imapclient splits ``None`` when no SORT line comes: a plain OK means no match."""
    server.on("UID SORT", [OK])
    session = _selected(server, opener)
    assert session.sort(["ARRIVAL"], ["ALL"]) == []
    assert session.usable
    assert session.noop() is None
