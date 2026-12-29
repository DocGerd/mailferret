"""The connector of an account: the read session's server, marker check and login (T-16)."""

from __future__ import annotations

from typing import Any

import pytest

from mailferret.auth import AuthError
from mailferret.imap import ConnectHandle, ReadOnlySession, SessionError, TlsMode, connect
from tests.support.imap_fake import FakeImapServer
from tests.unit.server.conftest import HOST, Make


def test_the_connector_shares_the_server_the_marker_and_the_login(
    make: Make, fake: FakeImapServer
) -> None:
    fake.on("LOGIN", ["{tag} NO [AUTHENTICATIONFAILED] no\r\n"])
    seen: list[dict[str, Any]] = []

    def open_with(
        host: str,
        port: int,
        mode: TlsMode,
        *,
        scope: str,
        deadline: float,
        started: float,
        limits: Any,
        ca_file: Any = None,
        handle: Any = None,
    ) -> ReadOnlySession:
        seen.append({"scope": scope, "deadline": deadline, "started": started, "handle": handle})
        assert (host, port, mode) == (HOST, fake.port, TlsMode.IMPLICIT)
        return connect(host, port, mode, limits=limits, ca_file=ca_file, handle=handle)

    account = make({"one": fake}).runtime.accounts["one"]
    connector = account.connector(open_with)
    handle = ConnectHandle()
    session = connector.connect("the scope", handle, deadline=12.5, started=99.0)
    assert seen == [{"scope": "the scope", "deadline": 12.5, "started": 99.0, "handle": handle}]
    with pytest.raises((AuthError, SessionError)):
        connector.log_in(session)
    session.close()

    connections = fake.connections
    with pytest.raises(AuthError):
        connector.connect("again", ConnectHandle(), deadline=1.0, started=1.0)
    assert len(seen) == 1
    assert fake.connections == connections
