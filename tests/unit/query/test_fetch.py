"""Batch sizing (L-25) and the FETCH answer as untrusted data (T-08)."""

from __future__ import annotations

import pytest

from mailferret.limits import Limits
from mailferret.query import batch_size, fetch_batched
from tests.support.imap_fake import FakeImapServer
from tests.unit.query.conftest import Opener
from tests.unit.query.mailbox import FakeMailbox, Msg


def _opened(server: FakeImapServer, uids: range) -> FakeMailbox:
    box = FakeMailbox({u: Msg(u) for u in uids})
    box.install(server)
    return box


@pytest.mark.parametrize("cap", [1, 3, 4])
def test_fetch_batch_size_bounds_each_command(
    server: FakeImapServer, opener: Opener, cap: int
) -> None:
    """L-25: a lowered key splits the UIDs into batches of at most that many."""
    limits = Limits(fetch_batch_size=cap)
    box = _opened(server, range(1, 11))
    session = opener(server, limits)
    session.examine("INBOX")
    assert batch_size(limits, None) == cap
    got = fetch_batched(session, list(range(1, 11)), ["FLAGS"], None, limits)
    assert sorted(got.data) == list(range(1, 11))
    assert box.fetches == [list(range(s, min(s + cap, 11))) for s in range(1, 11, cap)]


class _Answering:
    """A session whose FETCH answer holds more than was asked for."""

    def fetch(self, messages: object, data: object, *, caps: object) -> dict[object, object]:
        return {
            True: {b"FLAGS": ()},
            99: {b"FLAGS": ()},
            "2": {b"FLAGS": ()},
            2: "not a dict",
        }


def test_a_session_answer_is_filtered_to_the_asked_uids_and_dicts() -> None:
    got = fetch_batched(_Answering(), [1, 2], ["FLAGS"], None, Limits())  # type: ignore[arg-type]
    assert got.data == {}
