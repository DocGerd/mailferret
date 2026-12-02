import base64
import logging
from collections import UserDict
from collections.abc import Iterator
from typing import Any

import pytest

from mailferret import logging as mflog

SECRET = 'dummy"pass\\word-NOT-REAL'  # noqa: S105
LOGIN = "user@example.com"


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    mflog._clear_secrets()
    yield
    mflog._clear_secrets()
    logging.getLogger("mailferret").handlers.clear()
    mflog._handler = None


def _forms() -> list[str]:
    quoted = SECRET.replace("\\", "\\\\").replace('"', '\\"')
    blob = base64.b64encode(f"\0{LOGIN}\0{SECRET}".encode()).decode()
    return [SECRET, quoted, blob]


@pytest.mark.parametrize("form", _forms())
def test_each_secret_form_is_redacted(form: str) -> None:
    mflog.register_secret(SECRET, LOGIN)
    assert form not in mflog.redact(f"before {form} after")


def test_login_and_authenticate_lines_redacted_whole() -> None:
    out = mflog.redact('A1 LOGIN user "x"\nok\nA2 AUTHENTICATE PLAIN abc')
    assert out == "***\nok\n***"


def test_records_reach_stderr_only(capfd: pytest.CaptureFixture[str]) -> None:
    mflog.configure_logging(logging.DEBUG)
    mflog.register_secret(SECRET, LOGIN)
    log = mflog.get_logger("t")
    for form in _forms():
        log.error("leak %s", form)
    out, err = capfd.readouterr()
    assert out == ""
    assert err.count("***") == 3
    assert not any(f in err for f in _forms())


def test_continuation_lines_redacted_while_authenticating(
    capfd: pytest.CaptureFixture[str],
) -> None:
    mflog.configure_logging(logging.DEBUG)
    log = mflog.get_logger("t")
    with mflog.authenticate_in_progress():
        log.debug("+ AGVzZXIAcGFzcw==")
    log.debug("after")
    err = capfd.readouterr().err
    assert "AGVzZXI" not in err
    assert "after" in err


def test_exception_text_dropped(capfd: pytest.CaptureFixture[str]) -> None:
    mflog.configure_logging(logging.DEBUG)
    try:
        raise ValueError("NO folder-name-from-server")
    except ValueError:
        mflog.get_logger().exception("failed")
    err = capfd.readouterr().err
    assert "folder-name-from-server" not in err
    assert "Traceback" not in err


def test_event_accepts_numbers_and_allowlisted_strings(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    mflog.event(
        mflog.get_logger(), logging.INFO, "fetch_ok", uid=7, ratio=0.5, ok=True, account="work"
    )
    assert "fetch_ok uid=7 ratio=0.5 ok=True account=work" in caplog.text


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("folder", "Archive"),
        ("subject", "Invoice"),
        ("sender", "bob"),
        ("folder", "user@example.com"),
        ("subject", "Hello there, Bob"),
        ("account", "Hello there, Bob"),
    ],
)
def test_event_refuses_mail_strings(field: str, value: str) -> None:
    with pytest.raises(ValueError, match=r"string|plain identifier"):
        mflog.event(mflog.get_logger(), logging.INFO, "fetch_ok", **{field: value})


@pytest.mark.parametrize("value", [b"Hello there, Bob", bytearray(b"x"), None, ["a"]])
def test_event_refuses_non_scalar_values(value: object) -> None:
    for field in ("subject", "account", "uid"):
        with pytest.raises(TypeError, match="int, float or bool"):
            mflog.event(mflog.get_logger(), logging.INFO, "fetch_ok", **{field: value})  # type: ignore[arg-type]


def test_event_refuses_bytes_under_allowlisted_key() -> None:
    with pytest.raises(TypeError):
        mflog.event(mflog.get_logger(), logging.INFO, "fetch_ok", account=b"work")  # type: ignore[arg-type]


@pytest.mark.parametrize("code", ["login", "LOGIN-failed", "x.authenticate", "authenticate"])
def test_event_refuses_codes_the_command_rule_would_swallow(code: str) -> None:
    with pytest.raises(ValueError, match="command line"):
        mflog.event(mflog.get_logger(), logging.INFO, code)


