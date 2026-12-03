"""``command`` credential backend under the process rules of A§2.1 (T-02, T-11, T-17)."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from mailferret.credentials import recipe
from mailferret.credentials.bindings import check_binding, remove_binding, write_binding
from mailferret.credentials.errors import (
    Cause,
    CredentialBackendError,
    CredentialBackendUnavailable,
    CredentialError,
    CredentialLimitExceeded,
    CredentialLocked,
    CredentialNotFound,
    CredentialSigningFailed,
    CredentialTimeout,
    CredentialWriteTimeout,
)
from mailferret.credentials.frames import clear_chain_frames
from mailferret.credentials.process import BoundedResult, minimal_env, process_cwd, run_bounded
from mailferret.credentials.protocol import BackendDescription, EntryKey
from mailferret.credentials.secret import Secret, accept_registered, validate_new_secret
from mailferret.limits import Limits
from mailferret.logging import register_secret

_SESSION_NAMES = ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
_FORBIDDEN = frozenset("\r\n\0")


class CommandBackend:
    def __init__(
        self,
        data_dir: Path,
        get_argv: Sequence[str],
        set_argv: Sequence[str] | None = None,
        *,
        env: Mapping[str, str] | None = None,
        limits: Limits | None = None,
        environ: Mapping[str, str] | None = None,
        create_data_dir: bool = True,
    ) -> None:
        self._create = create_data_dir
        self._data_dir = data_dir
        self._get_argv = list(get_argv)
        self._set_argv = list(set_argv) if set_argv is not None else None
        self._env = dict(env or {})
        self._limits = limits or Limits()
        self._environ = environ

    def read_only(self) -> CommandBackend:
        return CommandBackend(
            self._data_dir,
            self._get_argv,
            self._set_argv,
            env=self._env,
            limits=self._limits,
            environ=self._environ,
            create_data_dir=False,
        )

    def _prepare(self, argv: Sequence[str]) -> dict[str, str]:
        if not argv or not Path(argv[0]).is_absolute():
            raise CredentialBackendError(Cause.COMMAND_NOT_ABSOLUTE) from None
        for name, value in self._env.items():
            if name not in recipe.CREDENTIAL_ENV_ALLOWLIST or _FORBIDDEN & set(value):
                raise CredentialBackendError(Cause.COMMAND_ENV_REFUSED) from None
        if not recipe.gpg_opts_allowed(self._env.get(recipe.GPG_OPTS, "")):
            raise CredentialBackendError(Cause.COMMAND_ENV_REFUSED) from None
        if self._create:
            process_cwd(self._data_dir, create=True)
        environ = os.environ if self._environ is None else self._environ
        names: tuple[str, ...] = (
            "GNUPGHOME",
            "PASSWORD_STORE_DIR",
            recipe.SIGNING_KEY,
            "XDG_CONFIG_HOME",
        )
        if sys.platform.startswith("linux"):
            names += _SESSION_NAMES
        return minimal_env(environ, self._env, names=names)

    def _invoke(self, argv: Sequence[str], stdin_data: bytes | None) -> BoundedResult:
        return self._run(argv, self._prepare(argv), stdin_data)

    def _run(
        self,
        argv: Sequence[str],
        env: dict[str, str],
        stdin_data: bytes | None,
        *,
        write: bool = False,
    ) -> BoundedResult:
        use_recipe = recipe.is_pass_recipe(argv)
        user_opts = self._env.get(recipe.GPG_OPTS, "")
        result = run_bounded(
            argv,
            env=env,
            cwd=process_cwd(self._data_dir, create=self._create),
            deadline=self._limits.credential_command_seconds,
            stdout_cap=self._limits.credential_command_output_bytes,
            stderr_cap=self._limits.credential_stderr_bytes,
            stdin_data=stdin_data,
            status_cap=self._limits.credential_status_bytes if use_recipe else None,
            status_env=(lambda fd: recipe.pass_env(user_opts, fd)) if use_recipe else None,
        )
        failure = _failure_for(result, use_recipe, write=write)
        if failure is None:
            return result
        # Raised with no `result` in the frame: its stdout may be the secret.
        del result
        try:
            raise failure from None
        finally:
            del failure  # else frame -> failure -> traceback -> frame outlives the caller

    def get(self, key: EntryKey) -> Secret:
        if not check_binding(self._data_dir, key):
            raise CredentialNotFound from None
        result = self._invoke(self._get_argv, None)
        try:
            return accept_registered(result.stdout, key.login)
        finally:
            del result

    def set(self, key: EntryKey, secret: Secret) -> None:
        accepted: Secret | None = None
        try:
            if self._set_argv is None:
                raise CredentialBackendUnavailable from None
            if not self._create:
                raise CredentialBackendError(Cause.READ_ONLY) from None
            accepted = validate_new_secret(secret, self._limits.credential_command_output_bytes)
            register_secret(accepted.reveal(), key.login)
            env = self._prepare(self._set_argv)
            # A failed or ambiguous write must leave no binding, so a later get finds nothing.
            remove_binding(self._data_dir, key)
            self._run(self._set_argv, env, accepted.reveal().encode() + b"\n", write=True)
            write_binding(self._data_dir, key)
        except BaseException as exc:
            # The finished frames below still hold the new secret and its encoding.
            del secret
            accepted = None
            clear_chain_frames(exc)
            raise

    def delete(self, key: EntryKey) -> None:
        if not self._create:
            raise CredentialBackendError(Cause.READ_ONLY) from None
        remove_binding(self._data_dir, key)

    def describe(self) -> BackendDescription:
        name = Path(self._get_argv[0]).name if self._get_argv else None
        secure = recipe.is_pass_recipe(self._get_argv)
        return BackendDescription(kind="command", backend=name, secure=secure, status="configured")


def _failure_for(
    result: BoundedResult, use_recipe: bool, *, write: bool = False
) -> CredentialError | None:
    if result.status == "timeout":
        if write and use_recipe:
            return CredentialWriteTimeout()
        return CredentialTimeout()
    if result.status == "limit_exceeded":
        return CredentialLimitExceeded()
    # pass ends with an unconditional `exit 0`, so a failed signature is only on stderr.
    if write and use_recipe and recipe.is_commit_failure(result.stderr):
        return CredentialSigningFailed()
    if result.returncode == 0:
        return None
    if use_recipe:
        if recipe.is_locked(result.aux):
            return CredentialLocked()
        if recipe.is_not_found(result.returncode, result.stderr):
            return CredentialNotFound()
    code = result.returncode
    if code is None:
        return CredentialBackendError(Cause.COMMAND_FAILED)
    if code < 0:
        return CredentialBackendError(Cause.SIGNAL, exit_status=-code)
    return CredentialBackendError(Cause.EXIT_STATUS, exit_status=code)
