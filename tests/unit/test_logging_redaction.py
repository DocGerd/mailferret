import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest

from mailferret import logging as mflog

LOGIN = "user@example.com"
MARK = "Zq7Kx9"

SECRETS = [
    f"it's-{MARK}",
    f'say"hi"-{MARK}',
    f"both'\"-{MARK}",
    f"it's\x1b-{MARK}",
    f"trailing-{MARK}\\",
    f"tab\there-{MARK}\x1b",
    f"café-{MARK}-€",
    f"emoji-{MARK}-\U0001f600",
    f"mixed'\"\\é\x01-{MARK}",
]
SAFE_SECRET = f"hunter2-{MARK}"


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    mflog._clear_secrets()
    yield
    mflog._clear_secrets()


@pytest.fixture
def seen() -> Iterator[tuple[logging.Logger, list[dict[str, Any]]]]:
    logger = logging.getLogger("mailferret.test_redaction")
    out: list[dict[str, Any]] = []

    class Grab(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            out.append({**record.__dict__, "rendered": record.getMessage()})

    handler = Grab()
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    yield logger, out
    logger.removeHandler(handler)


def _quoted(secret: str) -> str:
    return secret.replace("\\", "\\\\").replace('"', '\\"')


def _single(secret: str) -> list[str]:
    out: list[str] = []
    for base in (secret, _quoted(secret)):
        out += [
            repr(base),
            ascii(base),
            repr(base.encode()),
            str(base.encode()),
            json.dumps(base),
            json.dumps(base, ensure_ascii=False),
            str([base]),
            str({base: base}),
            str((base,)),
        ]
    return out


def _nested(secret: str) -> list[str]:
    out: list[str] = []
    for base in (secret, _quoted(secret)):
        out += [
            repr(repr(base)),
            ascii(repr(base)),
            repr(str(base.encode())),
            repr(json.dumps(base)),
            "%r" % str([base]),  # noqa: UP031
            repr([repr(base)]),
        ]
    return out


def _renderings(secret: str) -> list[str]:
    return _single(secret) + _nested(secret)


def _inners(secret: str) -> list[str]:
    inners = []
    for text in _renderings(secret):
        inners.append(text[1:-1])
        if text.startswith("b"):
            inners.append(text[2:-1])
    return inners


def _clean(text: str) -> bool:
    return MARK not in text


@pytest.mark.parametrize("secret", SECRETS)
def test_every_rendering_of_a_secret_is_redacted(secret: str) -> None:
    mflog.register_secret(secret, LOGIN)
    for text in _renderings(secret):
        out = mflog.redact(text)
        assert _clean(out), text
        assert out != text


@pytest.mark.parametrize("secret", SECRETS)
def test_embedded_inner_text_is_redacted(secret: str) -> None:
    mflog.register_secret(secret, LOGIN)
    for inner in _inners(secret):
        assert _clean(mflog.redact(f"before {inner} after")), inner


@pytest.mark.parametrize("secret", SECRETS)
def test_log_formats_of_a_secret(secret: str, seen) -> None:
    logger, out = seen
    mflog.register_secret(secret, LOGIN)
    logger.info("%r | %a | %s", secret, secret, secret)
    logger.info("%r", secret.encode())
    logger.info("%s", [secret])
    logger.info("%r", {secret: secret})
    logger.info("%(k)r", {"k": secret})
    for text in _renderings(secret):
        logger.info(text)
        logger.info("%s", text)
        logger.info("x", extra={"note": text})
    for text in _single(secret):
        logger.info("%r", text)
        logger.info("%a", text)
    assert len(out) > 5
    for record in out:
        for value in record.values():
            assert _clean(str(value)), value


@pytest.mark.parametrize("secret", SECRETS)
def test_extras_never_carry_a_rendering(secret: str, seen) -> None:
    logger, out = seen
    mflog.register_secret(secret, LOGIN)
    for text in _renderings(secret):
        logger.info("x", extra={"a": text, "b": [text], "c": {text: text}, "d": text.encode()})
    assert out
    for record in out:
        assert all(_clean(str(v)) for v in record.values())


def test_forms_are_not_over_broad() -> None:
    mflog.register_secret(f"it's-{MARK}", LOGIN)
    assert mflog.redact("an ordinary line of text") == "an ordinary line of text"


class Plain:
    pass


def test_plain_class_name_is_kept() -> None:
    assert mflog._plain(Plain()) == "Plain"
    assert mflog._plain([1]) == "list"


def test_qualname_equal_to_a_secret_is_opaque() -> None:
    mflog.register_secret(SAFE_SECRET, LOGIN)
    hostile = type("X", (), {"__qualname__": SAFE_SECRET})
    assert mflog._plain(hostile()) == "[object]"


@pytest.mark.parametrize(
    "name", ["LOGIN-a1", "A1 LOGIN u p", "x" * 65, "has space", "multi\nline", "", "<locals>.C"]
)
def test_unsafe_qualname_is_opaque(name: str) -> None:
    hostile = type("X", (), {"__qualname__": name})
    assert mflog._plain(hostile()) == "[object]"


def test_qualname_str_subclass_is_opaque() -> None:
    class Sneaky(str):
        __slots__ = ()

    hostile = type("X", (), {"__qualname__": Sneaky("ok-name")})
    assert mflog._plain(hostile()) == "[object]"


class _SpoofMeta(type):
    def __getattribute__(cls, name: str) -> Any:
        if name == "__qualname__":
            return "Spoofed"
        return super().__getattribute__(name)


class Real(metaclass=_SpoofMeta):
    pass


def test_metaclass_attribute_override_cannot_choose_the_name() -> None:
    assert Real.__qualname__ == "Spoofed"
    assert mflog._plain(Real()) == "Real"


def test_hostile_class_in_a_log_call(seen) -> None:
    logger, out = seen
    mflog.register_secret(SAFE_SECRET, LOGIN)
    hostile = type("X", (), {"__qualname__": SAFE_SECRET})
    logger.info("%s %r", hostile(), hostile())
    assert SAFE_SECRET not in out[0]["rendered"]


def test_extra_key_holding_a_secret_is_dropped(seen) -> None:
    logger, out = seen
    mflog.register_secret(SAFE_SECRET, LOGIN)
    logger.info("hi", extra={SAFE_SECRET: 1, f"pre-{SAFE_SECRET}": 2, "fine": 3})
    assert SAFE_SECRET not in " ".join(out[0])
    assert out[0]["fine"] == 3


@pytest.mark.parametrize("value", [4242, 1.5, True])
def test_numeric_extra_that_renders_as_a_secret_is_redacted(seen, value) -> None:
    logger, out = seen
    mflog.register_secret(str(value), LOGIN)
    logger.info("hi", extra={"n": value, "ok": 7})
    assert out[0]["n"] == mflog.REDACTED
    assert out[0]["ok"] == 7


def test_numeric_extra_unrelated_to_a_secret_stays(seen) -> None:
    logger, out = seen
    mflog.register_secret(SAFE_SECRET, LOGIN)
    logger.info("hi", extra={"n": 4242, "f": 1.5, "b": True, "z": None})
    assert (out[0]["n"], out[0]["f"], out[0]["b"], out[0]["z"]) == (4242, 1.5, True, None)


class _BypassLogger(logging.Logger):
    def makeRecord(  # type: ignore[no-untyped-def]
        self, name, level, fn, lno, msg, args, exc_info, func=None, extra=None, sinfo=None
    ):
        record = logging.LogRecord(name, level, fn, lno, msg, args, exc_info, func, sinfo)
        for key, value in (extra or {}).items():
            record.__dict__[key] = value
        return record


def test_logger_subclass_bypassing_make_record_is_still_redacted() -> None:
    mflog.register_secret(SAFE_SECRET, LOGIN)
    name = "test_bypass_logger_not_mailferret"
    seen: list[dict[str, Any]] = []

    class Grab(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append({**record.__dict__, "rendered": record.getMessage()})

    previous = logging.getLoggerClass()
    logging.setLoggerClass(_BypassLogger)
    try:
        logger = logging.getLogger(name)
    finally:
        logging.setLoggerClass(previous)
    try:
        assert type(logger) is _BypassLogger
        logger.addHandler(Grab())
        logger.setLevel(logging.DEBUG)
        logger.propagate = False
        logger.info(
            "msg %s %s",
            SAFE_SECRET,
            [SAFE_SECRET],
            extra={"note": SAFE_SECRET, "obj": [SAFE_SECRET], SAFE_SECRET: 1},
        )
        logger.info(f"line {SAFE_SECRET}")
    finally:
        logging.Logger.manager.loggerDict.pop(name, None)
    assert len(seen) == 2
    for record in seen:
        assert all(SAFE_SECRET not in str(v) for v in record.values()), record
        assert all(SAFE_SECRET not in k for k in record)


def test_handle_scrubber_is_idempotent() -> None:
    before = logging.Handler.handle
    mflog._install_handle_scrubber()
    assert logging.Handler.handle is before


def test_handle_returns_the_original_result() -> None:
    class Drop(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            pass

    handler = Drop()
    record = logging.LogRecord("n", logging.INFO, "f", 1, "m", None, None)
    assert handler.handle(record)
    handler.addFilter(lambda r: False)
    assert not handler.handle(record)


def test_huge_int_extra_is_redacted_by_make_record(seen) -> None:
    logger, out = seen
    logger.info("hi", extra={"n": 10**5000, "ok": 1})
    assert out[0]["n"] == mflog.REDACTED
    assert out[0]["ok"] == 1


def test_huge_int_extra_is_redacted_by_the_handle_backstop() -> None:
    record = logging.LogRecord("n", logging.INFO, "f", 1, "m", None, None)
    record.__dict__["n"] = 10**5000
    seen: list[Any] = []

    class Grab(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record.__dict__["n"])

    Grab().handle(record)
    assert seen == [mflog.REDACTED]
