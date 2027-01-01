"""Config schema (A§7). Unknown keys and secret-named keys are rejected (T-01, T-11)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from pathlib import PurePosixPath, PureWindowsPath
from types import MappingProxyType
from typing import Annotated, Any, Final, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)

from mailferret.credentials.recipe import CREDENTIAL_ENV_ALLOWLIST, GPG_OPTS, gpg_opts_allowed
from mailferret.limits import (
    CEILINGS,
    FETCH_LINE_ALLOWANCE_BYTES,
    FLOORS,
    MAX_FOLDER_NAME_BYTES,
    WRITE_MAX_MESSAGES_CEILING,
    WRITE_MAX_MESSAGES_DEFAULT,
    WRITE_MAX_RENAME_FOLDERS_CEILING,
    WRITE_MAX_RENAME_FOLDERS_DEFAULT,
    floor_violation,
    merge,
    violation,
)
from mailferret.limits import Limits as EffectiveLimits

ACCOUNT_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,31}$"
ACCOUNT_ID_RULE = (
    "start with a lowercase letter or digit, then lowercase letters, digits, `_` or `-`; "
    "at most 32 characters"
)
SUPPORTED_SCHEMA_VERSIONS = (1,)
AccountId = Annotated[str, StringConstraints(pattern=ACCOUNT_ID_PATTERN)]
PresetName = AccountId

DEFAULT_PORTS: Mapping[str, int] = MappingProxyType({"implicit": 993, "starttls": 143})

_SECRET_KEY = re.compile(r"pass(word|wd|phrase)|token|secret|api[_-]?key", re.IGNORECASE)


_UNPRINTABLE: Final = frozenset({"Cc", "Cf", "Zl", "Zp"})


def _no_control_chars(value: str | None) -> str | None:
    if value is not None and any(unicodedata.category(char) in _UNPRINTABLE for char in value):
        raise ValueError("must not contain control or invisible characters")
    return value


def _absolute(argv: list[str] | None) -> list[str] | None:
    if argv is not None and not (
        PurePosixPath(argv[0]).is_absolute() or PureWindowsPath(argv[0]).is_absolute()
    ):
        raise ValueError("the command must be an absolute path")
    return argv


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    @model_validator(mode="before")
    @classmethod
    def _reject_secret_keys(cls, data: Any) -> Any:
        if isinstance(data, dict):
            for key in data:
                if isinstance(key, str) and _SECRET_KEY.search(key):
                    raise ValueError("secret-named keys are not allowed in the config")
        return data


class Limits(_Strict):
    """Optional overrides: lower a ceiling, or raise the floor ``auth_pause_seconds``."""

    max_message_bytes: int | None = None
    max_part_bytes: int | None = None
    max_body_chars: int | None = None
    max_header_value_chars: int | None = None
    max_header_bytes: int | None = None
    max_mime_depth: int | None = None
    max_mime_parts: int | None = None
    max_attachment_bytes: int | None = None
    max_pdf_pages: int | None = None
    pdf_worker_seconds: int | None = None
    pdf_worker_memory_bytes: int | None = None
    pdf_stream_bytes: int | None = None
    imap_connect_seconds: int | None = None
    imap_read_seconds: int | None = None
    tool_deadline_seconds: int | None = None
    credential_command_seconds: int | None = None
    max_page_size: int | None = None
    max_candidates: int | None = None
    max_thread_messages: int | None = None
    max_alias_period_days: int | None = None
    max_alias_scan: int | None = None
    max_attachments_listed: int | None = None
    max_response_bytes: int | None = None
    max_line_bytes: int | None = None
    max_folders: int | None = None
    credential_command_output_bytes: int | None = None
    max_query_chars: int | None = None
    max_criteria: int | None = None
    fetch_batch_size: int | None = None
    max_command_response_bytes: int | None = None
    max_response_line_bytes: int | None = None
    keyring_probe_seconds: int | None = None
    credential_stderr_bytes: int | None = None
    credential_status_bytes: int | None = None
    max_header_values: int | None = None
    max_header_addresses: int | None = None
    max_thread_ids: int | None = None
    idle_timeout_seconds: int | None = None
    auth_pause_seconds: int | None = None

    @model_validator(mode="after")
    def _only_lower(self) -> Self:
        for key in CEILINGS:
            value = getattr(self, key)
            problem = None if value is None else violation(key, value)
            if problem:
                raise ValueError(problem)
        for key in FLOORS:
            value = getattr(self, key)
            problem = None if value is None else floor_violation(key, value)
            if problem:
                raise ValueError(problem)
        line = self.max_line_bytes or CEILINGS["max_line_bytes"]
        lines = self.max_response_line_bytes or CEILINGS["max_response_line_bytes"]
        if lines < line + FETCH_LINE_ALLOWANCE_BYTES:
            raise ValueError(
                "max_response_line_bytes must hold one line and one fetched message's lines "
                "(max_line_bytes plus the per-message allowance)"
            )
        return self

    def resolve(self) -> EffectiveLimits:
        return merge(self.model_dump())


# A host name: no whitespace, control characters, '@', angle brackets, quotes or comments.
_OWN_MTA: Final = re.compile(r"[^\s\x00-\x1f\x7f<>()@\"\\;,]{1,255}")


class Aliases(_Strict):
    domains: list[str] = Field(default_factory=list)
    plus_separator: str | None = Field(default=None, min_length=1)
    header_priority: list[str] = Field(
        default_factory=lambda: ["Delivered-To", "X-Original-To", "To", "Cc"]
    )
    own_mta: str | None = Field(default=None, min_length=1)

    @field_validator("own_mta")
    @classmethod
    def _plain_own_mta(cls, value: str | None) -> str | None:
        if value is not None and not _OWN_MTA.fullmatch(value):
            raise ValueError("own_mta must be a plain host name")
        return value


class CredentialCommand(_Strict):
    get: list[str] = Field(min_length=1)
    set: list[str] | None = Field(default=None, min_length=1)
    env: dict[str, str] = Field(default_factory=dict)

    _absolute_command = field_validator("get", "set")(_absolute)

    @field_validator("env")
    @classmethod
    def _env_allowlist(cls, env: dict[str, str]) -> dict[str, str]:
        for name in env:
            if name not in CREDENTIAL_ENV_ALLOWLIST:
                raise ValueError("env holds a name outside the allowlist")
        if GPG_OPTS in env and not gpg_opts_allowed(env[GPG_OPTS]):
            raise ValueError(f"{GPG_OPTS} holds an option outside the allowlist")
        return env


class Disabled(_Strict):
    """Reserved position: only `enabled = false` validates (A§2.5)."""

    enabled: StrictBool = False

    @field_validator("enabled")
    @classmethod
    def _stay_disabled(cls, enabled: bool) -> bool:
        if enabled:
            raise ValueError("this feature cannot be enabled in this version")
        return enabled


# Until the rename is complete (PLAN W21).
RENAME_ENABLEABLE: Final = False
WriteOperation = Literal["move", "trash", "create_folder", "delete_folder", "rename_folder"]


def _folder_name(name: str) -> str:
    if not name:
        raise ValueError("a folder name must not be empty")
    _no_control_chars(name)
    if len(name.encode("utf-8")) > MAX_FOLDER_NAME_BYTES:
        raise ValueError(f"a folder name must be at most {MAX_FOLDER_NAME_BYTES} bytes")
    return name


class WriteConfig(_Strict):
    enabled: StrictBool = False
    operations: list[WriteOperation] = Field(default_factory=list)
    trash_folder: str | None = None
    protected_folders: list[str] = Field(default_factory=list)
    max_messages: Annotated[int, Field(strict=True, ge=1, le=WRITE_MAX_MESSAGES_CEILING)] = (
        WRITE_MAX_MESSAGES_DEFAULT
    )
    max_rename_folders: Annotated[
        int, Field(strict=True, ge=1, le=WRITE_MAX_RENAME_FOLDERS_CEILING)
    ] = WRITE_MAX_RENAME_FOLDERS_DEFAULT

    @field_validator("operations")
    @classmethod
    def _no_repeat(cls, operations: list[WriteOperation]) -> list[WriteOperation]:
        if len(set(operations)) != len(operations):
            raise ValueError("an operation is listed twice")
        if "rename_folder" in operations and not RENAME_ENABLEABLE:
            raise ValueError("rename_folder cannot be enabled in this version of mailferret")
        return operations

    @field_validator("trash_folder")
    @classmethod
    def _trash_name(cls, name: str | None) -> str | None:
        if name is None:
            return name
        if _folder_name(name).upper() == "INBOX":
            raise ValueError("trash_folder must not be INBOX")
        return name

    @field_validator("protected_folders")
    @classmethod
    def _protected_names(cls, names: list[str]) -> list[str]:
        for name in names:
            _folder_name(name)
        return names

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.trash_folder is not None and self.trash_folder in self.protected_folders:
            raise ValueError("trash_folder must not also be protected")
        if self.enabled and not self.operations:
            raise ValueError("enabled = true needs at least one operation")
        return self


class Preset(_Strict):
    description: str = ""
    host: str | None = Field(default=None, min_length=1)
    port: int | None = Field(default=None, ge=1, le=65535)
    tls: Literal["implicit", "starttls"] | None = None
    login_is_address: bool = False
    header_priority: list[str] | None = Field(default=None, min_length=1)
    source: str | None = Field(default=None, min_length=1)

    _plain_host = field_validator("host")(_no_control_chars)

    @field_validator("source")
    @classmethod
    def _https_url(cls, value: str | None) -> str | None:
        if value is None:
            return value
        _no_control_chars(value)
        try:
            parts = urlsplit(value)
            host = parts.hostname
            parts.port  # noqa: B018 - raises ValueError on a non-numeric port
        except ValueError:
            raise ValueError("source must be an https URL") from None
        if (
            parts.scheme != "https"
            or not host
            or "@" in parts.netloc
            or any(char.isspace() or char == "\\" for char in value)
        ):
            raise ValueError("source must be an https URL")
        return value


class Account(_Strict):
    preset: PresetName | None = None
    host: str | None = Field(default=None, min_length=1)
    port: int | None = Field(default=None, ge=1, le=65535)
    tls: Literal["implicit", "starttls"] | None = None
    login: str = Field(min_length=1)
    credential_backend: Literal["keyring", "command"] = "keyring"
    ca_file: str | None = Field(default=None, min_length=1)
    aliases: Aliases = Field(default_factory=Aliases)
    credential_command: CredentialCommand | None = None
    write: WriteConfig = Field(default_factory=WriteConfig)

    _plain_text = field_validator("host", "login", "ca_file")(_no_control_chars)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.preset is None and (self.host is None or self.tls is None):
            raise ValueError("host and tls are required without a preset")
        if self.credential_backend == "command" and self.credential_command is None:
            raise ValueError("credential_backend 'command' needs credential_command")
        if self.credential_backend == "keyring" and self.credential_command is not None:
            raise ValueError("credential_command needs credential_backend 'command'")
        return self

    @property
    def effective_port(self) -> int | None:
        if self.port is not None:
            return self.port
        return DEFAULT_PORTS.get(self.tls or "")


class Config(_Strict):
    schema_version: StrictInt = 1
    default_account: AccountId | None = None
    limits: Limits = Field(default_factory=Limits)
    accounts: dict[AccountId, Account] = Field(default_factory=dict)
    presets: dict[PresetName, Preset] = Field(default_factory=dict)
    smtp: Disabled = Field(default_factory=Disabled)

    @field_validator("schema_version")
    @classmethod
    def _known_version(cls, version: int) -> int:
        if version not in SUPPORTED_SCHEMA_VERSIONS:
            supported = ", ".join(str(v) for v in SUPPORTED_SCHEMA_VERSIONS)
            raise ValueError(f"unsupported schema_version; supported: {supported}")
        return version

    @model_validator(mode="after")
    def _default_exists(self) -> Self:
        if self.default_account is not None and self.default_account not in self.accounts:
            raise ValueError("default_account names no configured account")
        return self