def test_event_refuses_command_words_in_fields() -> None:
    log = mflog.get_logger()
    with pytest.raises(ValueError, match="command line"):
        mflog.event(log, logging.INFO, "auth_failed", mechanism="login")
    with pytest.raises(ValueError, match="command line"):
        mflog.event(log, logging.INFO, "auth_failed", **{"login": 1})  # type: ignore[arg-type]


@pytest.mark.parametrize("name", ["mailferret.child", "thirdparty"])
@pytest.mark.parametrize("configured", [False, True])
def test_malformed_log_call_never_raises_or_leaks(
    name: str,
    configured: bool,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    if configured:
        mflog.configure_logging(logging.DEBUG)
    caplog.set_level(logging.DEBUG)
    log = logging.getLogger(name)
    log.setLevel(logging.DEBUG)
    try:
        log.info("%d", "dummyarg-NOT-REAL")
        log.info("dummymsg-NOT-REAL %s %s", "dummyarg-NOT-REAL")
        log.info("%d", "dummyarg-NOT-REAL", exc_info=True)
    finally:
        log.setLevel(logging.NOTSET)
    seen = caplog.text + "".join(capfd.readouterr())
    assert "dummyarg-NOT-REAL" not in seen
    assert "dummymsg-NOT-REAL" not in seen
    assert "[unformattable log record]" in seen


@pytest.fixture
def _pristine_imapclient() -> Iterator[None]:
    names = ("imapclient", "imapclient.imaplib", "imapclient.x")
    loggers = [logging.getLogger(n) for n in names]
    saved = [(lg.level, lg.propagate, lg.handlers[:], lg.disabled) for lg in loggers]
    root = logging.getLogger()
    root_level = root.level
    for lg in loggers:
        lg.setLevel(logging.NOTSET)
        lg.propagate = True
        lg.handlers[:] = []
        lg.disabled = False
    try:
        yield
    finally:
        for lg, (level, propagate, handlers, disabled) in zip(loggers, saved, strict=True):
            lg.setLevel(level)
            lg.propagate = propagate
            lg.handlers[:] = handlers
            lg.disabled = disabled
        root.setLevel(root_level)


@pytest.mark.usefixtures("_pristine_imapclient")
def test_imapclient_logger_pinned() -> None:
    logging.getLogger().setLevel(logging.DEBUG)
    mflog.configure_logging(logging.DEBUG)
    logger = logging.getLogger("imapclient")
    assert logger.level == logging.CRITICAL + 1
    assert logger.propagate is False
    assert [type(h) for h in logger.handlers] == [logging.NullHandler]

    previous = logging.getLogRecordFactory()
    created: list[str] = []

    def spy(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = previous(*args, **kwargs)
        created.append(record.name)
        return record

    logging.setLogRecordFactory(spy)
    try:
        for name in ("imapclient", "imapclient.imaplib", "imapclient.x"):
            logging.getLogger(name).debug("server said \xff")
            logging.getLogger(name).warning("server said \xff")
            logging.getLogger(name).error("server said \xff")
    finally:
        logging.setLogRecordFactory(previous)
    assert [n for n in created if n.startswith("imapclient")] == []


def test_redaction_without_configure(caplog: pytest.LogCaptureFixture) -> None:
    mflog.register_secret(SECRET, LOGIN)
    caplog.set_level(logging.DEBUG)
    logging.getLogger("mailferret.child").error("x %s y", SECRET)
    logging.getLogger("other").error("x %s y", SECRET)
    assert SECRET not in caplog.text
    assert caplog.text.count("***") == 2


def test_secret_split_across_lines_is_redacted() -> None:
    mflog.register_secret("dummy\nsplit-NOT-REAL", LOGIN)
    assert "split-NOT-REAL" not in mflog.redact("a dummy\nsplit-NOT-REAL b")


class _LeakInt(int):
    def __str__(self) -> str:
        return "LEAK"

    __repr__ = __str__

    def __format__(self, spec: str) -> str:
        return "LEAK"


class _LeakFloat(float):
    def __str__(self) -> str:
        return "LEAK"

    __repr__ = __str__

    def __format__(self, spec: str) -> str:
        return "LEAK"


class _LeakStr(str):
    def __str__(self) -> str:
        return "LEAK"

    __repr__ = __str__

    def __format__(self, spec: str) -> str:
        return "LEAK"


def _event_message(caplog: pytest.LogCaptureFixture, **fields: Any) -> str:
    caplog.set_level(logging.INFO)
    caplog.clear()
    mflog.event(mflog.get_logger(), logging.INFO, "code", **fields)
    return caplog.records[0].getMessage()


def test_event_renders_numeric_subclasses_as_plain_numbers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    message = _event_message(caplog, n=_LeakInt(7), x=_LeakFloat(0.5), yes=True, no=False)
    assert message == "code n=7 x=0.5 yes=True no=False"


def test_event_renders_str_subclass_by_its_content(caplog: pytest.LogCaptureFixture) -> None:
    assert _event_message(caplog, account=_LeakStr("work")) == "code account=work"


def test_event_str_subclass_key_and_code_render_by_content(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    mflog.event(mflog.get_logger(), logging.INFO, _LeakStr("code"), **{_LeakStr("account"): "w"})
    assert caplog.records[0].getMessage() == "code account=w"
    assert "LEAK" not in caplog.text


class _Opaque:
    def __str__(self) -> str:
        return "opaque-text-NOT-REAL"


class _SecretStr(str):
    def __str__(self) -> str:
        return "other-text-NOT-REAL"

    def __format__(self, spec: str) -> str:
        return "other-text-NOT-REAL"


def _handler_records(logger: logging.Logger) -> tuple[logging.Handler, list[dict[str, Any]]]:
    seen: list[dict[str, Any]] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(dict(record.__dict__))

    handler = _Capture()
    handler.addFilter(mflog.RedactionFilter())
    logger.addHandler(handler)
    return handler, seen


@pytest.mark.parametrize("name", ["mailferret.child", "thirdparty"])
@pytest.mark.parametrize("configured", [False, True])
def test_extra_fields_are_scrubbed(name: str, configured: bool) -> None:
    mflog.register_secret(SECRET, LOGIN)
    if configured:
        mflog.configure_logging(logging.DEBUG)
    log = logging.getLogger(name)
    handler, seen = _handler_records(log)
    log.setLevel(logging.DEBUG)
    try:
        log.error(
            "x",
            extra={
                "tok": f"a {SECRET} b",
                "sub": _SecretStr("plain-id"),
                "ident": "abc-123",
                "line": "A1 LOGIN",
                "obj": _Opaque(),
                "items": [SECRET],
                "n": 3,
                "f": 0.5,
                "ok": True,
                "none": None,
            },
        )
    finally:
        log.setLevel(logging.NOTSET)
        log.removeHandler(handler)
    (fields,) = seen
    assert fields["tok"] == "***"
    assert fields["sub"] == "plain-id"
    assert fields["ident"] == "abc-123"
    assert fields["line"] == "***"
    assert type(fields["sub"]) is str
    assert fields["obj"] == "***"
    assert fields["items"] == "***"
    assert (fields["n"], fields["f"], fields["ok"], fields["none"]) == (3, 0.5, True, None)


def test_extra_fields_are_scrubbed_for_unfiltered_handlers() -> None:
    mflog.register_secret(SECRET, LOGIN)
    log = logging.getLogger("mailferret.child")
    seen: list[object] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record.__dict__["tok"])

    handler = _Capture()
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)
    try:
        log.error("x", extra={"tok": SECRET})
    finally:
        log.setLevel(logging.NOTSET)
        log.removeHandler(handler)
    assert seen == ["***"]


def test_filter_scrubs_extras_on_a_prebuilt_record() -> None:
    mflog.register_secret(SECRET, LOGIN)
    seen: list[object] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record.__dict__["tok"])

    handler = _Capture()
    handler.addFilter(mflog.RedactionFilter())
    handler.handle(logging.makeLogRecord({"msg": "m", "tok": SECRET}))
    assert seen == ["***"]


