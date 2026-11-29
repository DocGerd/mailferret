"""``get_thread`` with ``THREAD=REFERENCES``: the server's grouping, and what it cannot be trusted
with (T-05, T-08)."""

from __future__ import annotations

from typing import Any

import pytest

from mailferret.limits import Limits
from mailferret.query.thread import flatten
from tests.support.imap_fake import FakeImapServer
from tests.unit.query.thread_box import (
    CHAIN,
    A,
    B,
    C,
    D,
    Run,
    assert_read_only,
    build_thread_box,
    kinds,
    mail,
    parents,
    uids,
)

OK = "{tag} OK done\r\n"


def test_the_server_thread_groups_and_gives_the_parents(
    server_thread: FakeImapServer, run_thread: Run
) -> None:
    box = build_thread_box(*CHAIN)
    box.answer = ["* THREAD (1 2 3)\r\n", OK]
    got = run_thread(box)
    assert got.method == "thread"
    assert uids(got) == [1, 2, 3] and parents(got) == {1: None, 2: 1, 3: 2}
    assert box.threads[0].split(" ", 1)[1] == "UID THREAD REFERENCES UTF-8 UID 1,2,3"
    assert_read_only(server_thread, box)


def test_nested_threads_take_the_enclosing_chain_as_parent(run_thread: Run) -> None:
    box = build_thread_box(mail(1, A), mail(2, B, refs=A), mail(3, C, refs=A), mail(4, D, refs=A))
    box.answer = ["* THREAD (1 (2)(3 4))\r\n", OK]
    got = run_thread(box, 4)
    assert parents(got) == {1: None, 2: 1, 3: 1, 4: 3}


@pytest.mark.parametrize(
    "answer",
    [
        [OK],
        ["* THREAD\r\n", OK],
        ["* THREAD (2 4)\r\n", OK],
        ["* THREAD (1 2 3 99)\r\n", OK],
        ["* THREAD (1 2 3)(3 4)\r\n", OK],
        ["* THREAD (1 1 2 3)\r\n", OK],
        ["* THREAD (1 (2 (3\r\n", OK],
        ["* THREAD (1 2 3)\r\n", "{tag} NO no\r\n"],
        ["* THREAD (1 2 3)\r\n", "{tag} BAD no\r\n"],
        ["* THREAD (() () ())\r\n", OK],
    ],
)
def test_an_unusable_answer_falls_back_to_the_headers_and_says_so(
    run_thread: Run, answer: list[str]
) -> None:
    box = build_thread_box(*CHAIN)
    box.answer = answer
    got = run_thread(box)
    assert got.method == "headers" and uids(got) == [1, 2, 3]
    assert "thread_fallback" in kinds(got)


def test_a_thread_of_one_candidate_sends_no_thread_command(run_thread: Run) -> None:
    box = build_thread_box(mail(1, A), mail(2, D))
    box.matches = lambda uid, line: uid == 1
    box.answer = ["* THREAD (1)\r\n", OK]
    got = run_thread(box, 1)
    assert uids(got) == [1] and got.method == "headers" and got.candidates == 1
    assert box.searches and box.threads == []


def test_the_thread_command_covers_at_most_l16_candidates(run_thread: Run) -> None:
    box = build_thread_box(
        mail(1, A), *[mail(u, f"<m{u}@example.com>", refs=A) for u in range(2, 60)]
    )
    box.answer = ["* THREAD (1 2 3)\r\n", OK]
    got = run_thread(box, 1, Limits(max_thread_messages=10))
    assert len(box.threads[0].split(" UID ")[-1].split(",")) == 10
    assert uids(got) == [1, 2, 3] and got.truncated


def test_a_candidate_in_the_server_thread_that_cannot_be_read_is_listed_unread(
    run_thread: Run,
) -> None:
    box = build_thread_box(mail(1, A), mail(3, C, refs=A))
    box.messages[2] = box.messages[1]
    box.answer = ["* THREAD (1 2 3)\r\n", OK]
    got = run_thread(box, 1)
    assert got.method == "thread" and uids(got) == [1, 2, 3] and got.truncated
    assert [m.readable for m in got.messages] == [True, False, True]


def test_the_walk_survives_nesting_that_would_exhaust_recursion() -> None:
    deep: Any = (1,)
    for _ in range(50_000):
        deep = (deep,)
    assert flatten((deep,), {1, 2}, 1) is None
    assert flatten(((1,) + ((),) * 10,), {1}, 1) is None


def test_a_wrapper_list_and_its_nested_threads_fit_the_budget() -> None:
    assert flatten((((1,), (2,)), ((3,), (4,))), {1, 2, 3, 4}, 1) == {1: None, 2: None}
    assert flatten(((1, (2, (3,)), (4,)),), {1, 2, 3, 4}, 4) == {1: None, 2: 1, 3: 2, 4: 1}


def test_the_walk_keeps_only_distinct_candidates() -> None:
    assert flatten(((1, 2, (3,)),), {1, 2, 3}, 3) == {1: None, 2: 1, 3: 2}
    assert flatten(((1, 2), (3,)), {1, 2, 3}, 3) == {3: None}
    assert flatten(((1, 2), (2,)), {1, 2}, 1) is None
    assert flatten(((1, 5),), {1, 2}, 1) is None
    assert flatten(((1, "2"),), {1, 2}, 1) is None
    assert flatten(((1, True),), {1, 2}, 1) is None
    assert flatten("x", {1}, 1) is None
    assert flatten(((2,),), {1, 2}, 1) is None


@pytest.mark.parametrize("anchor", [2, 3, 4])
def test_the_server_is_asked_about_the_same_candidates_from_every_anchor(
    run_thread: Run, anchor: int
) -> None:
    gone = "<gone@example.com>"
    box = build_thread_box(mail(2, B, refs=gone), mail(3, C, refs=gone), mail(4, D, reply=C))
    box.answer = ["* THREAD (2 3 4)\r\n", OK]
    got = run_thread(box, anchor)
    assert got.method == "thread" and uids(got) == [2, 3, 4] and not got.truncated
    assert box.threads[0].endswith("UID 2,3,4")
