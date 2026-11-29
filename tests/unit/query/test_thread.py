"""``get_thread``, header branch: hostile ids, caps and the read-only wire (T-05, T-08, T-09)."""

from __future__ import annotations

import tracemalloc
from typing import Any

import pytest

from mailferret.imap import LimitBreach
from mailferret.limits import Limits
from mailferret.query import Deadline, QueryError, get_thread
from tests.support.imap_fake import FakeImapServer
from tests.unit.query.conftest import Opener
from tests.unit.query.message_box import Stored
from tests.unit.query.thread_box import (
    CHAIN,
    A,
    B,
    C,
    Run,
    assert_read_only,
    build_thread_box,
    kinds,
    mail,
    parents,
    uids,
)


def test_the_header_branch_links_the_chain_and_drops_the_unrelated(
    server: FakeImapServer, run_headers: Run
) -> None:
    box = build_thread_box(*CHAIN)
    got = run_headers(box)
    assert got.method == "headers"
    assert uids(got) == [1, 2, 3]
    assert parents(got) == {1: None, 2: 1, 3: 2}
    assert got.total == 4 and not got.truncated and got.notes == ()
    assert got.folder.uidvalidity == box.uidvalidity
    first = got.messages[0]
    assert first.subject == "Topic" and first.sender == ("Alice <alice@example.com>",)
    assert first.message_id == A and first.readable
    assert_read_only(server, box)


@pytest.mark.parametrize("anchor", [1, 2, 3])
def test_any_message_of_the_thread_gives_the_same_thread(run_headers: Run, anchor: int) -> None:
    assert uids(run_headers(build_thread_box(*CHAIN), anchor)) == [1, 2, 3]


def test_ids_go_to_the_server_as_literals_with_a_uid_window(
    server: FakeImapServer, run_headers: Run
) -> None:
    box = build_thread_box(*CHAIN)
    run_headers(box)
    assert box.searches and all(" UID 1:" in line for line in box.searches)
    assert f"<literal 15>{A}" in server.wire and f"<literal 15>{B}" in server.wire
    assert all(line.count("HEADER") == 9 for line in box.searches)


def test_a_message_without_any_id_is_a_thread_of_one_and_searches_nothing(run_headers: Run) -> None:
    box = build_thread_box(mail(1), mail(2, B, refs=A))
    got = run_headers(box, 1)
    assert uids(got) == [1] and got.total == 1
    assert box.searches == []


def test_a_reply_is_found_from_a_message_that_has_no_references(run_headers: Run) -> None:
    box = build_thread_box(mail(1, A), mail(2, B, reply=A), mail(3, C, refs=B))
    got = run_headers(box, 1)
    assert uids(got) == [1, 2, 3]
    assert parents(got) == {1: None, 2: 1, 3: 2}


def test_a_reference_loop_links_once_and_gives_no_parent_cycle(run_headers: Run) -> None:
    box = build_thread_box(mail(1, A, refs=B), mail(2, B, refs=A), mail(3, C, refs=f"{C} {A}"))
    got = run_headers(box, 3)
    assert uids(got) == [1, 2, 3]
    found = parents(got)
    assert found[1] is None and found[2] == 1 and found[3] == 1
    assert all(parent is None or parent < uid for uid, parent in found.items())


def test_a_message_that_names_itself_is_its_own_root(run_headers: Run) -> None:
    got = run_headers(build_thread_box(mail(1, A, refs=A, reply=A)), 1)
    assert uids(got) == [1] and parents(got) == {1: None}


def test_two_messages_claiming_one_id_do_not_loop_or_duplicate(run_headers: Run) -> None:
    box = build_thread_box(mail(1, A), mail(2, A), mail(3, B, refs=A, reply=A))
    got = run_headers(box, 3)
    assert uids(got) == [1, 2, 3]
    assert parents(got)[3] == 1


def test_ids_compare_without_regard_to_case(run_headers: Run) -> None:
    box = build_thread_box(mail(1, "<AbC@Example.com>"), mail(2, B, refs="<abc@example.COM>"))
    assert uids(run_headers(box, 2)) == [1, 2]