def test_extras_are_replaced_while_authenticating() -> None:
    log = logging.getLogger("thirdparty")
    seen: list[dict[str, Any]] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(dict(record.__dict__))

    handler = _Capture()
    log.addHandler(handler)
    log.setLevel(logging.DEBUG)
    try:
        with mflog.authenticate_in_progress():
            log.error("x", extra={"tok": "unregistered-token-NOT-REAL", "n": 3})
    finally:
        log.setLevel(logging.NOTSET)
        log.removeHandler(handler)
    (fields,) = seen
    assert fields["tok"] == "***"
    assert fields["n"] == "***"


def _raising() -> ValueError:
    return ValueError("NO server-text-NOT-REAL")


def _log_exception_arg(log: logging.Logger) -> None:
    log.warning("failed: %s", _raising())


def _log_exception_dict_arg(log: logging.Logger) -> None:
    log.warning("failed: %(e)s", {"e": _raising()})


def _log_exception_msg(log: logging.Logger) -> None:
    log.warning(_raising())  # type: ignore[arg-type]


class _ReprOfException:
    def __repr__(self) -> str:
        return repr(_raising())

    __str__ = __repr__


def _log_list_arg(log: logging.Logger) -> None:
    log.warning("failed: %s", [_raising()])


def _log_nested_tuple_arg(log: logging.Logger) -> None:
    log.warning("failed: %s", (1, (_raising(),)))


