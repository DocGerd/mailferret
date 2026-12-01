"""Load and write the config file."""

from __future__ import annotations

import os
import re
import stat
import tempfile
import tomllib
from collections.abc import Iterator, Mapping, MutableMapping
from pathlib import Path
from typing import Any, Final, get_args

import tomlkit
from pydantic import BaseModel, ValidationError

from mailferret.config.paths import resolve_location
from mailferret.config.schema import Config
from mailferret.limits import MAX_CONFIG_BYTES

_TOML_POSITION = re.compile(r"line (\d+), column (\d+)")


class ConfigError(Exception):
    """Invalid config. The message never contains values from the file (T-01)."""


_VALUE_ERROR = "Value error, "


def _model_types(annotation: object) -> Iterator[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        yield annotation
    for arg in get_args(annotation):
        yield from _model_types(arg)


def _field_names(model: type[BaseModel], seen: set[type[BaseModel]]) -> set[str]:
    if model in seen:
        return set()
    seen.add(model)
    names = set(model.model_fields)
    for info in model.model_fields.values():
        for inner in _model_types(info.annotation):
            names |= _field_names(inner, seen)
    return names


_DECLARED: Final = frozenset(_field_names(Config, set()))


def _segment(part: str | int) -> str:
    if isinstance(part, int):
        return str(part)
    return part if part in _DECLARED else "<key>"


def _describe(error: ValidationError) -> str:
    lines = [
        f"{'.'.join(_segment(part) for part in item['loc']) or '<root>'}: "
        f"{item['msg'].removeprefix(_VALUE_ERROR)}"
        for item in error.errors(include_input=False, include_url=False)
    ]
    return "invalid config:\n" + "\n".join(lines)


def parse(text: str) -> Config:
    try:
        config = Config.model_validate(tomllib.loads(text))
    except tomllib.TOMLDecodeError as exc:
        # The decoder's message can quote the offending character, so only the position is kept.
        message = "config is not valid TOML"
        position = _TOML_POSITION.search(str(exc))
        if position:
            message += f" (line {position[1]}, column {position[2]})"
    except RecursionError:
        message = "config is not valid TOML (nesting too deep)"
    except ValidationError as exc:
        message = _describe(exc)
    else:
        # Local import: providers imports config.schema.
        from mailferret.providers import builtin_presets

        shadowed = sorted(set(config.presets) & set(builtin_presets()))
        if not shadowed:
            return config
        message = "invalid config:\npresets: shadows a built-in preset: " + ", ".join(shadowed)
    # Raised outside the handlers so __context__ holds neither the file text nor its values.
    raise ConfigError(message)


def _read_fd(fd: int) -> bytes | None:
    """Close `fd` and return its bytes, capped at L-45 plus one; None unless a regular file."""
    handle = None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        handle = os.fdopen(fd, "rb")
        return handle.read(MAX_CONFIG_BYTES + 1)
    finally:
        if handle is None:
            os.close(fd)
        else:
            handle.close()


def _read_text(path: Path) -> str | None:
    """The file's text, or None when it does not exist. Only a regular file is opened for real.

    O_NONBLOCK keeps the open of a FIFO from waiting for a writer; the type is checked on the
    descriptor itself, so the check cannot race a swap of the path.
    """
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        message = f"cannot read config: {type(exc).__name__}"
    else:
        try:
            data = _read_fd(fd)
        except OSError as exc:
            message = f"cannot read config: {type(exc).__name__}"
        else:
            if data is None:
                message = "cannot read config: not a regular file"
            elif len(data) > MAX_CONFIG_BYTES:
                message = f"cannot read config: larger than L-45 ({MAX_CONFIG_BYTES} bytes)"
            else:
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError as exc:
                    message = f"cannot read config: {type(exc).__name__}"
                else:
                    return text.replace("\r\n", "\n").replace("\r", "\n")
    # Raised outside the handlers so __context__ stays empty.
    raise ConfigError(message)


def load(
    flag: str | os.PathLike[str] | None = None, env: Mapping[str, str] | None = None
) -> Config:
    """A missing file, including one named by an override, means no accounts (A§7)."""
    text = _read_text(resolve_location(flag, env).path)
    return Config() if text is None else parse(text)


def _merge(target: Any, data: Mapping[str, Any], full: Mapping[str, Any]) -> None:
    """Make `target` match `data`, leaving values that already equal a default untouched.

    `full` is the same section with defaults included.
    """
    for key in [k for k in target if k not in full]:
        del target[key]
    for key, default in full.items():
        if key in data:
            value = data[key]
            if isinstance(value, Mapping):
                if not isinstance(target.get(key), MutableMapping):
                    target[key] = tomlkit.table()
                _merge(target[key], value, default)
            elif target.get(key) != value:
                target[key] = value
        elif key in target:
            if isinstance(default, Mapping) and isinstance(target[key], MutableMapping):
                _merge(target[key], {}, default)
            elif target[key] != default:
                del target[key]


def write(
    config: Config,
    flag: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Atomic write with mode 0600, keeping the comments of an existing file."""
    path = resolve_location(flag, env).path
    doc = tomlkit.document()
    try:
        existing = _read_text(path)
        if existing is not None:
            doc = tomlkit.parse(existing)
    except ConfigError as exc:
        message = f"{exc}; the file was left untouched"
    except ValueError as exc:
        message = f"cannot read config: {type(exc).__name__}; the file was left untouched"
    else:
        message = ""
    # Raised outside the handlers so __context__ holds neither the file text nor its values.
    if message:
        raise ConfigError(message)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = {
        "schema_version": config.schema_version,
        **config.model_dump(mode="json", exclude_defaults=True),
    }
    _merge(doc, data, config.model_dump(mode="json", exclude_none=True))
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(tomlkit.dumps(doc))
            handle.flush()
            os.fsync(handle.fileno())
        Path(tmp).chmod(0o600)
        Path(tmp).replace(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path
