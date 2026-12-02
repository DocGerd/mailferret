"""T-03: a secret holding `"` and `\\` stays out of stderr, log records and tool results, on the
LOGIN leg and the AUTHENTICATE PLAIN leg, accepted and rejected."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator

import pytest

from mailferret import logging as mflog
from mailferret.credentials import Secret
from tests.support.imap_fake import FakeImapServer, ReadLine
from tests.unit.auth.conftest import sasl
from tests.unit.server.conftest import LOGIN, Make
from tests.unit.server.test_wire import _captured

SECRET = 'pw"q\\z-CANARY-3d9e'  # noqa: S105  # pii-check: ignore
QUOTED = 'pw\\"q\\\\z-CANARY-3d9e'
REJECTED = "{tag} NO [AUTHENTICATIONFAILED] server-detail\r\n"


@pytest.fixture(autouse=True)
def _reset_logging() -> Iterator[None]:
    mflog._clear_secrets()
    yield
    mflog._clear_secrets()
    logging.getLogger("mailferret").handlers.clear()
    mflog._handler = None


@pytest.mark.parametrize("leg", ["login", "plain"])
@pytest.mark.parametrize("outcome", ["accepted", "rejected"])
def test_login_redaction(
    make: Make,
    fake: FakeImapServer,
    capfd: pytest.CaptureFixture[str],
    leg: str,
    outcome: str,
) -> None:
    if leg == "plain":
        fake.capabilities = [*fake.capabilities, "LOGINDISABLED"]
    if outcome == "rejected":
        fake.on("LOGIN", [REJECTED])
        fake.on("AUTHENTICATE", [b"+ \r\n", ReadLine(), REJECTED])
    harness = make({"one": fake})
    harness.backend.set(harness.keys["one"], Secret(SECRET))
    mflog.configure_logging(logging.DEBUG)
    with _captured() as seen:
        result = harness.call("list_folders")
        harness.call("list_folders")
    assert result.is_error == (outcome == "rejected")

    blob = sasl(LOGIN, SECRET)
    if leg == "login":
        assert any(line.endswith(f'LOGIN {LOGIN} "{QUOTED}"') for line in fake.wire)
        assert not any(line == blob for line in fake.wire)
    else:
        assert any(line == blob for line in fake.wire)
        assert not any(" LOGIN " in line for line in fake.wire)

    if outcome == "rejected":
        assert any(m.startswith("tool_auth_failed") for m in seen.messages)
    stderr = capfd.readouterr()
    shown = " ".join(
        [
            *(str(getattr(block, "text", "")) for block in result.content),
            json.dumps(result.structured_content),
        ]
    )
    for text in (shown, stderr.out, stderr.err, " ".join(seen.messages)):
        for form in (SECRET, QUOTED, blob):
            assert form not in text


@pytest.mark.parametrize(
    "form", [SECRET, QUOTED, sasl(LOGIN, SECRET)], ids=["raw", "quoted", "blob"]
)
def test_a_registered_form_is_replaced_in_a_record_that_is_not_a_login_line(
    capfd: pytest.CaptureFixture[str], form: str
) -> None:
    mflog.register_secret(SECRET, LOGIN)
    mflog.configure_logging(logging.DEBUG)
    logger = mflog.get_logger("imap")
    logger.debug("echoed value %s end", form)
    logger.debug(f"echoed value {form} end")
    stderr = capfd.readouterr().err
    assert form not in stderr
    assert stderr.count("echoed value *** end") == 2
