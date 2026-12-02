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
    D,
    Run,
    assert_read_only,
    build_thread_box,
    deadline_after,
    kinds,
    mail,
    parents,
    uids,
)


def test_the_header_branch_links_the_chain_and_leaves_out_the_unrelated(
    server: FakeImapServer, run_headers: Run
) -> None:
    box = build_thread_box(*CHAIN)
    got = run_headers(box)
    assert got.method == "headers"
    assert uids(got) == [1, 2, 3]
    assert parents(got) == {1: None, 2: 1, 3: 2}
    assert got.candidates == 3 and not got.truncated and got.notes == ()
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
    assert uids(got) == [1] and got.candidates == 1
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
    assert got.candidates <= 11 and 1 in uids(got)


def test_the_thread_is_cut_at_l16_and_names_it(run_headers: Run) -> None:
    box = build_thread_box(
        mail(1, A), *[mail(u, f"<m{u}@example.com>", refs=A) for u in range(2, 131)]
    )
    got = run_headers(box, 70)
    assert len(got.messages) <= Limits().max_thread_messages and 70 in uids(got)
    assert got.truncated and got.candidates == 130
    assert any(n.kind == "limit_exceeded" and n.limit == "L-16" for n in got.notes)


def test_l77_a_search_names_at_most_three_ids(run_headers: Run) -> None:
    ids = [f"<r{n}@example.com>" for n in range(8)]
    box = build_thread_box(mail(1, A, refs=" ".join(ids)))
    run_headers(box, 1)
    counts = [line.count("HEADER") for line in box.searches]
    assert len(counts) >= 3 and max(counts) == 3 * 3


def test_a_lowered_l16_is_honoured(run_headers: Run) -> None:
    box = build_thread_box(
        mail(1, A), *[mail(u, f"<m{u}@example.com>", refs=A) for u in range(2, 9)]
    )
    got = run_headers(box, 1, Limits(max_thread_messages=3))
    assert len(got.messages) == 3 and got.truncated


def test_windows_keep_every_search_line_under_l20(run_headers: Run) -> None:
    limits = Limits(max_line_bytes=4096)
    box = build_thread_box(mail(5, A), mail(400, B, refs=A), mail(900, C, refs=A))
    got = run_headers(box, 400, limits)
    assert uids(got) == [5, 400, 900]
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
    got = run_headers(box, 1, Limits(max_header_values=4, max_thread_ids=9))
    assert uids(got) == [1, 2]
    assert got.truncated and any(n.limit == "L-37" for n in got.notes)


def _asked(server: FakeImapServer) -> list[str]:
    return [w.split(">", 1)[1].lower() for w in server.wire if w.startswith("<literal ")]


@pytest.mark.parametrize("anchor", [1, 3])
def test_junk_ids_do_not_hide_a_real_reply_and_the_cap_is_named(
    server: FakeImapServer, run_headers: Run, anchor: int
) -> None:
    junk = " ".join(f"<x{i}@example.com>" for i in range(2000))
    limits = Limits(max_header_values=4, max_thread_ids=12)
    box = build_thread_box(
        mail(1, A),
        mail(2, "<hostile@example.com>", refs=f"{A} {junk}"),
        mail(3, B, reply=A),
        mail(4, C, reply=B),
    )
    got = run_headers(box, anchor, limits)
    assert uids(got) == [1, 2, 3, 4]
    assert got.truncated
    assert any(n.kind == "limit_exceeded" and n.limit == "L-37" for n in got.notes)
    assert len(set(_asked(server))) <= limits.max_thread_ids


def test_own_parent_and_root_ids_are_asked_before_any_other_id(
    server: FakeImapServer, run_headers: Run
) -> None:
    junk = " ".join(f"<x{i}@example.com>" for i in range(30))
    box = build_thread_box(mail(1, A, refs=f"<root@example.com> {junk} {B}", reply=B))
    got = run_headers(box, 1, Limits(max_thread_ids=3))
    assert set(_asked(server)) == {A.lower(), B.lower(), "<root@example.com>"}
    assert got.truncated and any(n.limit == "L-37" for n in got.notes)


def test_a_lowered_l37_is_honoured_and_a_thread_within_it_is_whole(run_headers: Run) -> None:
    box = build_thread_box(*_reply_chain(3))
    assert not run_headers(box, 1, Limits(max_thread_ids=3)).truncated
    got = run_headers(box, 1, Limits(max_thread_ids=1))
    assert got.truncated and any(n.limit == "L-37" for n in got.notes)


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
        got = run_headers(box, 1, deadline=deadline_after(6))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 64 * 1024 * 1024
    assert len(got.messages) == 39


def test_distinct_ids_on_every_message_stay_within_a_memory_budget(run_headers: Run) -> None:
    def refs(u: int) -> str:
        tokens = (f"<{u}x{i}@example.com>" for i in range(40_000))
        return " ".join(tokens)[: Limits().max_header_bytes - 1000]

    box = build_thread_box(
        mail(1, A), *[mail(u, f"<m{u}@example.com>", refs=f"{A} {refs(u)}") for u in range(2, 21)]
    )
    tracemalloc.start()
    try:
        got = run_headers(box, 1, Limits(max_thread_ids=12))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 24 * 1024 * 1024
    assert got.truncated and any(n.limit == "L-37" for n in got.notes)
    assert len(got.messages) == 20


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
    box = build_thread_box(
        mail(1, A), mail(2, B, refs=A), mail(3, C, refs='<q"r@example.com>', reply=A)
    )
    got = run_headers(box, 1)
    assert uids(got) == [1, 2, 3] and got.truncated and "malformed" in kinds(got)


