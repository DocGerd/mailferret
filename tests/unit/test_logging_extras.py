import logging
import subprocess
import sys
import textwrap
import warnings
from enum import IntEnum

import pytest

from mailferret import logging as mflog


@pytest.fixture
def capture():
    logger = logging.getLogger("mailferret.test_extras")
    records: list[logging.LogRecord] = []

    class Grab(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = Grab()
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    yield logger, records
    logger.removeHandler(handler)


@pytest.mark.parametrize(
    "key",
    [
        "evil key with spaces",
        "line\nbreak",
        "LOGIN_a1 secret",
        "LOGIN",
        "x" * 65,
        "k=v",
    ],
)
def test_odd_extra_key_is_dropped(capture, key):
    logger, records = capture
    logger.info("hi", extra={key: 1})
    assert key not in records[0].__dict__


def test_non_str_extra_key_is_dropped(capture):
    logger, records = capture
    logger.info("hi", extra={7: "v"})
    assert 7 not in records[0].__dict__


def test_safe_extra_key_survives(capture):
    logger, records = capture
    logger.info("hi", extra={"uid_count": 3, "acct.name-1": "ok"})
    assert records[0].__dict__["uid_count"] == 3
    assert records[0].__dict__["acct.name-1"] == "ok"


def test_str_subclass_extra_key_is_dropped(capture):
    class K(str):
        __slots__ = ()

        def __str__(self) -> str:
            return "EVIL"

    logger, records = capture
    logger.info("hi", extra={K("ok"): "v"})
    assert not any(type(k) is K for k in records[0].__dict__)


def test_colliding_key_is_refused_by_stdlib(capture):
    logger, _ = capture
    with pytest.raises(KeyError):
        logger.info("hi", extra={"message": "x"})


class Level(IntEnum):
    LOW = 3


class Hostile(IntEnum):
    A = 5

    def __int__(self) -> int:
        return 99

    def __index__(self) -> int:
        return 99

    def __str__(self) -> str:
        return "EVIL"

    def __repr__(self) -> str:
        return "EVIL"

    def __format__(self, spec: str) -> str:
        return "EVIL"

    def __add__(self, other: object) -> int:  # type: ignore[override]
        return 99


def test_intenum_renders_value_for_d_and_s(capture):
    logger, records = capture
    logger.info("%d %s", Level.LOW, Level.LOW)
    assert records[0].getMessage() == "3 3"


def test_hostile_intenum_cannot_choose_text(capture):
    logger, records = capture
    logger.info("%d %s %r", Hostile.A, Hostile.A, Hostile.A)
    assert records[0].getMessage() == "5 5 5"
    assert type(mflog._plain(Hostile.A)) is int


class MyInt(int):
    pass


class MyStr(str):
    pass


def test_plain_int_subclass_and_str_subclass_stay_class_name():
    assert mflog._plain(MyInt(4)) == "MyInt"
    assert mflog._plain(MyStr("x")) == "MyStr"


def test_local_class_name_is_not_a_plain_token():
    class Local(int):
        pass

    assert mflog._plain(Local(4)) == "[object]"


_GIL_MSG = (
    "The global interpreter lock (GIL) has been enabled to load module 'lxml.etree', "
    "which has not declared that it can run safely without the GIL. To override this "
    "behavior and keep the GIL disabled (at your own risk), run with PYTHON_GIL=0 or -Xgil=0."
)


def _emit(message: str, module: str, category: type[Warning] = RuntimeWarning) -> list:
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("default")
        # catch_warnings keeps the filters; replay the installed one on top.
        warnings.filterwarnings("ignore", message=mflog._LXML_GIL_WARNING, category=RuntimeWarning)
        warnings.warn_explicit(message, category, "<frozen importlib>", 1, module=module)
    return seen


@pytest.mark.parametrize("module", ["mailferret.content.html", "importlib._bootstrap", "lxml"])
def test_lxml_gil_warning_suppressed_whatever_the_module(module):
    assert _emit(_GIL_MSG, module) == []


def test_other_warnings_not_suppressed():
    other = _GIL_MSG.replace("lxml.etree", "lxmlXetree")
    assert len(_emit(other, "m")) == 1
    assert len(_emit(_GIL_MSG.replace("lxml.etree", "other.ext"), "m")) == 1
    assert len(_emit("prefix " + _GIL_MSG, "m")) == 1
    assert len(_emit(_GIL_MSG, "m", UserWarning)) == 1


_PROBE = textwrap.dedent(
    """
    import sys, warnings
    class Probe:
        seen = None
        def find_spec(self, name, path=None, target=None):
            if name == "lxml.etree" and Probe.seen is None:
                Probe.seen = any(
                    f[0] == "ignore" and f[1] is not None and "lxml" in f[1].pattern
                    for f in warnings.filters
                )
            return None
    sys.meta_path.insert(0, Probe())
    import mailferret.cli
    print(Probe.seen)
    """
)


def test_filter_installed_before_lxml_on_cli_import():
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-c", _PROBE], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "True"


def _stderr(message: str, category: str = "RuntimeWarning") -> str:
    code = (
        "import warnings, mailferret.cli\n"
        f"warnings.warn_explicit({message!r}, {category}, 'm.py', 1, module='m')\n"
    )
    return subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True
    ).stderr


def test_installed_filter_silences_exact_gil_warning():
    assert _stderr(_GIL_MSG) == ""


def test_installed_filter_leaves_other_warnings():
    assert "RuntimeWarning" in _stderr("something else")
    assert "UserWarning" in _stderr(_GIL_MSG, "UserWarning")
