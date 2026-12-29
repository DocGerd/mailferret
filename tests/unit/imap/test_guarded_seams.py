"""W1 seams (A§6, T-10, T-28): the command policy is the class's, and SPECIAL-USE LIST is unused."""

from __future__ import annotations

import pathlib
from typing import Any

import pytest

import mailferret
from mailferret.imap import ConnectError, GuardedSession, ReadOnlySession, TlsMode, connect
from mailferret.imap.capabilities import parse_capabilities
from mailferret.imap.grammar import READ_POLICY, Command
from mailferret.imap.guard import GuardMixin
from mailferret.imap.transport import GuardedPlain, GuardedTLS, _Client, _connect
from mailferret.limits import Limits
from tests.support.imap_fake import FakeImapServer, TlsMaterial
from tests.unit.imap.conftest import HOST, Opener
from tests.unit.imap.support import arm, line, make_sink

OK = "{tag} OK done\r\n"


class _Other:
    """A policy that is not the read-only object, however much it looks like it."""

    raw_verbs = READ_POLICY.raw_verbs
    vet_name = staticmethod(READ_POLICY.vet_name)
    parse_armed = staticmethod(READ_POLICY.parse_armed)
    is_auth_reply = staticmethod(READ_POLICY.is_auth_reply)


def _refused(server: FakeImapServer, tls: TlsMaterial) -> str:
    with pytest.raises(ConnectError) as err:
        connect(HOST, server.port, TlsMode.IMPLICIT, ca_file=tls.cert_file, limits=Limits())
    return err.value.code


def test_the_read_classes_carry_the_one_read_policy() -> None:
    assert GuardMixin.policy is READ_POLICY
    assert GuardedPlain.policy is READ_POLICY
    assert GuardedTLS.policy is READ_POLICY