def test_header_values_past_l30_are_noted_and_truncate(run_headers: Run) -> None:
    lines = "".join(f"References: <v{i}@example.com>\r\n" for i in range(20)).encode()
    box = build_thread_box(mail(1, A), _with_header(mail(2, B, refs=A), lines))
    got = run_headers(box, 1, Limits(max_header_values=16))
    assert uids(got) == [1] and got.candidates == 2
    assert got.truncated
    assert any(n.kind == "limit_exceeded" and n.limit == "L-30" for n in got.notes)


def _ids(n: int) -> list[str]:
    return [f"<m{i}@example.com>" for i in range(1, n + 1)]


def _reply_chain(n: int) -> list[Stored]:
    ids = _ids(n)
    return [mail(i + 1, ids[i], reply=ids[i - 1] if i else None) for i in range(n)]


@pytest.mark.parametrize("anchor", [1, 3, 5])
def test_a_chain_of_in_reply_to_only_is_whole_from_an_end_or_the_middle(
    run_headers: Run, anchor: int
) -> None:
    got = run_headers(build_thread_box(*_reply_chain(5)), anchor)
    assert uids(got) == [1, 2, 3, 4, 5] and not got.truncated and got.notes == ()
    assert parents(got) == {1: None, 2: 1, 3: 2, 4: 3, 5: 4}


@pytest.mark.parametrize("anchor", [1, 3])
def test_references_trimmed_to_the_parent_are_whole_from_an_end_or_the_middle(
    run_headers: Run, anchor: int
) -> None:
    ids = _ids(5)
    box = build_thread_box(*[mail(i + 1, ids[i], refs=ids[i - 1] if i else None) for i in range(5)])
    got = run_headers(box, anchor)
    assert uids(got) == [1, 2, 3, 4, 5] and not got.truncated


@pytest.mark.parametrize("anchor", [2, 4])
def test_a_message_naming_only_a_middle_id_is_found_from_either_side(
    run_headers: Run, anchor: int
) -> None:
    gone1, gone2 = "<gone1@example.com>", "<gone2@example.com>"
    box = build_thread_box(
        mail(2, B), mail(4, D, refs=f"{gone1} {B} {gone2}", reply=gone2), mail(5, C, refs=gone1)
    )
    got = run_headers(box, anchor)
    assert uids(got) == [2, 4, 5] and not got.truncated


def test_each_id_is_asked_for_once(server: FakeImapServer, run_headers: Run) -> None:
    run_headers(build_thread_box(*_reply_chain(5)), 3)
    asked = [w for w in server.wire if w.startswith("<literal ")]
    assert len(asked) == len(set(asked)) * 3 and len(asked) == 5 * 3


def test_the_server_branch_discovers_the_same_candidates(run_thread: Run) -> None:
    box = build_thread_box(*_reply_chain(4))
    box.answer = ["* THREAD (1 (2 (3 (4))))\r\n", "{tag} OK done\r\n"]
    got = run_thread(box, 1)
    assert got.method == "thread" and uids(got) == [1, 2, 3, 4] and not got.truncated
    assert box.threads[0].endswith("UID 1,2,3,4")


def test_l16_bounds_the_messages_read_over_all_rounds(run_headers: Run) -> None:
    box = build_thread_box(*_reply_chain(7))
    got = run_headers(box, 1, Limits(max_thread_messages=4))
    assert len(got.messages) <= 4 and got.truncated
    assert any(n.kind == "limit_exceeded" and n.limit == "L-16" for n in got.notes)
    read = {
        int(u)
        for line in box.fetch_lines
        for u in line.split(" UID FETCH ")[1].split(" ")[0].split(",")
    }
    assert len(read) <= 4


def test_l15_bounds_the_candidates_over_all_rounds(run_headers: Run) -> None:
    got = run_headers(build_thread_box(*_reply_chain(6)), 1, Limits(max_candidates=3))
    assert got.truncated and got.candidates <= 3
    assert any(n.limit == "L-15" for n in got.notes)


def test_a_deadline_in_a_later_round_keeps_what_was_found_and_says_so(run_headers: Run) -> None:
    got = run_headers(build_thread_box(*_reply_chain(7)), 1, deadline=deadline_after(3))
    assert got.truncated and 1 in uids(got) and 1 < len(got.messages) < 7


def test_an_id_left_unasked_is_never_reported_as_a_whole_thread(run_headers: Run) -> None:
    box = build_thread_box(*_reply_chain(5))
    for deadline in (deadline_after(n) for n in (2, 5)):
        got = run_headers(box, 3, deadline=deadline)
        assert got.truncated or uids(got) == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("anchor", [2, 3, 4])
def test_a_thread_without_its_root_is_one_thread_from_every_anchor(
    run_headers: Run, anchor: int
) -> None:
    gone = "<gone@example.com>"
    box = build_thread_box(mail(2, B, refs=gone), mail(3, C, refs=gone), mail(4, D, reply=C))
    got = run_headers(box, anchor)
    assert uids(got) == [2, 3, 4] and not got.truncated
    assert parents(got) == {2: None, 3: None, 4: 3}
