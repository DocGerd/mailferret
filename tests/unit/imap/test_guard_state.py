"""Guard state at the session boundary (T-08, A§2.2): caps clamp, timeouts, EXPUNGE, literals."""

from __future__ import annotations

import imaplib
from typing import Any

import pytest

from mailferret.imap import (
    CommandCaps,
    LimitBreach,
    LiteralItem,
    ReadOnlyViolation,
    ServerError,
    SessionTimeout,
    guard,
)
from mailferret.limits import CEILINGS, KIB, LINE_OVERHEAD_BYTES, MIB, Limits
from tests.support.imap_fake import FakeImapServer, Literal
from tests.unit.imap import support
from tests.unit.imap.conftest import Opener
from tests.unit.imap.support import arm, make_sink
from tests.unit.imap.test_read_caps import BUDGET_PER_LINE_BYTE, _peak

OK = "{tag} OK done\r\n"
HUGE = 10**12


def _logged_in(server: FakeImapServer, opener: Opener, limits: Limits | None = None) -> Any:
    server.on("EXAMINE", [b"* 3 EXISTS\r\n* OK [UIDVALIDITY 7] ok\r\n", OK])
    session = opener(server, limits)
    session.login("user@example.com", "secret")
    session.examine("INBOX")
    return session


@pytest.mark.parametrize(
    ("named", "field"),
    [
        ("L-01", "max_message_bytes"),
        ("L-02", "max_part_bytes"),
        ("L-05", "max_header_bytes"),
        ("L-08", "max_attachment_bytes"),
    ],
)
def test_arm_caps_clamps_every_cap_to_the_limit_of_its_own_item(named: str, field: str) -> None:
    limits = Limits(max_message_bytes=MIB, max_command_response_bytes=4 * MIB)
    imap = make_sink(limits)
    imap.arm_caps(CommandCaps(literal_cap=HUGE, total=HUGE, limit=named, line_total=HUGE))
    arm(imap)
    caps = imap._mf.caps
    assert caps.literal_cap == getattr(limits, field)
    assert caps.limit == named
    assert caps.total == limits.max_command_response_bytes
    assert caps.line_total == limits.max_response_line_bytes


@pytest.mark.parametrize("name", ["L-99", "l-01", "L-1", "L-01 ", "", None])
@pytest.mark.parametrize("literal_cap", [HUGE, KIB])
def test_a_cap_that_names_no_item_limit_is_held_to_l01(name: str | None, literal_cap: int) -> None:
    limits = Limits(max_message_bytes=MIB)
    imap = make_sink(limits)
    imap.arm_caps(
        CommandCaps(
            literal_cap=literal_cap,
            total=HUGE,
            limit=name,  # type: ignore[arg-type]
            line_total=HUGE,
        )
    )
    arm(imap)
    assert imap._mf.caps.literal_cap == min(literal_cap, MIB)
    assert imap._mf.caps.limit == "L-01"


def test_every_literal_item_is_found_by_its_own_limit_id() -> None:
    assert all(LiteralItem.for_limit(item.limit_id) is item for item in LiteralItem)
    assert LiteralItem.for_limit("L-26") is None


def test_an_honest_part_between_a_lowered_l01_and_l02_is_fetched(
    server: FakeImapServer, opener: Opener
) -> None:
    limits = Limits(max_message_bytes=64 * KIB, max_part_bytes=256 * KIB)
    server.on("UID FETCH", [Literal(128 * KIB, prefix=b"* 1 FETCH (UID 1 BODY[1] "), OK])
    session = _logged_in(server, opener, limits)
    caps = CommandCaps(literal_cap=limits.max_part_bytes, total=HUGE, limit="L-02", line_total=HUGE)
    assert session.fetch([1], ["BODY.PEEK[1]"], caps=caps)
    assert session.usable


def test_arm_caps_never_raises_a_lower_cap_or_renames_its_limit() -> None:
    imap = make_sink()
    imap.arm_caps(CommandCaps(literal_cap=1000, total=5000, limit="L-02", line_total=3000))
    arm(imap)
    assert imap._mf.caps == CommandCaps(literal_cap=1000, total=5000, limit="L-02", line_total=3000)