@pytest.mark.parametrize("owner", [GuardMixin, GuardedPlain, GuardedTLS])
def test_a_policy_replaced_on_a_class_refuses_before_any_socket(
    owner: type, server: FakeImapServer, tls_material: TlsMaterial, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(owner, "policy", _Other())
    assert _refused(server, tls_material) == "hook_unavailable"
    assert server.connections == 0


@pytest.mark.parametrize("value", [_Other(), READ_POLICY])
def test_a_policy_set_on_the_instance_refuses_to_connect(
    value: object,
    server: FakeImapServer,
    tls_material: TlsMaterial,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = GuardMixin.__init__

    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        self.policy = value
        original(self, *args, **kwargs)

    monkeypatch.setattr(GuardMixin, "__init__", init)
    assert _refused(server, tls_material) == "hook_unavailable"


def test_the_read_session_is_a_guarded_session_and_nothing_else_is_added() -> None:
    assert issubclass(ReadOnlySession, GuardedSession)
    assert (
        not set(vars(ReadOnlySession))
        - {"__module__", "__doc__", "__firstlineno__"}
        - {"__static_attributes__"}
    )


def test_the_special_use_list_is_one_line_on_the_wire(
    server: FakeImapServer, opener: Opener
) -> None:
    server.on(
        "LIST",
        [b'* LIST (\\HasNoChildren \\Trash) "/" Trash\r\n', b'* LIST () "/" INBOX\r\n', OK],
    )
    server.on("LOGIN", [OK])
    session = opener(server)
    session.login("user@example.com", "secret")
    got = session.list_special_use()
    lines = [c.line.split(" ", 1)[1] for c in server.commands if c.verb == "LIST"]
    assert lines == ['LIST "" "*" RETURN (SPECIAL-USE)']
    assert [(sorted(f), d, n) for f, d, n in got] == [
        ([b"\\HasNoChildren", b"\\Trash"], b"/", "Trash"),
        ([], b"/", "INBOX"),
    ]


def test_a_rejected_special_use_list_is_a_command_rejection(
    server: FakeImapServer, opener: Opener
) -> None:
    server.on("LIST", ["{tag} NO unsupported\r\n"])
    server.on("LOGIN", [OK])
    session = opener(server)
    session.login("user@example.com", "secret")
    with pytest.raises(mailferret.imap.CommandRejected):
        session.list_special_use()
    assert session.usable


def test_move_and_namespace_are_parsed_as_flags() -> None:
    caps = parse_capabilities(["IMAP4rev1", "move", "NAMESPACE"])
    assert caps.move and caps.namespace
    caps = parse_capabilities(["IMAP4rev1"])
    assert not caps.move and not caps.namespace


def test_no_read_path_reaches_the_special_use_list() -> None:
    root = pathlib.Path(mailferret.__file__).parent
    users = {
        p.relative_to(root).as_posix()
        for p in root.rglob("*.py")
        if "list_special_use" in p.read_text(encoding="utf-8")
    }
    assert users == {"imap/session.py", "query/folders.py"}
    folders = (root / "query" / "folders.py").read_text(encoding="utf-8")
    assert folders.count("list_special_use") == 1


def test_the_read_tools_never_send_it(
    server: FakeImapServer, opener: Opener, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mailferret.query import list_folders, resolve_folder
    from tests.unit.query.mailbox import FakeMailbox, Msg

    FakeMailbox({1: Msg(1)}, folders=("INBOX", "Sent")).install(server)

    def boom(self: Any) -> None:
        raise AssertionError("list_special_use reached")

    monkeypatch.setattr(GuardedSession, "list_special_use", boom)
    server.on("LOGIN", [OK])
    session = opener(server)
    session.login("user@example.com", "secret")
    list_folders(session)
    resolve_folder(session, "Sent")
    assert not any("RETURN" in c.line for c in server.commands)


def _other_client(tls_cls: type = GuardedTLS) -> type[_Client]:
    other = _Other()
    plain = type("OtherPlain", (GuardedPlain,), {"policy": other})
    tls = type("OtherTLS", (GuardedTLS,), {"policy": other})

    class Client(_Client):
        _plain_cls = plain
        _tls_cls = tls

    Client.other = other  # type: ignore[attr-defined]
    return Client


def test_a_read_session_is_never_built_with_another_policy(
    server: FakeImapServer, tls_material: TlsMaterial
) -> None:
    client = _other_client()
    with pytest.raises(ConnectError) as err:
        _connect(
            HOST,
            server.port,
            TlsMode.IMPLICIT,
            limits=Limits(),
            ca_file=tls_material.cert_file,
            handle=None,
            client_cls=client,
            session_cls=ReadOnlySession,
            policy=client.other,  # type: ignore[attr-defined]
        )
    assert err.value.code == "hook_unavailable"
    assert server.connections == 0


def test_a_client_that_builds_a_guarded_class_of_another_policy_refuses(
    server: FakeImapServer, tls_material: TlsMaterial
) -> None:
    class Client(_Client):
        def _create_IMAP4(self) -> Any:
            return type("Rogue", (GuardedTLS,), {"policy": _Other()})(
                self.host,
                self.port,
                self.ssl_context,
                self._timeout.connect,
                limits=self._mf_limits,
                handle=self._mf_handle,
            )

    with pytest.raises(ConnectError) as err:
        _connect(
            HOST,
            server.port,
            TlsMode.IMPLICIT,
            limits=Limits(),
            ca_file=tls_material.cert_file,
            handle=None,
            client_cls=Client,
            session_cls=ReadOnlySession,
            policy=READ_POLICY,
        )
    assert err.value.code == "hook_unavailable"


def test_a_class_policy_replaced_after_the_class_check_refuses(
    server: FakeImapServer, tls_material: TlsMaterial, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = GuardMixin.__init__

    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        monkeypatch.setattr(GuardedTLS, "policy", _Other())
        original(self, *args, **kwargs)

    monkeypatch.setattr(GuardMixin, "__init__", init)
    assert _refused(server, tls_material) == "hook_unavailable"


def test_a_policy_set_on_the_instance_after_connect_is_not_used(
    server: FakeImapServer, opener: Opener
) -> None:
    server.on("LOGIN", [OK])
    session = opener(server)
    session._imap.policy = _Other()
    session._imap.policy.vet_name = lambda *a: None  # type: ignore[method-assign]
    with pytest.raises(mailferret.imap.ReadOnlyViolation):
        session._imap._command("STORE", "1", "+FLAGS", "(\\Seen)")


def test_folder_entries_is_reached_only_by_query_and_the_write_folders() -> None:
    root = pathlib.Path(mailferret.__file__).parent
    users = {
        p.relative_to(root).as_posix()
        for p in root.rglob("*.py")
        if "folder_entries" in p.read_text(encoding="utf-8")
    }
    # `special_use=True` leads to the special-use LIST; only the write tools ask for it.
    assert users == {"query/folders.py", "query/__init__.py", "write/folders.py"}


def _loose() -> Any:
    class Loose(_Other):
        raw_verbs: frozenset[str] = frozenset()

        @staticmethod
        def parse_armed(data: bytes, tag: bytes) -> Command:
            return Command("STORE", False, None, True)

        @staticmethod
        def is_auth_reply(data: bytes) -> bool:
            return False

    return Loose()


def test_an_instance_policy_does_not_admit_a_tagged_line() -> None:
    imap = make_sink()
    imap.policy = _loose()  # type: ignore[misc]
    tag = arm(imap)
    with pytest.raises(mailferret.imap.ReadOnlyViolation):
        imap.send(line(tag, b"STORE 1 +FLAGS (\\Seen)\r\n"))
    assert imap.sent == []


def test_an_instance_policy_does_not_change_the_raw_verbs() -> None:
    imap = make_sink()
    imap.policy = _loose()  # type: ignore[misc]
    tag = arm(imap)
    imap.send(line(tag, b"UID SEARCH TEXT"))
    imap.send(b" ALL")
    assert len(imap.sent) == 2


def test_an_instance_policy_does_not_change_the_authenticate_replies() -> None:
    imap = make_sink()
    imap.policy = _loose()  # type: ignore[misc]
    tag = arm(imap)
    imap.send(line(tag, b"AUTHENTICATE PLAIN\r\n"))
    imap.send(b"AAAA")
    assert len(imap.sent) == 2
