from __future__ import annotations

import io
import json
import types
from collections.abc import Callable
from typing import Any

import pytest

from mailferret.credentials import probe_protocol as proto
from mailferret.credentials.keyring_probe import run


class _Errors(types.ModuleType):
    pass


def _errors() -> types.ModuleType:
    mod = types.ModuleType("keyring.errors")
    mod.KeyringError = type("KeyringError", (Exception,), {})  # type: ignore[attr-defined]
    for name in ("NoKeyringError", "KeyringLocked", "PasswordDeleteError", "InitError"):
        setattr(mod, name, type(name, (mod.KeyringError,), {}))  # type: ignore[attr-defined]
    return mod


def _listed(name: str = "Keyring", **attrs: Any) -> type:
    return type(name, (), {"priority": 1, "__module__": "keyring.backends.SecretService", **attrs})


_Backend = _listed()


def _fake(**overrides: Any) -> tuple[Callable[[str], types.ModuleType], types.ModuleType]:
    errors = _errors()
    kr = types.ModuleType("keyring")
    core = types.ModuleType("keyring.core")
    bk = types.ModuleType("keyring.backend")
    fail = types.ModuleType("keyring.backends.fail")
    store: dict[tuple[str, str], str] = {}
    calls: list[str] = []
    core.load_env = lambda: None  # type: ignore[attr-defined]
    bk.get_all_keyring = lambda: [_Backend()]  # type: ignore[attr-defined]
    bk.by_priority = lambda b: b.priority  # type: ignore[attr-defined]
    fail.Keyring = type(  # type: ignore[attr-defined]
        "Keyring", (), {"priority": 0, "__module__": "keyring.backends.fail"}
    )
    kr.set_keyring = lambda b: calls.append("set_keyring")  # type: ignore[attr-defined]
    for name in ("get_keyring", "init_backend", "load_config"):
        setattr(kr, name, lambda name=name: calls.append(name))
        setattr(core, name, lambda name=name: calls.append(name))
    kr.calls = calls  # type: ignore[attr-defined]
    kr.core, kr.bk, kr.fail = core, bk, fail  # type: ignore[attr-defined]
    kr.get_password = lambda s, u: store.get((s, u))  # type: ignore[attr-defined]
    kr.set_password = lambda s, u, p: store.__setitem__((s, u), p)  # type: ignore[attr-defined]
    kr.delete_password = lambda s, u: store.pop((s, u))  # type: ignore[attr-defined]
    kr.store = store  # type: ignore[attr-defined]
    for name, value in overrides.items():
        setattr(kr, name, value)
    mods = {
        "keyring": kr,
        "keyring.errors": errors,
        "keyring.core": core,
        "keyring.backend": bk,
        "keyring.backends.fail": fail,
    }

    def load(name: str) -> types.ModuleType:
        if name not in mods:
            raise ImportError(name)
        return mods[name]

    return load, kr


def call(
    argv: list[str], load: Callable[[str], types.ModuleType], stdin: bytes = b""
) -> tuple[int, bytes]:
    out = io.BytesIO()
    code = run(argv, io.BytesIO(stdin), out, load)
    return code, out.getvalue()


def test_get_set_delete_round_trip() -> None:
    load, kr = _fake()
    assert call(["set", "svc", "u@h"], load, b"pw")[0] == proto.OK
    assert kr.store == {("svc", "u@h"): "pw"}  # type: ignore[attr-defined]
    assert call(["get", "svc", "u@h"], load) == (proto.OK, b"pw\n")
    assert call(["get", "svc", "other@h"], load)[0] == proto.NOT_FOUND
    assert call(["delete", "svc", "u@h"], load)[0] == proto.OK


@pytest.mark.parametrize("data", [b"", b"a\nb", b"a\r", b"a\0", b"x" * 5000, b"\xff"])
def test_set_refuses_bad_secret(data: bytes) -> None:
    load, kr = _fake()
    assert call(["set", "s", "u"], load, data)[0] == proto.ERROR
    assert kr.store == {}  # type: ignore[attr-defined]


