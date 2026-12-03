from __future__ import annotations

import importlib

import pytest

from mailferret.credentials.dbus import check_bus_address
from mailferret.credentials.detect import ALLOWED_BACKENDS, classify
from mailferret.credentials.wsl import is_wsl


@pytest.mark.parametrize("value", [None, ""])
def test_unset_is_unavailable(value: str | None) -> None:
    check = check_bus_address(value)
    assert check.status == "unset"
    assert not check.usable


@pytest.mark.parametrize(
    "entry",
    [
        "unixexec:path=/bin/sh,argv1=-c",
        "autolaunch:",
        "autolaunch:scope=*user",
        "tcp:host=localhost,port=1234",
        "nonce-tcp:host=localhost,port=1,noncefile=/x",
        "launchd:env=DBUS_LAUNCHD_SESSION_BUS_SOCKET",
        "systemd:",
        "unix:",
        "unix:guid=abcd",
        "unix:path=/run/bus,abstract=/tmp/x",
        "unix:tmpdir=/tmp",
        "unix:dir=/tmp",
        "unix:runtime=yes",
        "unix:path=/run/bus,extra=1",
        "unix:path=/run/bus,path=/run/bus",
        "unix:path",
        "unix:path=",
        "unix:path=,guid=ab",
        "UNIX:path=/run/bus",
    ],
)
def test_refused_transports(entry: str) -> None:
    check = check_bus_address(entry, exists=lambda _p: True)
    assert not check.usable
    assert check.accepted == ()
    assert check.status == "refused"


@pytest.mark.parametrize(
    "entry",
    [
        "tcp:path=/run/bus",
        "tcp:abstract=/tmp/x,guid=ab",
        "nonce-tcp:path=/run/bus",
        "nonce-tcp:abstract=/tmp/x",
        "unixexec:path=/run/bus",
        "x:path=/run/bus",
    ],
)
def test_a_non_unix_transport_is_refused_by_the_transport_check_alone(entry: str) -> None:
    """Every key here is on the key allowlist, so only the transport name can refuse it."""
    check = check_bus_address(entry, exists=lambda _p: True)
    assert (check.status, check.accepted) == ("refused", ())


@pytest.mark.parametrize(
    "entry",
    ["unix:abstract=", "unix:abstract=%00", "unix:abstract=a%00b,guid=ab"],
)
def test_an_empty_or_nul_abstract_name_is_refused(entry: str) -> None:
    check = check_bus_address(entry, exists=lambda _p: True)
    assert (check.status, check.accepted) == ("refused", ())


@pytest.mark.parametrize(
    "entry",
    ["unix:path=run/bus", "unix:path=bus,guid=ab", "unix:path=./bus", "unix:path=%72un/bus"],
)
def test_a_relative_path_is_refused_without_an_existence_check(entry: str) -> None:
    seen: list[str] = []

    def exists(path: str) -> bool:
        seen.append(path)
        return True

    check = check_bus_address(entry, exists=exists)
    assert (check.status, check.accepted) == ("refused", ())
    assert seen == []


def test_a_path_made_absolute_only_by_a_percent_escape_is_accepted_as_decoded() -> None:
    check = check_bus_address("unix:path=%2Frun%2Fbus", exists=lambda p: p == "/run/bus")
    assert check.usable


def test_missing_path_is_unavailable() -> None:
    check = check_bus_address("unix:path=/nonexistent/bus", exists=lambda _p: False)
    assert not check.usable
    assert check.status == "missing_path"


def test_accepts_unix_path_and_abstract() -> None:
    check = check_bus_address("unix:path=/run/bus,guid=ab", exists=lambda p: p == "/run/bus")
    assert check.accepted == ("unix:path=/run/bus,guid=ab",)
    check = check_bus_address("unix:abstract=/tmp/dbus-x", exists=lambda _p: False)
    assert check.accepted == ("unix:abstract=/tmp/dbus-x",)


def test_percent_escapes_are_decoded_for_the_existence_check() -> None:
    seen: list[str] = []

    def exists(path: str) -> bool:
        seen.append(path)
        return True

    assert check_bus_address("unix:path=/run/a%20b/bus", exists=exists).usable
    assert seen == ["/run/a b/bus"]


def test_list_mixing_entries_hands_only_accepted_ones_on() -> None:
    value = (
        "unixexec:path=/bin/sh;autolaunch:;unix:path=/missing;"
        "unix:path=/run/bus;tcp:host=x,port=1;unix:abstract=/a;"
    )
    check = check_bus_address(value, exists=lambda p: p == "/run/bus")
    assert check.accepted == ("unix:path=/run/bus", "unix:abstract=/a")
    assert check.address == "unix:path=/run/bus;unix:abstract=/a"


class _Fail:
    pass


_Fail.__module__ = "keyring.backends.fail"
_Fail.__name__ = _Fail.__qualname__ = "Keyring"


class _Null:
    pass


_Null.__module__ = "keyring.backends.null"
_Null.__name__ = _Null.__qualname__ = "Keyring"


class _Alt:
    pass


_Alt.__module__ = "keyrings.alt.file"
_Alt.__name__ = _Alt.__qualname__ = "PlaintextKeyring"


class ChainerBackend:
    def __init__(self, *backends: object) -> None:
        self.backends = list(backends)


ChainerBackend.__module__ = "keyring.backends.chainer"


def _real() -> object:
    return _named("keyring.backends.SecretService", "Keyring")


