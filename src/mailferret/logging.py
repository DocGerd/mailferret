"""stderr-only logging with secret redaction (T-03) and no mail-derived text (T-21)."""

import base64
import logging
import re
import sys
import threading
import warnings
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from enum import IntEnum
from typing import Any

REDACTED = "***"
_SAFE_VALUE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
# Closed set of str-valued keys: configured ids and protocol tokens, never mail data.
_STR_KEYS = frozenset({"account", "mechanism", "limit"})
_COMMAND_LINE = re.compile(r"\b(?:LOGIN|AUTHENTICATE)\b", re.IGNORECASE)
_AUTH_PENDING = "[redacted: authenticate in progress]"
_UNFORMATTABLE = "[unformattable log record]"
_LOGGER_NAME = "mailferret"

_lock = threading.Lock()
_secret_forms: set[str] = set()
_auth_depth = 0
_handler: logging.Handler | None = None


def _forms(secret: str, login: str) -> set[str]:
    quoted = secret.replace("\\", "\\\\").replace('"', '\\"')
    blob = base64.b64encode(f"\0{login}\0{secret}".encode()).decode("ascii")
    return {secret, quoted, blob}


def register_secret(secret: str, login: str) -> None:
    """Add the raw, IMAP-quoted and SASL PLAIN base64 forms of a secret for the process."""
    if not secret:
        return
    with _lock:
        _secret_forms.update(_forms(secret, login))


def clear_secrets() -> None:
    with _lock:
        _secret_forms.clear()


def redact(text: str) -> str:
    """Replace registered secret forms, and whole LOGIN/AUTHENTICATE lines."""
    with _lock:
        forms = sorted(_secret_forms, key=len, reverse=True)
    for form in forms:
        text = text.replace(form, REDACTED)
    return "\n".join(REDACTED if _COMMAND_LINE.search(line) else line for line in text.split("\n"))


@contextmanager
def authenticate_in_progress() -> Iterator[None]:
    """While active, every record is replaced whole: continuation lines carry credentials."""
    global _auth_depth
    with _lock:
        _auth_depth += 1
    try:
        yield
    finally:
        with _lock:
            _auth_depth -= 1


_STANDARD_ATTRS = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {
    "message",
    "asctime",
    "taskName",
}


_PLAIN_TYPES = frozenset({str, int, float, bool, type(None)})


def _plain(value: Any) -> Any:
    """Keep exact scalars; anything else may render server text (T-21): keep its class name.

    An ``IntEnum`` member is its plain int value, taken by a path no override can change.
    """
    if isinstance(value, IntEnum):
        return int.__add__(value, 0)
    return value if type(value) in _PLAIN_TYPES else type(value).__qualname__


def _message(record: logging.LogRecord) -> str:
    try:
        record.msg = _plain(record.msg)
        args = record.args
        if args is None:
            pass
        elif isinstance(args, tuple):
            record.args = tuple(_plain(arg) for arg in args)
        elif isinstance(args, Mapping):
            record.args = {_plain(key): _plain(arg) for key, arg in args.items()}
        else:
            return _UNFORMATTABLE
        return record.getMessage()
    except Exception:
        return _UNFORMATTABLE


def _scrub_extras(record: logging.LogRecord) -> None:
    """Fail closed on ``extra=`` attributes: scalars and plain identifiers stay, the rest goes."""
    with _lock:
        pending = _auth_depth > 0
    for key, value in list(record.__dict__.items()):
        if key in _STANDARD_ATTRS:
            continue
        if not isinstance(key, str) or not _SAFE_VALUE.fullmatch(key) or _COMMAND_LINE.search(key):
            del record.__dict__[key]
        elif pending:
            record.__dict__[key] = REDACTED
        elif isinstance(value, str):
            plain = str.__str__(value)
            ok = _SAFE_VALUE.fullmatch(plain) and not _COMMAND_LINE.search(plain)
            record.__dict__[key] = redact(plain) if ok else REDACTED
        elif type(value) not in _PLAIN_TYPES:
            record.__dict__[key] = REDACTED


class RedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        with _lock:
            pending = _auth_depth > 0
        message = _AUTH_PENDING if pending else redact(_message(record))
        record.msg = message
        record.args = None
        # Exception text and tracebacks carry server text (T-21).
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        _scrub_extras(record)
        return True


_factory_marker = "_mailferret_redacting"


def _install_record_factory() -> None:
    """Redact at record creation so no logger, configured or not, can emit a raw secret."""
    previous = logging.getLogRecordFactory()
    if getattr(previous, _factory_marker, False):
        return

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        RedactionFilter().filter(record)
        return record

    setattr(factory, _factory_marker, True)
    logging.setLogRecordFactory(factory)