def test_get_refuses_stored_value_with_forbidden_characters() -> None:
    load, kr = _fake()
    kr.store[("s", "u")] = "line1\nlogin: x"  # type: ignore[attr-defined]
    code, out = call(["get", "s", "u"], load)
    assert code == proto.ERROR
    assert out == b""


@pytest.mark.parametrize("exc", [FileNotFoundError, ConnectionRefusedError, TimeoutError])
def test_raw_dbus_errors_are_unavailable(exc: type[Exception]) -> None:
    def boom(*_a: object) -> None:
        raise exc("detail with secret")

    load, _ = _fake(get_password=boom)
    assert call(["get", "s", "u"], load)[0] == proto.UNAVAILABLE
    load, kr = _fake()
    kr.bk.get_all_keyring = boom  # type: ignore[attr-defined]
    assert call(["describe"], load)[0] == proto.UNAVAILABLE


def test_keyring_errors_map_to_exit_codes() -> None:
    load, kr = _fake()
    errors = load("keyring.errors")

    def raising(name: str) -> Callable[..., None]:
        def boom(*_a: object) -> None:
            raise getattr(errors, name)()

        return boom

    kr.get_password = raising("KeyringLocked")  # type: ignore[attr-defined]
    assert call(["get", "s", "u"], load)[0] == proto.LOCKED
    kr.get_password = raising("NoKeyringError")  # type: ignore[attr-defined]
    assert call(["get", "s", "u"], load)[0] == proto.UNAVAILABLE
    kr.delete_password = raising("PasswordDeleteError")  # type: ignore[attr-defined]
    assert call(["delete", "s", "u"], load)[0] == proto.NOT_FOUND
    kr.get_password = lambda *_a: (_ for _ in ()).throw(RuntimeError("x"))  # type: ignore[attr-defined]
    assert call(["get", "s", "u"], load)[0] == proto.ERROR


def test_missing_keyring_is_unavailable() -> None:
    def load(name: str) -> types.ModuleType:
        raise ImportError(name)

    assert call(["describe"], load)[0] == proto.UNAVAILABLE


@pytest.mark.parametrize(
    "module", ["keyring.backends.fail", "keyring.backends.null", "keyrings.alt.file"]
)
def test_unusable_backends_report_unavailable_and_are_never_used(module: str) -> None:
    name = "Keyring" if module != "keyrings.alt.file" else "PlaintextKeyring"
    backend = type(name, (), {"priority": 1})
    backend.__module__ = module
    used: list[str] = []
    load, kr = _fake(
        get_password=lambda *_a: used.append("get"),
        set_password=lambda *_a: used.append("set"),
    )
    kr.bk.get_all_keyring = lambda: [backend()]  # type: ignore[attr-defined]
    assert call(["get", "s", "u"], load)[0] == proto.UNAVAILABLE
    assert call(["set", "s", "u"], load, b"pw")[0] == proto.UNAVAILABLE
    code, out = call(["describe"], load)
    assert code == proto.UNAVAILABLE
    assert json.loads(out)["secure"] is False
    assert used == []


def test_describe_names_the_chosen_backend() -> None:
    load, _ = _fake()
    code, out = call(["describe"], load)
    assert code == proto.OK
    body = json.loads(out)
    assert body["secure"] is True
    assert body["backend"] == "keyring.backends.SecretService.Keyring"


@pytest.mark.parametrize("argv", [[], ["nope"], ["get"], ["describe", "x"], ["get", "a"]])
def test_bad_usage_is_an_error(argv: list[str]) -> None:
    load, _ = _fake()
    assert call(argv, load)[0] == proto.ERROR


