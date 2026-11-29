"""Error codes, ``not_configured`` and account selection (A§2.3, T-14, T-20)."""

from __future__ import annotations

import base64

import pytest

from mailferret.auth import AuthFailed, LoginPaused
from mailferret.credentials import (
    CredentialBackendUnavailable,
    CredentialNotFound,
    CredentialTimeout,
)
from mailferret.imap import ConnectError, LimitBreach, SessionTimeout
from mailferret.query import QueryError
from mailferret.server.errors import ToolFailure, failure_from
from mailferret.server.refs import MessageRef, encode_ref
from mailferret.server.result import ResponseTooLargeError
from tests.support.imap_fake import FakeImapServer
from tests.unit.server.conftest import Make
from tests.unit.server.test_tools import READ_TOOLS

CALLS: dict[str, dict[str, object]] = {
    "list_accounts": {},
    "list_folders": {},
    "search": {"subject": "x"},
    "get_message": {"message_ref": "abc"},
    "get_thread": {"message_ref": "abc"},
    "list_attachments": {"message_ref": "abc"},
    "get_attachment_text": {"message_ref": "abc", "section": "2"},
    "list_aliases": {},
}


def test_the_call_table_covers_every_tool() -> None:
    assert set(CALLS) == READ_TOOLS


@pytest.mark.parametrize("tool", sorted(CALLS))
def test_every_tool_answers_not_configured_without_an_account(make: Make, tool: str) -> None:
    result = make({}).call(tool, CALLS[tool])
    assert result.is_error is True
    assert result.structured_content is None
    text = result.content[0].text  # type: ignore[union-attr]
    assert text.startswith("[not_configured] ")
    assert "mailferret setup" in text and "mailferret auth set" in text
    assert "never paste a password into the chat" in text.lower()


def test_an_account_without_a_stored_secret_is_not_configured_and_sends_no_login(
    make: Make, fake: FakeImapServer
) -> None:
    harness = make({"one": fake}, stored=())
    text = harness.text("list_folders")
    assert text.startswith("[not_configured] ")
    assert "mailferret auth set one" in text
    assert "never paste a password" in text.lower()
    assert all(c.verb != "LOGIN" for c in fake.commands)


def test_an_account_is_required_with_two_accounts_and_no_default(
    make: Make, fake: FakeImapServer, fake_other: FakeImapServer
) -> None:
    harness = make({"one": fake, "two": fake_other})
    text = harness.text("list_folders")
    assert text.startswith("[invalid_input] ")
    assert "one" in text and "two" in text
    assert fake.connections == 0 and fake_other.connections == 0


def test_a_default_account_is_used_when_none_is_named(
    make: Make, fake: FakeImapServer, fake_other: FakeImapServer
) -> None:
    harness = make({"one": fake, "two": fake_other}, default="two")
    assert not harness.call("list_folders").is_error
    assert fake.connections == 0 and fake_other.connections == 1


def test_an_unknown_account_is_not_found(make: Make, fake: FakeImapServer) -> None:
    text = make({"one": fake}).text("list_folders", {"account": "nope"})
    assert text.startswith("[not_found] ")
    assert fake.connections == 0


def test_a_ref_for_another_account_is_refused_before_any_connection(
    make: Make, fake: FakeImapServer, fake_other: FakeImapServer
) -> None:
    harness = make({"one": fake, "two": fake_other})
    ref = encode_ref(MessageRef("one", "INBOX", 7, 1))
    for tool in ("get_message", "get_thread", "list_attachments"):
        text = harness.text(tool, {"account": "two", "message_ref": ref})
        assert text.startswith("[invalid_input] "), tool
    text = harness.text(
        "get_attachment_text", {"account": "two", "message_ref": ref, "section": "2"}
    )
    assert text.startswith("[invalid_input] ")
    assert fake.connections == 0 and fake_other.connections == 0


def test_a_malformed_ref_is_invalid_input_without_a_connection(
    make: Make, fake: FakeImapServer
) -> None:
    junk = base64.urlsafe_b64encode(b"one:INBOX:x:y").decode().rstrip("=")
    text = make({"one": fake}).text("get_message", {"message_ref": junk})
    assert text.startswith("[invalid_input] ")
    assert junk not in text
    assert fake.connections == 0


def test_a_broken_account_names_the_fix_and_leaves_the_others_working(
    make: Make, fake: FakeImapServer, fake_other: FakeImapServer
) -> None:
    harness = make({"good": fake, "bad": fake_other}, stored=("good",))
    assert not harness.call("list_folders", {"account": "good"}).is_error
    text = harness.text("list_folders", {"account": "bad"})
    assert text.startswith("[not_configured] ") and "auth set bad" in text
    assert not harness.call("list_folders", {"account": "good"}).is_error


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (QueryError("not_found"), "not_found"),
        (QueryError("invalid_input", detail="max_chars"), "invalid_input"),
        (QueryError("limit_exceeded", "L-15"), "limit_exceeded"),
        (QueryError("server_error"), "server_error"),
        (AuthFailed("rejected", "one"), "auth_failed"),
        (LoginPaused(), "server_error"),
        (CredentialNotFound(), "not_configured"),
        (CredentialBackendUnavailable(), "backend_unavailable"),
        (CredentialTimeout(), "timeout"),
        (ConnectError("timeout"), "timeout"),
        (ConnectError("tls_verify_failed"), "server_error"),
        (SessionTimeout(), "timeout"),
        (LimitBreach("line_over_limit", "L-20"), "limit_exceeded"),
        (ResponseTooLargeError(), "limit_exceeded"),
        (RuntimeError("secret detail"), "server_error"),
    ],
)
def test_failures_map_to_codes_with_fixed_texts(exc: Exception, code: str) -> None:
    failure = failure_from(exc, "one")
    assert failure.code == code
    assert "secret detail" not in failure.text
    assert isinstance(failure, ToolFailure)
