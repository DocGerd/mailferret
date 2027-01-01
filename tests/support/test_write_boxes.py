"""``RENAME`` and ``LSUB`` of ``write_boxes``, driven by plain ``imaplib``."""

from __future__ import annotations

import imaplib
import re
import ssl
from collections.abc import Iterator

import pytest

from tests.support.imap_fake import TlsMaterial
from tests.support.write_boxes import Box, Message, quoted

_NAME = re.compile(r'\(([^)]*)\) "(.)" "(.*)"')


@pytest.fixture
def box(tls_material: TlsMaterial) -> Iterator[Box]:
    with Box(tls_material) as made:
        made.add("a")
        made.add("a/b")
        made.add("a/b/c")
        made.add("ab")
        made.add("p")
        made.subscribed = {"a", "a/b"}
        yield made


@pytest.fixture
def client(box: Box) -> Iterator[imaplib.IMAP4_SSL]:
    context = ssl.create_default_context(cafile=str(box.tls.cert_file))
    imap = imaplib.IMAP4_SSL("127.0.0.1", box.server.port, ssl_context=context, timeout=10)
    imap.login("user@example.com", "secret")
    yield imap
    imap.shutdown()


def _rename(client: imaplib.IMAP4_SSL, old: str, new: str) -> str:
    return client.rename(quoted(old), quoted(new))[0]


def _read(answer: tuple[str, list[object]]) -> dict[str, str]:
    """Name to attributes."""
    status, lines = answer
    assert status == "OK"
    found = [_NAME.fullmatch(line.decode()) for line in lines if isinstance(line, bytes)]
    return {m[3]: m[1] for m in found if m}


def _names(client: imaplib.IMAP4_SSL) -> set[str]:
    return set(_read(client.list()))


def _subscribed(client: imaplib.IMAP4_SSL) -> set[str]:
    return set(_read(client.lsub('""', '"*"')))


BEFORE = {"INBOX", "a", "a/b", "a/b/c", "ab", "p"}


def test_a_rename_takes_the_folders_below_and_leaves_the_subscriptions(
    box: Box, client: imaplib.IMAP4_SSL
) -> None:
    validity = box.folders["a/b"].uidvalidity
    box.deliver("a/b", Message())
    assert _rename(client, "a", "p/q") == "OK"
    assert _names(client) == {"INBOX", "ab", "p", "p/q", "p/q/b", "p/q/b/c"}
    moved = box.folders["p/q/b"]
    assert (moved.name, moved.uidvalidity, sorted(moved.messages)) == ("p/q/b", validity, [1])
    assert _subscribed(client) == {"a", "a/b"}
    assert box.writes() == ['RENAME "a" "p/q"']


@pytest.mark.parametrize(
    ("old", "new"), [("nope", "x"), ("a", "ab"), ("a", "Inbox")], ids=["source", "target", "inbox"]
)
def test_a_rename_that_cannot_be_done_is_answered_no(
    client: imaplib.IMAP4_SSL, old: str, new: str
) -> None:
    assert _rename(client, old, new) == "NO"
    assert _names(client) == BEFORE


@pytest.mark.parametrize("creates", [True, False])
def test_missing_parents(box: Box, client: imaplib.IMAP4_SSL, creates: bool) -> None:
    box.rename_creates_parents = creates
    assert _rename(client, "a/b", "x/y/b") == "OK"
    assert {"x/y/b", "x/y/b/c"} <= _names(client)
    assert ({"x", "x/y"} <= _names(client)) is creates


def test_renaming_inbox_moves_the_mail(box: Box, client: imaplib.IMAP4_SSL) -> None:
    box.add("INBOX/sub")
    box.deliver("INBOX", Message())
    assert _rename(client, "inbox", "kept") == "OK"
    assert {"INBOX", "INBOX/sub", "kept"} <= _names(client)
    assert (box.uids("INBOX"), box.uids("kept")) == ([], [1])


@pytest.mark.parametrize("says_no", [False, True])
def test_an_answer_the_listing_contradicts(
    box: Box, client: imaplib.IMAP4_SSL, says_no: bool
) -> None:
    box.rename_says_no = says_no
    box.rename_leaves = set() if says_no else set(BEFORE)
    assert _rename(client, "a", "z") == ("NO" if says_no else "OK")
    assert ("z" in _names(client)) is says_no


@pytest.mark.parametrize("says_no", [False, True])
def test_folders_left_behind(box: Box, client: imaplib.IMAP4_SSL, says_no: bool) -> None:
    box.rename_says_no = says_no
    box.rename_leaves = {"a/b/c"}
    assert _rename(client, "a", "z") == ("NO" if says_no else "OK")
    assert _names(client) == {"INBOX", "a/b/c", "ab", "p", "z", "z/b"}


def test_a_third_name(box: Box, client: imaplib.IMAP4_SSL) -> None:
    box.rename_third_name = "p/a"
    assert _rename(client, "a", "z") == "OK"
    assert _names(client) == {"INBOX", "ab", "p", "p/a", "p/a/b", "p/a/b/c"}


def test_a_new_name_listed_unselectable(box: Box, client: imaplib.IMAP4_SSL) -> None:
    box.rename_unselectable = True
    assert _rename(client, "a", "z") == "OK"
    listed = _read(client.list())
    assert [listed[n] for n in ("z", "z/b", "z/b/c", "p")] == ["\\Noselect"] * 3 + [""]


def test_the_server_moves_the_subscriptions(box: Box, client: imaplib.IMAP4_SSL) -> None:
    box.subscriptions = "moved"
    assert _rename(client, "a", "z") == "OK"
    assert _subscribed(client) == {"z", "z/b"}


def test_the_server_refuses_subscription_changes(box: Box, client: imaplib.IMAP4_SSL) -> None:
    box.subscriptions = "refused"
    assert client.subscribe('"p"')[0] == "NO"
    assert client.unsubscribe('"a"')[0] == "NO"
    assert _subscribed(client) == {"a", "a/b"}


def test_lsub_shows_a_name_that_list_does_not(box: Box, client: imaplib.IMAP4_SSL) -> None:
    box.subscribed.add("gone")
    assert client.subscribe('"p"')[0] == "OK"
    assert _subscribed(client) == {"a", "a/b", "gone", "p"}
    assert "gone" not in _names(client)
    assert client.unsubscribe('"gone"')[0] == "OK"
    assert "gone" not in _subscribed(client)


def test_the_faults_and_hooks_reach_both_verbs(box: Box, client: imaplib.IMAP4_SSL) -> None:
    box.fail("RENAME", "no")
    assert _rename(client, "a", "z") == "NO"
    assert _names(client) == BEFORE
    box.fail("LSUB", "no")
    assert client.lsub('""', '"*"')[0] == "NO"
    box.before("RENAME", lambda: box.add("a/late"))
    assert _rename(client, "a", "z") == "OK"
    assert "z/late" in _names(client)
    box.fail("RENAME", "drop_during")
    with pytest.raises(imaplib.IMAP4.abort):
        _rename(client, "z", "y")
    assert "y/late" in box.folders