def _log_container_dict_arg(log: logging.Logger) -> None:
    log.warning("failed: %s", {"k": [_raising()]})


def _log_userdict_arg(log: logging.Logger) -> None:
    log.warning("failed: %(e)s", UserDict({"e": _raising()}))


def _log_userdict_container_arg(log: logging.Logger) -> None:
    log.warning("failed: %(e)s", UserDict({"e": (_raising(),)}))


def _log_repr_wrapped_arg(log: logging.Logger) -> None:
    log.warning("failed: %s %r", _ReprOfException(), _ReprOfException())


def _log_exception_key_arg(log: logging.Logger) -> None:
    log.warning("k %s", {_raising(): 1})


class _StrKey(str):
    __slots__ = ()

    def __repr__(self) -> str:
        return repr(_raising())


def _log_str_subclass_key_arg(log: logging.Logger) -> None:
    log.warning("k %s", {_StrKey("a"): 1})


def _log_tuple_key_arg(log: logging.Logger) -> None:
    log.warning("k %s", {(_raising(),): 1})


def _log_userdict_key_arg(log: logging.Logger) -> None:
    log.warning("k %s", UserDict({_raising(): 1}))


EXCEPTION_FORMS = [
    _log_exception_arg,
    _log_exception_dict_arg,
    _log_exception_msg,
    _log_list_arg,
    _log_nested_tuple_arg,
    _log_container_dict_arg,
    _log_userdict_arg,
    _log_userdict_container_arg,
    _log_repr_wrapped_arg,
    _log_exception_key_arg,
    _log_str_subclass_key_arg,
    _log_tuple_key_arg,
    _log_userdict_key_arg,
]


@pytest.mark.parametrize("emit", EXCEPTION_FORMS)
def test_exception_as_log_argument_keeps_class_name_only_on_stderr(
    emit: Any, capfd: pytest.CaptureFixture[str]
) -> None:
    mflog.configure_logging(logging.DEBUG)
    emit(mflog.get_logger("t"))
    err = capfd.readouterr().err
    assert "server-text-NOT-REAL" not in err
    assert err.strip()


@pytest.mark.parametrize("emit", EXCEPTION_FORMS[:3])
def test_exception_as_log_argument_keeps_the_class_name(
    emit: Any, capfd: pytest.CaptureFixture[str]
) -> None:
    mflog.configure_logging(logging.DEBUG)
    emit(mflog.get_logger("t"))
    assert "ValueError" in capfd.readouterr().err


@pytest.mark.parametrize("emit", EXCEPTION_FORMS)
@pytest.mark.parametrize("name", ["mailferret.child", "thirdparty"])
def test_exception_as_log_argument_keeps_class_name_only_in_records(
    emit: Any, name: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    emit(logging.getLogger(name))
    assert "server-text-NOT-REAL" not in caplog.text
    assert caplog.text.strip()


@pytest.mark.parametrize("args", [[_raising()], _ReprOfException(), {1, _raising()}])
def test_prebuilt_record_with_unplain_args_is_not_formatted(args: Any) -> None:
    record = logging.makeLogRecord(
        {"msg": "pre %s", "args": args, "levelno": logging.WARNING, "levelname": "WARNING"}
    )
    mflog.RedactionFilter().filter(record)
    assert "server-text-NOT-REAL" not in record.getMessage()
    assert record.getMessage().strip()


def test_stack_info_is_dropped(
    capfd: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    mflog.configure_logging(logging.DEBUG)
    caplog.set_level(logging.DEBUG)
    mflog.get_logger("t").error("x", stack_info=True)
    logging.getLogger("thirdparty").error("y", stack_info=True)
    seen = capfd.readouterr().err + caplog.text
    assert "Stack (most recent call last)" not in seen
    assert "x" in seen
