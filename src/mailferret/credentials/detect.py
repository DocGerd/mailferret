"""Keyring backend classification: only known-good backends are usable (T-01, T-17).

Works on class names, so it needs no ``keyring`` import and runs inside the probe. An
allowlisted backend is matched on its exact class, never its bases: a subclass or a
look-alike in another module is refused.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

ALLOWED_BACKENDS = frozenset(
    {
        "keyring.backends.macOS.Keyring",
        "keyring.backends.Windows.WinVaultKeyring",
        "keyring.backends.SecretService.Keyring",
        "keyring.backends.libsecret.Keyring",
        "keyring.backends.kwallet.DBusKeyring",
    }
)
_CHAINER = "keyring.backends.chainer.ChainerBackend"


@dataclass(frozen=True)
class Verdict:
    usable: bool
    reason: str | None = None


def qualified_name(backend: object) -> str:
    cls = type(backend)
    return f"{cls.__module__}.{cls.__qualname__}"


def _specific_refusal(backend: object) -> str | None:
    for cls in type(backend).__mro__:
        module, name = cls.__module__, cls.__name__
        if module == "keyring.backends.fail":
            return "fail"
        if module == "keyring.backends.null":
            return "null"
        if module.split(".")[0] == "keyrings" or "plaintext" in name.lower():
            return "plaintext"
    return None


def classify(backend: object) -> Verdict:
    reason = _specific_refusal(backend)
    if reason is not None:
        return Verdict(False, reason)
    name = qualified_name(backend)
    if name == _CHAINER:
        members = getattr(backend, "backends", None)
        children: list[object] = list(members) if isinstance(members, Iterable) else []
        if not children:
            return Verdict(False, "chainer_empty")
        for child in children:
            verdict = classify(child)
            if not verdict.usable:
                return verdict
        return Verdict(True)
    if name in ALLOWED_BACKENDS:
        return Verdict(True)
    return Verdict(False, "unlisted")
