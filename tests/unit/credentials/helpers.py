from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

_FAKE_KEYRING = """
import hashlib, os, sys, types
store = {store!r}
errors = types.ModuleType("keyring.errors")
for name, base in (("KeyringError", Exception),):
    setattr(errors, name, type(name, (base,), {{}}))
for name in ("NoKeyringError", "KeyringLocked", "PasswordDeleteError", "InitError"):
    setattr(errors, name, type(name, (errors.KeyringError,), {{}}))
kr = types.ModuleType("keyring")
class Backend:
    priority = 1
Backend.__module__, Backend.__qualname__ = "keyring.backends.SecretService", "Keyring"
def _path(service, username):
    return os.path.join(store, hashlib.sha256((service + "|" + username).encode()).hexdigest())
def get_password(service, username):
    try:
        with open(_path(service, username)) as f:
            return f.read()
    except FileNotFoundError:
        return None
def set_password(service, username, password):
    with open(_path(service, username), "w") as f:
        f.write(password)
def delete_password(service, username):
    try:
        os.remove(_path(service, username))
    except FileNotFoundError:
        raise errors.PasswordDeleteError()
kr.set_keyring = lambda backend: None
kr.get_password, kr.set_password = get_password, set_password
kr.delete_password = delete_password
core = types.ModuleType("keyring.core")
core.load_env = lambda: None
bk = types.ModuleType("keyring.backend")
bk.get_all_keyring = lambda: [Backend()]
bk.by_priority = lambda backend: backend.priority
fail = types.ModuleType("keyring.backends.fail")
fail.Keyring = Backend
sys.modules.update({{
    "keyring": kr, "keyring.errors": errors, "keyring.core": core,
    "keyring.backend": bk, "keyring.backends.fail": fail,
}})
from mailferret.credentials.keyring_probe import main
sys.exit(main())
"""


def fake_keyring(store: Path, module: str = "keyring.backends.SecretService") -> str:
    """Code for a stand-in probe that runs the real worker over a file-backed fake ``keyring``."""
    code = _FAKE_KEYRING.format(store=str(store))
    return code.replace('"keyring.backends.SecretService"', repr(module), 1)


def py(code: str) -> list[str]:
    return [sys.executable, "-I", "-c", code]


def fake_probe(code: str) -> list[str]:
    """argv prefix for a stand-in probe; the parent appends the operation and the entry key."""
    return py(code)


def pid_dead(pid: int, wait: float = 5.0) -> bool:
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if sys.platform == "win32":
            out = subprocess.run(  # noqa: S603
                ["tasklist", "/FI", f"PID eq {pid}"],  # noqa: S607
                capture_output=True,
                text=True,
                check=False,
            ).stdout
            if str(pid) not in out:
                return True
        else:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            state = subprocess.run(  # noqa: S603
                ["ps", "-o", "stat=", "-p", str(pid)],  # noqa: S607
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
            if not state or state.startswith("Z"):
                return True
        time.sleep(0.05)
    return False


def read_pid(path: Path, wait: float = 5.0) -> int:
    end = time.monotonic() + wait
    while time.monotonic() < end:
        if path.exists() and path.read_text():
            return int(path.read_text())
        time.sleep(0.02)
    raise AssertionError("pid file not written")