@pytest.mark.parametrize(
    "bad",
    [
        '<a"b@example.com>',
        "<a)b@example.com>",
        "<a{9}b@example.com>",
        "<a\\b@example.com>",
        "<a,b@example.com>",
        "<>",
        "<" + "x" * 300 + "@example.com>",
        "<mä@example.com>",
    ],
)
def test_an_id_outside_the_strict_shape_is_never_sent_or_linked(
    server: FakeImapServer, run_headers: Run, bad: str
) -> None:
    box = build_thread_box(mail(1, A, refs=f"{bad} {B}"), mail(2, B))
    got = run_headers(box, 1)
    assert uids(got) == [1, 2]
    assert got.truncated
    assert "malformed" in kinds(got) or any(n.limit == "L-23" for n in got.notes)
    assert bad not in "\n".join(server.wire)


def test_a_hostile_anchor_id_sends_no_search_at_all(
    server: FakeImapServer, run_headers: Run
) -> None:
    box = build_thread_box(mail(1, '<x"\r\nUID STORE 1 +FLAGS (\\Seen)@example.com>'))
    got = run_headers(box, 1)
    assert uids(got) == [1] and box.searches == []
    assert "STORE" not in "\n".join(server.wire)


def test_a_cap_on_candidates_sets_truncated_and_names_l15(run_headers: Run) -> None:
    box = build_thread_box(
        mail(1, A), *[mail(u, f"<m{u}@example.com>", refs=A) for u in range(2, 40)]
    )
    got = run_headers(box, 1, Limits(max_candidates=10))
    assert got.truncated and any(n.limit == "L-15" for n in got.notes)
    assert got.total <= 11 and 1 in uids(got)


def test_the_thread_is_cut_at_l16_and_names_it(run_headers: Run) -> None:
    box = build_thread_box(
        mail(1, A), *[mail(u, f"<m{u}@example.com>", refs=A) for u in range(2, 131)]
    )
    got = run_headers(box, 70)
    assert len(got.messages) <= Limits().max_thread_messages and 70 in uids(got)
    assert got.truncated and got.total == 130
    assert any(n.kind == "limit_exceeded" and n.limit == "L-16" for n in got.notes)


def test_a_lowered_l16_is_honoured(run_headers: Run) -> None:
    box = build_thread_box(
        mail(1, A), *[mail(u, f"<m{u}@example.com>", refs=A) for u in range(2, 9)]
    )
    got = run_headers(box, 1, Limits(max_thread_messages=3))
    assert len(got.messages) == 3 and got.truncated


def test_windows_keep_every_search_line_under_l20(run_headers: Run) -> None:
    limits = Limits(max_line_bytes=4096)
    box = build_thread_box(mail(5, A), mail(900, B, refs=A), mail(2300, C, refs=A))
    got = run_headers(box, 900, limits)
    assert uids(got) == [5, 900, 2300]
    assert len(box.searches) > 1
    assert max(box.search_lines) <= limits.max_line_bytes


def test_an_expired_deadline_cuts_the_scan_and_says_so(run_headers: Run) -> None:
    box = build_thread_box(*CHAIN)
    got = run_headers(box, 3, deadline=Deadline(0.0))
    assert got.truncated and 3 in uids(got)
    assert box.searches == []


def test_a_candidate_the_server_will_not_show_is_noted_and_truncates(run_headers: Run) -> None:
    box = build_thread_box(mail(1, A), mail(3, C, refs=A))
    box.messages[2] = box.messages[1]
    got = run_headers(box, 1)
    assert got.truncated
    assert any(n.kind == "unreadable" and n.uid == 2 for n in got.notes)
    assert uids(got) == [1, 3]


def test_a_header_block_over_l05_aborts_without_being_read(
    server: FakeImapServer, opener: Opener
) -> None:
    limits = Limits(max_header_bytes=1024)
    big = mail(2, B, refs=A)
    big.header = b"Subject: " + b"a" * 100_000 + b"\r\n" + big.header
    box = build_thread_box(mail(1, A), big)
    box.install(server)
    with pytest.raises(LimitBreach):
        get_thread(opener(server, limits), "INBOX", 1, box.uidvalidity, limits)