@pytest.mark.parametrize("op", [["describe"], ["get", "s", "u"], ["set", "s", "u"]])
def test_the_worker_never_runs_keyrings_own_detection(op: list[str]) -> None:
    load, kr = _fake()
    call(op, load, b"pw")
    assert kr.calls == ["set_keyring"]  # type: ignore[attr-defined]


def test_the_environment_selector_wins_over_the_installed_backends() -> None:
    chosen = _listed(priority=0)()
    load, kr = _fake()
    kr.core.load_env = lambda: chosen  # type: ignore[attr-defined]
    installed: list[object] = []
    kr.set_keyring = installed.append  # type: ignore[attr-defined]
    code, out = call(["describe"], load)
    assert installed == [chosen]
    assert json.loads(out)["backend"] == "keyring.backends.SecretService.Keyring"
    assert code == proto.OK


def test_the_highest_priority_installed_backend_is_chosen() -> None:
    low, high = _Backend(), _listed(priority=9)()
    load, kr = _fake()
    kr.bk.get_all_keyring = lambda: [low, high]  # type: ignore[attr-defined]
    installed: list[object] = []
    kr.set_keyring = installed.append  # type: ignore[attr-defined]
    call(["describe"], load)
    assert installed == [high]


def test_no_installed_backend_selects_the_fail_backend() -> None:
    load, kr = _fake()
    kr.bk.get_all_keyring = lambda: []  # type: ignore[attr-defined]
    installed: list[object] = []
    kr.set_keyring = installed.append  # type: ignore[attr-defined]
    code, _ = call(["get", "s", "u"], load)
    assert code == proto.UNAVAILABLE
    assert installed == []


@pytest.mark.parametrize(
    ("module", "name"),
    [
        ("core", "load_env"),
        ("bk", "get_all_keyring"),
        ("bk", "by_priority"),
        ("fail", "Keyring"),
        (None, "set_keyring"),
    ],
)
def test_a_keyring_without_the_needed_names_fails_closed(module: str | None, name: str) -> None:
    load, kr = _fake()
    if module:
        kr.bk.get_all_keyring = lambda: []  # type: ignore[attr-defined]
    delattr(getattr(kr, module) if module else kr, name)
    for op in (["describe"], ["get", "s", "u"], ["set", "s", "u"]):
        code, out = call(op, load, b"pw")
        assert code != proto.OK
        assert out == b""
    assert kr.store == {}  # type: ignore[attr-defined]
    assert kr.calls == []  # type: ignore[attr-defined]


def test_an_unloadable_selector_module_is_unavailable() -> None:
    load, _ = _fake()

    def missing(name: str) -> types.ModuleType:
        if name == "keyring.core":
            raise ImportError(name)
        return load(name)

    assert call(["describe"], missing)[0] == proto.UNAVAILABLE


class _Bus:
    def __init__(self, log: list[str]) -> None:
        self._log = log

    def close(self) -> None:
        self._log.append("close")


class _Collection:
    def __init__(self, locked: bool | Exception) -> None:
        self._locked = locked

    def is_locked(self) -> bool:
        if isinstance(self._locked, Exception):
            raise self._locked
        return self._locked


def _secret_service(
    locked: bool | Exception = False,
    *,
    module: str = "keyring.backends.SecretService",
    preferred: str | None = None,
    missing: bool = False,
    no_module: bool = False,
) -> tuple[Callable[[str], types.ModuleType], list[str]]:
    log: list[str] = []
    backend = type("Keyring", (), {"priority": 1, "__module__": module})
    if preferred is not None:
        backend.preferred_collection = preferred  # type: ignore[attr-defined]
    load, kr = _fake()
    kr.bk.get_all_keyring = lambda: [backend()]  # type: ignore[attr-defined]
    ss = types.ModuleType("secretstorage")

    def dbus_init() -> _Bus:
        log.append("dbus_init")
        return _Bus(log)

    def by_alias(bus: _Bus, alias: str) -> _Collection:
        log.append(f"alias:{alias}")
        if missing:
            raise LookupError
        return _Collection(locked)

    def collection(bus: _Bus, path: str) -> _Collection:
        log.append(f"collection:{path}")
        return _Collection(locked)

    def forbidden(*args: Any) -> None:
        raise AssertionError("creates a collection")

    ss.dbus_init = dbus_init  # type: ignore[attr-defined]
    ss.get_collection_by_alias = by_alias  # type: ignore[attr-defined]
    ss.Collection = collection  # type: ignore[attr-defined]
    ss.get_default_collection = forbidden  # type: ignore[attr-defined]
    ss.create_collection = forbidden  # type: ignore[attr-defined]

    def with_secretstorage(name: str) -> types.ModuleType:
        if name == "secretstorage":
            if no_module:
                raise ImportError(name)
            return ss
        return load(name)

    return with_secretstorage, log