def test_a_caller_cap_above_l01_breaches_at_l01_and_names_it(
    server: FakeImapServer, opener: Opener
) -> None:
    limits = Limits(max_message_bytes=64 * KIB)
    server.on("UID FETCH", [Literal(128 * KIB, prefix=b"* 1 FETCH (UID 1 BODY[] "), OK])
    session = _logged_in(server, opener, limits)
    caps = CommandCaps(literal_cap=HUGE, total=HUGE, limit="L-01", line_total=HUGE)
    with pytest.raises(LimitBreach) as err:
        session.fetch([1], ["BODY.PEEK[]"], caps=caps)
    assert (err.value.kind, err.value.limit) == ("literal_over_cap", "L-01")


def test_a_caller_total_above_l26_breaches_at_l26(server: FakeImapServer, opener: Opener) -> None:
    limits = Limits(max_command_response_bytes=64 * KIB)
    message = Literal(30 * KIB, prefix=b"* 1 FETCH (UID 1 BODY[] ")
    server.on("UID FETCH", [message, message, message, OK])
    session = _logged_in(server, opener, limits)
    caps = CommandCaps(literal_cap=HUGE, total=HUGE, limit="L-01", line_total=HUGE)
    with pytest.raises(LimitBreach) as err:
        session.fetch([1, 2, 3], ["BODY.PEEK[]"], caps=caps)
    assert (err.value.kind, err.value.limit) == ("response_over_total", "L-26")


def test_a_caller_line_total_above_l32_breaches_at_l32(
    server: FakeImapServer, opener: Opener
) -> None:
    limits = Limits()
    row = b"* 1 FETCH (UID 1 FLAGS ())\r\n"
    rows = 2 * limits.max_response_line_bytes // (len(row) + LINE_OVERHEAD_BYTES)
    server.on("UID FETCH", [row * rows, OK])
    session = _logged_in(server, opener, limits)
    caps = CommandCaps(literal_cap=HUGE, total=HUGE, limit="L-05", line_total=HUGE)
    with pytest.raises(LimitBreach) as err:
        session.fetch([1], ["FLAGS"], caps=caps)
    assert (err.value.kind, err.value.limit) == ("response_over_line_total", "L-32")


def test_a_timeout_inside_imaplibs_command_send_is_a_timeout_not_a_server_error(
    server: FakeImapServer, opener: Opener
) -> None:
    """imaplib wraps a ``send`` failure in ``abort``; the guard remembers what it was."""
    session = _logged_in(server, opener)
    sock = session._imap.sock

    def timed_out(_data: bytes) -> None:
        raise TimeoutError("timed out")

    sock.sendall = timed_out
    with pytest.raises(SessionTimeout) as err:
        session.noop()
    assert not isinstance(err.value, ServerError)
    assert not session.usable
    assert err.value.__context__ is None


def test_a_timeout_flag_does_not_outlive_its_command() -> None:
    imap = make_sink()
    arm(imap)
    imap._lost(TimeoutError())
    assert imap.timed_out
    assert not imap.connection_lost
    arm(imap)
    assert not imap.timed_out


def test_a_send_that_fails_with_a_reset_marks_the_connection_lost_not_timed_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reset(_self: object, _data: bytes) -> None:
        raise ConnectionResetError

    monkeypatch.setattr(support._MemoryIO, "send", reset)
    imap = make_sink()
    tag = arm(imap)
    with pytest.raises(ConnectionResetError):
        imap.send(tag + b" NOOP\r\n")
    assert imap.connection_lost
    assert not imap.timed_out


def _expunges(count: int) -> bytes:
    return b"* 5 EXPUNGE\r\n" * count


def test_an_honest_expunge_burst_far_past_the_line_total_completes(
    server: FakeImapServer, opener: Opener
) -> None:
    limits = Limits()
    lines = 2 * limits.max_response_line_bytes // (len(b"* 5 EXPUNGE\r\n") + LINE_OVERHEAD_BYTES)
    server.on("NOOP", [_expunges(lines), OK])
    session = _logged_in(server, opener, limits)
    session.noop()
    assert session.usable
    assert len(session._imap.untagged_responses["EXPUNGE"]) == lines


def test_the_largest_expunge_burst_under_the_response_total_stays_within_the_memory_budget(
    server: FakeImapServer, opener: Opener
) -> None:
    limits = Limits()
    lines = (limits.max_command_response_bytes - 2 * KIB) // (
        len(b"* 5 EXPUNGE\r\n") + LINE_OVERHEAD_BYTES
    )
    server.on("NOOP", [_expunges(lines), OK])
    session = _logged_in(server, opener, limits)
    peak, failure = _peak(session.noop)
    assert failure is None
    assert len(session._imap.untagged_responses["EXPUNGE"]) == lines
    assert peak <= BUDGET_PER_LINE_BYTE * limits.max_response_line_bytes