def test_a_huge_references_header_is_scanned_within_the_limits(run_headers: Run) -> None:
    refs = " ".join(f"<r{i}@example.com>" for i in range(5000))
    box = build_thread_box(mail(1, A, refs=refs), mail(2, B, refs=A))
    got = run_headers(box, 1, Limits(max_header_values=4))
    assert uids(got) == [1, 2]


def test_a_missing_message_is_not_found(server: FakeImapServer, opener: Opener) -> None:
    box = build_thread_box(mail(1, A))
    box.install(server)
    with pytest.raises(QueryError) as caught:
        get_thread(opener(server), "INBOX", 9, box.uidvalidity)
    assert caught.value.code == "not_found"


def test_a_changed_uidvalidity_is_refused_before_any_search(
    server: FakeImapServer, opener: Opener
) -> None:
    box = build_thread_box(mail(1, A), uidvalidity=7)
    box.install(server)
    with pytest.raises(QueryError) as caught:
        get_thread(opener(server), "INBOX", 1, 8)
    assert caught.value.code == "invalid_input"
    assert box.searches == [] and box.fetch_lines == []


@pytest.mark.parametrize(("uid", "validity"), [(0, 7), (-1, 7), (2**32, 7), (1, 0), (True, 7)])
def test_bad_inputs_are_refused_before_any_command(
    server: FakeImapServer, opener: Opener, uid: Any, validity: Any
) -> None:
    box = build_thread_box(mail(1, A))
    box.install(server)
    session = opener(server)
    before = len(server.commands)
    with pytest.raises(QueryError) as caught:
        get_thread(session, "INBOX", uid, validity)
    assert caught.value.code == "invalid_input"
    assert len(server.commands) == before


def test_an_unknown_folder_is_not_found(server: FakeImapServer, opener: Opener) -> None:
    build_thread_box(mail(1, A)).install(server)
    with pytest.raises(QueryError) as caught:
        get_thread(opener(server), "Nope", 1, 7)
    assert caught.value.code == "not_found"


def test_headers_of_every_message_at_l05_stay_within_a_memory_budget(run_headers: Run) -> None:
    refs = " ".join(f"<r{i}@example.com>" for i in range(8000))[: Limits().max_header_bytes - 1000]
    messages = [mail(u, f"<m{u}@example.com>", refs=f"{A} {refs}") for u in range(2, 40)]
    box = build_thread_box(mail(1, A), *messages)
    tracemalloc.start()
    try:
        got = run_headers(box, 1)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 64 * 1024 * 1024
    assert len(got.messages) == 39


def _with_header(stored: Stored, extra: bytes) -> Stored:
    stored.header = extra + stored.header
    return stored


def test_an_id_over_l23_on_a_message_other_than_the_anchor_is_noted_and_truncates(
    run_headers: Run,
) -> None:
    long = "<" + "x" * 300 + "@example.com>"
    box = build_thread_box(mail(1, A), mail(2, long, refs=A), mail(3, C, refs=long))
    got = run_headers(box, 1)
    assert uids(got) == [1, 2] and got.truncated
    assert any(n.kind == "limit_exceeded" and n.limit == "L-23" for n in got.notes)


def test_an_id_of_a_bad_shape_on_another_message_is_noted_and_truncates(run_headers: Run) -> None:
    box = build_thread_box(mail(1, A), mail(2, B, refs=A), mail(3, C, refs='<q"r@example.com>'))
    got = run_headers(box, 1)
    assert uids(got) == [1, 2] and got.truncated and "malformed" in kinds(got)


def test_header_values_past_l30_are_noted_and_truncate(run_headers: Run) -> None:
    lines = "".join(f"References: <v{i}@example.com>\r\n" for i in range(20)).encode()
    box = build_thread_box(mail(1, A), _with_header(mail(2, B, refs=A), lines))
    got = run_headers(box, 1, Limits(max_header_values=16))
    assert got.truncated
    assert any(n.kind == "limit_exceeded" and n.limit == "L-30" for n in got.notes)