def test_a_locked_secret_service_collection_is_reported_locked_with_the_usual_body() -> None:
    load, log = _secret_service(locked=True)
    code, out = call(["describe"], load)
    assert code == proto.LOCKED
    body = json.loads(out)
    assert body["backend"] == "keyring.backends.SecretService.Keyring"
    assert body["secure"] is True
    assert log == ["dbus_init", "alias:default", "close"]


def test_an_unlocked_secret_service_collection_is_ok() -> None:
    load, log = _secret_service(locked=False)
    assert call(["describe"], load)[0] == proto.OK
    assert log[-1] == "close"


def test_the_preferred_collection_is_the_one_checked() -> None:
    load, log = _secret_service(locked=True, preferred="/org/freedesktop/secrets/collection/x")
    assert call(["describe"], load)[0] == proto.LOCKED
    assert log == ["dbus_init", "collection:/org/freedesktop/secrets/collection/x", "close"]


@pytest.mark.parametrize(
    "options",
    [
        {"missing": True},
        {"locked": RuntimeError()},
        {"no_module": True},
    ],
    ids=["missing_collection", "raises", "module_missing"],
)
def test_an_unknown_lock_state_is_reported_as_before(options: dict[str, Any]) -> None:
    load, _ = _secret_service(**options)
    code, out = call(["describe"], load)
    assert code == proto.OK
    assert json.loads(out)["secure"] is True


def test_a_backend_other_than_secret_service_never_touches_secretstorage() -> None:
    load, log = _secret_service(locked=True, module="keyring.backends.macOS")
    assert call(["describe"], load)[0] == proto.OK
    assert log == []


def test_an_unusable_secret_service_backend_is_not_asked_for_its_lock_state() -> None:
    load, log = _secret_service(locked=True, module="keyring.backends.fail")
    assert call(["describe"], load)[0] == proto.UNAVAILABLE
    assert log == []


def _unlisted_world(module: str = "vendor.stores") -> tuple[Callable[[str], types.ModuleType], Any]:
    backend = type("Keyring", (), {"priority": 1, "__module__": module})()
    load, kr = _fake()
    kr.core.load_env = lambda: backend  # type: ignore[attr-defined]
    installed: list[object] = []
    kr.set_keyring = installed.append  # type: ignore[attr-defined]
    return load, (installed, kr)


@pytest.mark.parametrize("op", [["get", "s", "u"], ["set", "s", "u"], ["delete", "s", "u"]])
def test_an_unlisted_selected_backend_is_refused_and_not_installed(op: list[str]) -> None:
    load, (installed, kr) = _unlisted_world()
    code, out = call(op, load, b"pw")
    assert code == proto.UNAVAILABLE
    assert json.loads(out) == {"reason": "unlisted"}
    assert installed == []
    assert kr.calls == []
    assert kr.store == {}


def test_describe_reports_an_unlisted_backend_with_its_reason() -> None:
    load, (installed, _) = _unlisted_world()
    code, out = call(["describe"], load)
    body = json.loads(out)
    assert code == proto.UNAVAILABLE
    assert (body["secure"], body["reason"]) == (False, "unlisted")
    assert installed == []