def test_an_expunge_flood_still_stops_at_the_response_total(
    server: FakeImapServer, opener: Opener
) -> None:
    limits = Limits(max_command_response_bytes=MIB)
    lines = 2 * MIB // (len(b"* 5 EXPUNGE\r\n") + LINE_OVERHEAD_BYTES)
    server.on("NOOP", [_expunges(lines), OK])
    session = _logged_in(server, opener, limits)
    with pytest.raises(LimitBreach) as err:
        session.noop()
    assert (err.value.kind, err.value.limit) == ("response_over_total", "L-26")
    assert not session.usable


@pytest.mark.parametrize(
    "shape",
    [b"* 5 EXPUNGE x\r\n", b"* 05 EXPUNGE\r\n", b"* 0 EXPUNGE\r\n"],
)
def test_only_the_exact_expunge_line_is_exempt_from_the_line_total(
    server: FakeImapServer, opener: Opener, shape: bytes
) -> None:
    limits = Limits()
    lines = 2 * limits.max_response_line_bytes // (len(shape) + LINE_OVERHEAD_BYTES)
    server.on("NOOP", [shape * lines, OK])
    session = _logged_in(server, opener, limits)
    with pytest.raises(LimitBreach) as err:
        session.noop()
    assert (err.value.kind, err.value.limit) == ("response_over_line_total", "L-32")


DIGITS = guard._MAX_LITERAL_DIGITS


def test_the_digit_limit_is_the_length_of_the_largest_literal_ceiling() -> None:
    keys = [str(item.value[1]) for item in LiteralItem]
    assert len(str(max(CEILINGS[key] for key in keys))) == DIGITS


@pytest.mark.parametrize(
    "digits",
    [b"1" + b"0" * DIGITS, b"9" * 20, b"0" * 5 + b"1" + b"0" * DIGITS],
)
def test_a_literal_announced_with_too_many_digits_is_a_breach_not_a_bypass(
    digits: bytes,
) -> None:
    imap = make_sink(incoming=[b"* 1 FETCH (BODY[] {" + digits + b"}\r\n"])
    arm(imap)
    with pytest.raises(LimitBreach) as err:
        imap.readline()
    assert err.value.kind == "literal_over_cap"
    assert imap.discarded


def test_the_largest_honest_announcement_passes_the_digit_check() -> None:
    largest = max(CEILINGS[str(item.value[1])] for item in LiteralItem)
    imap = make_sink(incoming=[b"* 1 FETCH (BODY[] {%d}\r\n" % largest])
    arm(imap)
    imap.readline()
    assert imap._mf.pending_literal == largest


def test_a_literal_with_leading_zeros_is_read_as_the_number_it_says() -> None:
    imap = make_sink(incoming=[b"* 1 FETCH (BODY[] {" + b"0" * (DIGITS - 1) + b"3}\r\n", b"abc"])
    arm(imap)
    imap.readline()
    assert imap._mf.pending_literal == 3
    assert imap.read(3) == b"abc"


@pytest.mark.parametrize("zeros", [DIGITS, 4300, 4301, 5000])
def test_a_padded_literal_announcement_past_the_digit_limit_is_a_breach(zeros: int) -> None:
    imap = make_sink(incoming=[b"* 1 FETCH (BODY[] {" + b"0" * zeros + b"1}\r\n"])
    arm(imap)
    with pytest.raises(LimitBreach) as err:
        imap.readline()
    assert err.value.kind == "literal_over_cap"
    assert imap.discarded


def test_a_padded_literal_announcement_is_a_limit_breach_not_a_server_error(
    server: FakeImapServer, opener: Opener
) -> None:
    """imaplib's ``int()`` of the raw digits raises past the interpreter's conversion limit."""
    announced = b"* 1 FETCH (UID 1 BODY[] {" + b"0" * 5000 + b"1}\r\nx)\r\n"
    server.on("UID FETCH", [announced, OK])
    session = _logged_in(server, opener)
    caps = CommandCaps(literal_cap=KIB, total=HUGE, limit="L-02", line_total=HUGE)
    with pytest.raises(LimitBreach) as err:
        session.fetch([1], ["BODY.PEEK[1]"], caps=caps)
    assert (err.value.code, err.value.kind, err.value.limit) == (
        "limit_exceeded",
        "literal_over_cap",
        "L-02",
    )
    assert not session.usable


