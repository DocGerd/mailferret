"""FETCH_LINE_ALLOWANCE_BYTES against an ENVELOPE whose strings are all literals (A§2.2, L-32).

GreenMail quotes its strings, so this case is scripted: every address name and the subject is a
``{n}`` literal, which splits the response into one more charged line each.
"""

from __future__ import annotations

from mailferret.imap import fetch_caps
from mailferret.limits import FETCH_LINE_ALLOWANCE_BYTES, Limits
from tests.support.imap_fake import FakeImapServer
from tests.unit.query.conftest import Opener

RECIPIENTS = 100
NAME = "Jörg Müller".encode()
EXAMINED = "* 1 EXISTS\r\n* OK [UIDVALIDITY 7] ok\r\n{tag} OK done\r\n"


def _literal(data: bytes) -> bytes:
    return b"{%d}\r\n" % len(data) + data


def _address(index: int) -> bytes:
    return b"(" + _literal(NAME) + b' NIL "user%d" "example.com")' % index


def _people(count: int) -> bytes:
    return b"(" + b"".join(_address(i) for i in range(count)) + b")"


def _envelope(sender: int, recipients: int) -> bytes:
    return (
        b'* 1 FETCH (UID 1 ENVELOPE ("Mon, 1 Jan 2024 10:00:00 +0000" '
        + _literal("Grüße aus München".encode())
        + b" "
        + _people(sender)
        + b" NIL NIL "
        + _people(recipients)
        + b' NIL NIL NIL "<id@example.com>"))\r\n'
    )


def _charged(server: FakeImapServer, opener: Opener, sender: int, recipients: int) -> int:
    server.on("EXAMINE", [EXAMINED])
    server.on("UID FETCH", lambda cmd: [_envelope(sender, recipients), "{tag} OK done\r\n"])
    session = opener(server)
    session.examine("INBOX")
    session.fetch([1], ["ENVELOPE"], caps=fetch_caps(Limits(), None, 1))
    return int(session._imap._mf.line_budget)


def test_an_envelope_of_literal_names_fits_the_allowance_with_a_margin(
    server: FakeImapServer, opener: Opener
) -> None:
    charged = _charged(server, opener, 1, RECIPIENTS)
    print(f"envelope with {RECIPIENTS + 1} literal names charged {charged} bytes")
    assert charged * 1.1 <= FETCH_LINE_ALLOWANCE_BYTES


def test_twice_as_many_literal_names_still_fit_and_more_ride_on_the_l20_term(
    server: FakeImapServer, opener: Opener
) -> None:
    charged = _charged(server, opener, 1, 2 * RECIPIENTS)
    print(f"envelope with {2 * RECIPIENTS + 1} literal names charged {charged} bytes")
    assert charged <= FETCH_LINE_ALLOWANCE_BYTES