def _named(module: str, name: str, *bases: type) -> object:
    cls = type(name, bases, {})
    cls.__module__ = module
    return cls()


@pytest.mark.parametrize(
    "backend",
    [
        _named("vendor.stores", "PlaintextKeyring"),
        _named("vendor.stores", "UnencryptedPLAINTEXTFile"),
        _named("vendor.stores", "Wrapper", type("PlaintextBase", (), {})),
    ],
)
def test_the_plaintext_name_rule_refuses_outside_keyrings_modules(backend: object) -> None:
    verdict = classify(backend)
    assert (verdict.usable, verdict.reason) == (False, "plaintext")


def test_the_keyrings_module_rule_refuses_a_name_without_plaintext_in_it() -> None:
    verdict = classify(_named("keyrings.alt.file", "EncryptedKeyring"))
    assert (verdict.usable, verdict.reason) == (False, "plaintext")


@pytest.mark.parametrize(
    ("backend", "reason"),
    [
        (_Fail(), "fail"),
        (_Null(), "null"),
        (_Alt(), "plaintext"),
        (ChainerBackend(), "chainer_empty"),
        (ChainerBackend(_real(), _Alt()), "plaintext"),
        (ChainerBackend(_Null()), "null"),
    ],
)
def test_detect_refuses(backend: object, reason: str) -> None:
    verdict = classify(backend)
    assert not verdict.usable
    assert verdict.reason == reason


ALLOWED = [
    ("keyring.backends.macOS", "Keyring"),
    ("keyring.backends.Windows", "WinVaultKeyring"),
    ("keyring.backends.SecretService", "Keyring"),
    ("keyring.backends.libsecret", "Keyring"),
    ("keyring.backends.kwallet", "DBusKeyring"),
]


def test_the_allowlist_is_exactly_the_five_known_backends() -> None:
    assert {f"{m}.{n}" for m, n in ALLOWED} == ALLOWED_BACKENDS


@pytest.mark.parametrize(("module", "name"), ALLOWED)
def test_each_allowlisted_backend_is_accepted(module: str, name: str) -> None:
    assert classify(_named(module, name)).usable


@pytest.mark.parametrize(("module", "name"), ALLOWED)
def test_the_allowlisted_classes_exist_in_the_installed_keyring(module: str, name: str) -> None:
    try:
        mod = importlib.import_module(module)
    except Exception:
        pytest.skip("backend not importable on this platform")
    cls = getattr(mod, name)
    assert isinstance(cls, type)
    assert f"{cls.__module__}.{cls.__qualname__}" == f"{module}.{name}"


def test_an_installed_real_backend_is_accepted() -> None:
    pytest.importorskip("keyring")
    ss = pytest.importorskip("keyring.backends.SecretService")
    assert classify(ss.Keyring()).usable


def test_a_subclass_of_an_allowed_class_in_another_module_is_refused() -> None:
    base = type("Keyring", (), {"__module__": "keyring.backends.SecretService"})
    verdict = classify(_named("vendor.stores", "Keyring", base))
    assert (verdict.usable, verdict.reason) == (False, "unlisted")


def test_a_subclass_in_the_same_module_under_another_name_is_refused() -> None:
    base = type("Keyring", (), {"__module__": "keyring.backends.SecretService"})
    verdict = classify(_named("keyring.backends.SecretService", "Sub", base))
    assert (verdict.usable, verdict.reason) == (False, "unlisted")


@pytest.mark.parametrize(
    "backend",
    [
        _named("vendor.stores", "Keyring"),
        _named("vendor.stores", "WinVaultKeyring"),
        _named("keyring.backends.kwallet", "DBusKeyringKWallet4"),
        _named("keyring.backends.fake", "Keyring"),
    ],
)
def test_an_unknown_backend_is_refused_as_unlisted(backend: object) -> None:
    verdict = classify(backend)
    assert (verdict.usable, verdict.reason) == (False, "unlisted")


def test_a_chainer_of_allowed_members_is_accepted() -> None:
    other = _named("keyring.backends.kwallet", "DBusKeyring")
    assert classify(ChainerBackend(_real(), other)).usable


def test_a_chainer_with_one_unlisted_member_is_refused() -> None:
    verdict = classify(ChainerBackend(_real(), _named("vendor.stores", "Keyring")))
    assert (verdict.usable, verdict.reason) == (False, "unlisted")


def test_a_look_alike_chainer_in_another_module_is_refused() -> None:
    look_alike = type("ChainerBackend", (), {"backends": [_real()]})
    look_alike.__module__ = "vendor.stores"
    assert classify(look_alike()).reason == "unlisted"


def test_detect_with_real_keyring_fail_backend() -> None:
    fail = pytest.importorskip("keyring.backends.fail")
    assert not classify(fail.Keyring()).usable


def test_wsl_detection() -> None:
    assert is_wsl({"WSL_DISTRO_NAME": "x"}, platform="linux", read_osrelease=lambda: "")
    assert is_wsl({"WSL_INTEROP": "/run/x"}, platform="linux", read_osrelease=lambda: "")
    assert is_wsl({}, platform="linux", read_osrelease=lambda: "5.15.1-microsoft-standard-WSL2")
    assert not is_wsl({}, platform="linux", read_osrelease=lambda: "6.1.0-generic")
    assert not is_wsl({"WSL_DISTRO_NAME": "x"}, platform="win32")
    assert not is_wsl({"WSL_DISTRO_NAME": "x"}, platform="darwin")