@pytest.mark.parametrize(
    "after_blank",
    ["{tag} NO x\r\njunk\r\n", "+ go\r\n{tag} OK done\r\n", "* 2 EXISTS\r\n{tag} OK done\r\n"],
)
def test_a_blank_line_after_a_literal_inside_an_open_response_discards_the_session(
    server: FakeImapServer, opener: Opener, after_blank: str
) -> None:
    server.on("UID FETCH", ["* 1 FETCH (UID 1 BODY[] {3}\r\nabc\r\n\r\n" + after_blank])
    session = _logged_in(server, opener)
    caps = CommandCaps(literal_cap=KIB, total=HUGE, limit="L-02", line_total=HUGE)
    with pytest.raises(ServerError) as err:
        session.fetch([1], ["BODY.PEEK[1]"], caps=caps)
    assert not err.value.session_usable
    assert not session.usable
    commands = len(server.commands)
    with pytest.raises(ReadOnlyViolation) as again:
        session.noop()
    assert again.value.reason == "session_discarded"
    assert len(server.commands) == commands


def test_a_blank_line_after_a_balanced_literal_ends_the_response(
    server: FakeImapServer, opener: Opener
) -> None:
    server.on("LIST", ['* LIST () "/" {3}\r\nabc\r\n', OK])
    session = _logged_in(server, opener)
    assert [name for *_, name in session.list_folders()] == ["abc"]
    assert session.usable


_Step = tuple[str, bytes]


def _chain(*steps: _Step) -> Any:
    """Read a response step by step: ``("line", text)`` through readline, ``("lit", data)`` read."""
    imap = make_sink(
        incoming=[text + b"\r\n" if kind == "line" else text for kind, text in steps],
    )
    arm(imap)
    for kind, text in steps[:-1]:
        if kind == "line":
            imap.readline()
        else:
            assert imap.read(len(text)) == text
    return imap


_BLANK: _Step = ("line", b"")


@pytest.mark.parametrize(
    "steps",
    [
        pytest.param(
            [
                ("line", b"* 1 FETCH (BODY[1] {3}"),
                ("lit", b"abc"),
                ("line", b" BODY[2] {2}"),
                ("lit", b"de"),
                _BLANK,
            ],
            id="chain-stays-open",
        ),
        pytest.param(
            [
                ("line", b"* 1 FETCH (A {3}"),
                ("lit", b"abc"),
                ("line", b") (B {2}"),
                ("lit", b"de"),
                _BLANK,
            ],
            id="trailer-closes-and-reopens",
        ),
        pytest.param(
            [
                ("line", b"* LIST () {3}"),
                ("lit", b"abc"),
                ("line", b" (\\Marked {2}"),
                ("lit", b"de"),
                _BLANK,
            ],
            id="trailer-opens",
        ),
    ],
)
def test_a_blank_line_after_a_chained_literal_in_an_open_response_discards_the_session(
    steps: list[_Step],
) -> None:
    imap = _chain(*steps)
    with pytest.raises(imaplib.IMAP4.abort):
        imap.readline()
    assert imap.discarded


@pytest.mark.parametrize(
    "steps",
    [
        pytest.param(
            [
                ("line", b"* LIST () {3}"),
                ("lit", b"abc"),
                ("line", b" () {2}"),
                ("lit", b"de"),
                _BLANK,
            ],
            id="balanced-chain",
        ),
        pytest.param(
            [
                ("line", b"* 1 FETCH (A {3}"),
                ("lit", b"abc"),
                ("line", b") B {2}"),
                ("lit", b"de"),
                _BLANK,
            ],
            id="trailer-closes-the-response",
        ),
        pytest.param(
            [
                ("line", b"* LIST () {3}"),
                ("lit", b"abc"),
                ("line", b' "(" {2}'),
                ("lit", b"de"),
                _BLANK,
            ],
            id="quoted-paren-is-not-counted",
        ),
    ],
)
def test_a_blank_line_after_a_balanced_chained_literal_ends_the_response(
    steps: list[_Step],
) -> None:
    imap = _chain(*steps)
    assert imap.readline() == b"\r\n"
    assert not imap.discarded


def test_a_discarded_session_still_refuses_a_new_tag() -> None:
    imap = make_sink()
    imap.discard()
    with pytest.raises(ReadOnlyViolation):
        imap._new_tag()