def _install_extra_scrubber() -> None:
    """``makeRecord`` copies ``extra=`` after the factory ran, so scrub there for every handler."""
    previous = logging.Logger.makeRecord
    if getattr(previous, _factory_marker, False):
        return

    def make_record(self: logging.Logger, *args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(self, *args, **kwargs)
        _scrub_extras(record)
        return record

    setattr(make_record, _factory_marker, True)
    logging.Logger.makeRecord = make_record  # type: ignore[method-assign]


_install_record_factory()
_install_extra_scrubber()

_LXML_GIL_WARNING = (
    r"The global interpreter lock \(GIL\) has been enabled to load module 'lxml\.etree', "
    r"which has not declared that it can run safely without the GIL"
)
# Runs at import of this module, which every entry point loads before lxml is first imported.
warnings.filterwarnings("ignore", message=_LXML_GIL_WARNING, category=RuntimeWarning)


def event(
    logger: logging.Logger, level: int, code: str, **fields: int | float | bool | str
) -> None:
    """Log a code plus ids, sizes and durations.

    Values must be int, float or bool; str only under a key in _STR_KEYS. Everything else,
    bytes included, is refused, as is any token the LOGIN/AUTHENTICATE rule would swallow.
    Subclasses are rendered by the base type, so an override cannot choose the text.
    """
    parts = [_checked(code, "code")]
    for key, value in fields.items():
        if isinstance(value, str):
            if key not in _STR_KEYS:
                raise ValueError(f"log field {key!r} may not hold a string")
            text = _checked(value, key)
        elif isinstance(value, bool):
            text = "True" if value is True else "False"
        elif isinstance(value, int):
            text = int.__repr__(value)
        elif isinstance(value, float):
            text = float.__repr__(value)
        else:
            raise TypeError(f"log field {key!r} must be int, float or bool")
        parts.append(f"{_checked(key, 'key')}={text}")
    logger.log(level, " ".join(parts))


def _checked(value: str, what: str) -> str:
    if not _SAFE_VALUE.fullmatch(value):
        raise ValueError(f"log {what} is not a plain identifier")
    if _COMMAND_LINE.search(value):
        raise ValueError(f"log {what} would be redacted as a command line")
    return str.__str__(value)


def get_logger(name: str | None = None) -> logging.Logger:
    return logging.getLogger(_LOGGER_NAME if name is None else f"{_LOGGER_NAME}.{name}")


_IMAPCLIENT = "imapclient"
_IMAPCLIENT_CHILDREN = ("imapclient.imaplib", "imapclient.imapclient", "imapclient.util")


def pin_imapclient_logging() -> None:
    """Pin imapclient's logging off (T-03, T-21); idempotent, the one owner of the pin.

    imapclient logs commands, the username and raw server lines, and ``imapclient.util`` warns
    with raw 8-bit bytes. The logger is set to ``CRITICAL + 1`` with ``propagate = False`` and a
    ``NullHandler``; a WARNING pin still reaches stderr through ``logging.lastResort``, so both
    parts are required. Its children are reset so nothing of their own can reach a handler.
    """
    logger = logging.getLogger(_IMAPCLIENT)
    logger.setLevel(logging.CRITICAL + 1)
    logger.propagate = False
    logger.handlers[:] = [logging.NullHandler()]
    for name in _IMAPCLIENT_CHILDREN:
        child = logging.getLogger(name)
        child.setLevel(logging.NOTSET)
        child.disabled = False
        child.propagate = True
        child.handlers[:] = []


def logging_is_pinned() -> bool:
    """Whether every imapclient logger is disabled and cannot reach a handler outside."""
    parent = logging.getLogger(_IMAPCLIENT)
    if parent.propagate or parent.level <= logging.CRITICAL:
        return False
    if len(parent.handlers) != 1 or type(parent.handlers[0]) is not logging.NullHandler:
        return False
    for name in _IMAPCLIENT_CHILDREN:
        child = logging.getLogger(name)
        if not child.propagate or child.isEnabledFor(logging.CRITICAL) or child.handlers:
            return False
    return True


def configure_logging(level: int = logging.WARNING) -> None:
    """Route the mailferret logger to stderr only; safe to call repeatedly."""
    global _handler
    logger = logging.getLogger(_LOGGER_NAME)
    if _handler is not None:
        logger.removeHandler(_handler)
    handler = logging.StreamHandler(sys.stderr)
    handler.addFilter(RedactionFilter())
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    _handler = handler
    pin_imapclient_logging()
