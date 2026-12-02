"""Error codes, ``not_configured`` and account selection (A§2.3, T-14, T-20)."""

from __future__ import annotations

import base64
import logging
from pathlib import Path

import pytest

from mailferret.auth import AuthFailed, LoginPaused
from mailferret.config import ConfigError
from mailferret.credentials import (
    CredentialBackendUnavailable,
    CredentialNotFound,
    CredentialTimeout,
)
from mailferret.imap import ConnectError, LimitBreach, SessionTimeout
from mailferret.logging import RedactionFilter
from mailferret.query import QueryError
from mailferret.server.app import INSTRUCTIONS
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
    assert "uvx mailferret setup" in text and "mailferret auth set" in text
    assert "restart" not in text.lower()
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


def test_every_not_configured_text_says_never_to_paste_a_password(
    make: Make, fake: FakeImapServer
) -> None:
    from mailferret.server.errors import BAD_CONFIG, NO_ACCOUNTS, broken_account, no_secret

    for text in (NO_ACCOUNTS, BAD_CONFIG, broken_account("one"), no_secret("one")):
        assert "never paste a password into the chat" in text.lower()
    assert failure_from(ConfigError("x")).text == BAD_CONFIG
    broken = make({"one": fake}, extra={"preset": "no-such-preset"})
    result = broken.text("list_folders")
    assert result.startswith("[not_configured] ")
    assert "never paste a password into the chat" in result.lower()
    assert fake.connections == 0


def test_list_accounts_shows_an_unusable_account_flagged(
    make: Make, fake: FakeImapServer, fake_other: FakeImapServer
) -> None:
    harness = make({"good": fake, "bad": fake_other})
    harness.runtime.broken = frozenset({"bad"})
    del harness.runtime.accounts["bad"]
    data = harness.call("list_accounts").structured_content
    assert data is not None
    by_id = {a["id"]: a for a in data["accounts"]}
    assert by_id["good"]["usable"] is True and by_id["bad"]["usable"] is False
    assert by_id["bad"]["host"] is None


def test_a_login_the_entry_key_refuses_marks_the_account_broken(
    make: Make, fake: FakeImapServer, tmp_path: Path
) -> None:
    from mailferret.config import Account, Config
    from mailferret.server.runtime import build_runtime

    # The schema rejects this login first; the entry key is the second line of defence.
    refused = Account.model_construct(host="h.example.com", tls="implicit", login="a\nb")
    config = Config().model_copy(update={"accounts": {"one": refused}})
    runtime = build_runtime(config, data_dir=tmp_path)
    assert runtime.broken == frozenset({"one"})


def test_an_error_names_the_account_the_server_chose(
    make: Make, fake: FakeImapServer, fake_other: FakeImapServer
) -> None:
    harness = make({"one": fake, "two": fake_other}, default="two")
    text = harness.text("search", {"folder": "Nope"})
    assert text.startswith("[not_found] ")
    assert text.endswith("(account: two)")
    named = make({"one": fake, "two": fake_other}).text(
        "search", {"account": "one", "folder": "Nope"}
    )
    assert named.endswith("(account: one)")


def test_an_error_never_echoes_the_callers_account_text(make: Make, fake: FakeImapServer) -> None:
    text = make({"one": fake}).text("list_folders", {"account": "evil<<<x"})
    assert text.startswith("[not_found] ") and "evil" not in text and "(account:" not in text


def test_an_unknown_tool_is_typed_and_neither_answer_nor_log_echoes_its_name(
    make: Make, fake: FakeImapServer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    result = make({"one": fake}).call("nope<<<canary", {})
    text = result.content[0].text  # type: ignore[union-attr]
    assert result.is_error and text.startswith("[invalid_input] ")
    assert "canary" not in text
    assert all("canary" not in r.getMessage() for r in caplog.records)


def test_a_validation_error_names_only_the_first_location_part(
    make: Make, fake: FakeImapServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from pydantic import BaseModel, ValidationError

    class Args(BaseModel):
        field: dict[str, int]

    async def reject(*args: object, **kwargs: object) -> None:
        try:
            Args.model_validate({"field": {"key<<<canary": "x"}})
        except ValidationError as exc:
            raise ToolError("bad") from exc

    monkeypatch.setattr(MCPServer, "call_tool", reject)
    text = make({"one": fake}).text("list_folders")
    assert text.startswith("[invalid_input] invalid arguments: ")
    assert text.endswith("invalid arguments: field")


def test_auth_failed_texts_say_terminal_and_never_paste() -> None:
    for reason in ("rejected", "blocked"):
        text = failure_from(AuthFailed(reason, "one"), "one").text
        assert "in a terminal" in text and "never paste a password into the chat" in text.lower()
    other = failure_from(AuthFailed("no_mechanism", "one"), "one").text
    assert "never paste a password into the chat" in other.lower()
    assert "auth_failed" in INSTRUCTIONS and "terminal" in INSTRUCTIONS


def test_the_sdk_root_log_handler_is_redacted_and_stays_quiet_below_warning(
    make: Make, fake: FakeImapServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", logging.NOTSET)
    make({"one": fake})
    assert root.handlers
    assert all(any(isinstance(f, RedactionFilter) for f in h.filters) for h in root.handlers)
    assert root.level >= logging.WARNING


def test_every_not_configured_text_names_both_launch_forms() -> None:
    from mailferret.server.errors import BAD_CONFIG, NO_ACCOUNTS, broken_account, no_secret

    texts = {"setup": NO_ACCOUNTS, "doctor": BAD_CONFIG}
    for command, text in texts.items():
        assert f"`uvx mailferret {command}`" in text
        assert f"`mailferret {command}` if installed as a tool" in text
    assert "`mailferret auth set <account>`" in NO_ACCOUNTS
    assert "uvx mailferret auth" not in NO_ACCOUNTS + no_secret("one")
    assert "`mailferret auth set one`" in no_secret("one")
    broken = broken_account("one")
    assert "`uvx mailferret doctor`" in broken and "`mailferret doctor`" in broken
    for text in (NO_ACCOUNTS, BAD_CONFIG, broken, no_secret("one")):
        assert text.endswith("Never paste a password into the chat.")


def test_a_failed_certificate_check_gets_its_own_fixed_text() -> None:
    failure = failure_from(ConnectError("tls_verify_failed"))
    assert failure.code == "server_error"
    assert failure.text.startswith("the server certificate was not accepted")
    assert "`ca_file`" in failure.text
    assert "`uvx mailferret doctor`" in failure.text
    assert "`mailferret doctor` if installed as a tool" in failure.text
    other = failure_from(ConnectError("tls_failed"))
    assert "certificate was not accepted" not in other.text
