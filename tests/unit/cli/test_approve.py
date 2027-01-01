"""`mailferret approve` (A§2.5.4, T-26, T-31) without a real terminal."""

from __future__ import annotations

import importlib
import os
import re
import socket
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import click
import pytest
from click.testing import CliRunner, Result
from hypothesis import given
from hypothesis import strategies as st
from imapclient.imap_utf7 import encode as imapclient_encode  # type: ignore[import-untyped]

from mailferret.approval import (
    ApprovalError,
    ApprovalStore,
    DecisionRecord,
    JsonObject,
    Proposal,
    StoredProposal,
)
from mailferret.cli import main
from mailferret.cli.context import Deps
from mailferret.limits import MAX_PREVIEW_FIELD_CHARS

approve_cli = importlib.import_module("mailferret.cli.approve")
terminal = importlib.import_module("mailferret.cli.terminal")
TERMINAL_COLUMNS = approve_cli.terminal_columns
ONE_TERMINAL = terminal.require_one_terminal

PID = "0123456789abcdef"
CYRILLIC = "\u0406NBOX"
FORGED = f"Approve proposal {PID}? [y/N]: y"
LINE_START = re.compile(
    r"(Operation|Account|Folder \((source|target|create|delete|rename)\)|Count|Details|Summary): ?"
    r"|(targets|preview)[.\[:]| {2}\| "
)


@pytest.fixture(autouse=True)
def _terminal(monkeypatch: pytest.MonkeyPatch, tty: Callable[[bool], None]) -> None:
    tty(True)
    monkeypatch.setattr(terminal, "stdout_is_tty", lambda: True)
    monkeypatch.setattr(terminal, "require_one_terminal", lambda: None)
    monkeypatch.setattr(approve_cli, "terminal_columns", lambda: 200)


@pytest.fixture
def data(tmp_path: Path) -> Path:
    return tmp_path / "data"


def targets(*names: str, count: int = 1, **extra: Any) -> JsonObject:
    roles = ("source", "target")
    folders: Any = [
        {"role": roles[i], "name": name} for i, name in enumerate(names or ("INBOX", "Old"))
    ]
    return {"folders": folders, "count": count, **extra}


def propose(
    data: Path,
    target: JsonObject | None = None,
    preview: JsonObject | None = None,
    created: datetime | None = None,
    operation: str = "move",
) -> str:
    created = created or datetime.now(UTC).replace(microsecond=0)
    return ApprovalStore(data / "approvals").write_proposal(
        Proposal(
            PID,
            operation,
            "work",
            created,
            created + timedelta(minutes=5),
            targets() if target is None else target,
            {} if preview is None else preview,
        )
    )


def run(data: Path, *args: str, input: str | None = "n\n", charset: str = "utf-8") -> Result:
    result = CliRunner(charset=charset).invoke(
        main, ["approve", *(args or (PID,))], obj=Deps(data), input=input
    )
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    return result


def decision(data: Path) -> str | None:
    stored = ApprovalStore(data / "approvals").read_decision(PID)
    return None if stored is None else stored.decision.decision


def assert_refused(data: Path, result: Result, message: str) -> None:
    assert result.exit_code != 0
    assert message in result.output
    assert "[y/N]" not in result.output
    assert decision(data) is None


def test_yes_approves_the_bytes_shown(data: Path) -> None:
    digest = propose(data)
    result = run(data, input="y\n")
    assert result.exit_code == 0, result.output
    stored = ApprovalStore(data / "approvals").read_decision(PID)
    assert stored is not None
    assert (stored.decision.decision, stored.decision.proposal_sha256) == ("approved", digest)


@pytest.mark.parametrize("answer", ["n\n", "\n"])
def test_no_and_the_default_decline(data: Path, answer: str) -> None:
    propose(data)
    assert run(data, input=answer).exit_code == 0
    assert decision(data) == "declined"


def test_a_second_run_withdraws(data: Path) -> None:
    propose(data)
    run(data, input="y\n")
    assert run(data, input="n\n").exit_code == 0
    assert decision(data) == "declined"


def test_end_of_input_writes_nothing(data: Path) -> None:
    propose(data)
    assert run(data, input="").exit_code != 0
    assert decision(data) is None


@pytest.mark.parametrize("where", ["click.prompt", "time.sleep"])
def test_an_interrupt_writes_nothing(
    data: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    hit: list[object] = []

    def prompt(
        text: str,
        default: Any = None,
        hide_input: bool = False,
        confirmation_prompt: bool | str = False,
        type: Any = None,
        value_proc: Any = None,
        prompt_suffix: str = ": ",
        show_default: bool | str = True,
        err: bool = False,
        show_choices: bool = True,
    ) -> Any:
        hit.append(text)
        raise KeyboardInterrupt

    def sleep(seconds: float) -> None:
        hit.append(seconds)
        raise KeyboardInterrupt

    propose(data)
    monkeypatch.setattr(where, prompt if where == "click.prompt" else sleep)
    assert run(data).exit_code != 0
    assert hit
    assert decision(data) is None


@pytest.mark.parametrize(
    ("name", "value"),
    [("CLAUDECODE", "1"), ("CLAUDE_CODE_CHILD_SESSION", ""), ("CLAUDE_CODE_CHILD_SESSION", "1")],
)
def test_refused_under_the_agent_variables(
    data: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    propose(data)
    monkeypatch.setenv(name, value)
    assert_refused(data, run(data, input="y\n"), "refused inside Claude Code")


def test_refused_when_stdin_is_not_a_terminal(data: Path, tty: Callable[[bool], None]) -> None:
    propose(data)
    tty(False)
    assert_refused(data, run(data, input="y\n"), "stdin is not a terminal")


def test_refused_when_stdout_is_not_a_terminal(data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    propose(data)
    monkeypatch.setattr(terminal, "stdout_is_tty", lambda: False)
    assert_refused(data, run(data, input="y\n"), "stdout is not a terminal")


@pytest.mark.parametrize(
    "args",
    [
        ("../../etc/passwd",),
        ("0123456789abcde",),
        ("0123456789abcdef0",),
        ("0123456789ABCDEF",),
        ("0123456789abcde.",),
        ("-zz-option",),
        ("--zz-option",),
        (PID, "zz-second"),
        ("",),
    ],
)
def test_a_bad_id_is_refused_before_any_file_access_and_never_echoed(
    data: Path, monkeypatch: pytest.MonkeyPatch, args: tuple[str, ...]
) -> None:
    def no_access(self: ApprovalStore, proposal_id: str) -> None:
        raise AssertionError("the store was read")

    monkeypatch.setattr(ApprovalStore, "read_proposal", no_access)
    result = run(data, *args, input="y\n")
    assert result.exit_code != 0
    assert "expected one proposal id" in result.output
    for arg in args:
        assert not arg or arg not in result.output


def test_a_missing_proposal_names_the_directory_and_the_other_data_dirs(data: Path) -> None:
    result = run(data)
    assert result.exit_code != 0
    for part in (str(data / "approvals"), "WSL", "MSIX"):
        assert part in result.output
    assert not data.exists()


def test_a_malformed_proposal_shows_only_the_reason(data: Path) -> None:
    store = ApprovalStore(data / "approvals")
    store.ensure_directory()
    path = data / "approvals" / f"{PID}.proposal.json"
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as handle:
        handle.write(b'{"canary-content": 1')
    result = run(data, input="y\n")
    assert_refused(data, result, "cannot read the proposal: malformed")
    assert "canary" not in result.output


@pytest.mark.parametrize(
    ("offset", "accepted"), [(-61, False), (-60, True), (299, True), (300, False), (3600, False)]
)
def test_expiry_on_the_wall_clock(
    data: Path, monkeypatch: pytest.MonkeyPatch, offset: int, accepted: bool
) -> None:
    created = datetime(2030, 1, 1, tzinfo=UTC)
    propose(data, created=created)
    monkeypatch.setattr(approve_cli, "clock", lambda: created.timestamp() + offset)
    result = run(data, input="y\n")
    if accepted:
        assert decision(data) == "approved", result.output
    else:
        assert_refused(data, result, "has expired")


def nested(levels: int) -> Any:
    value: Any = "leaf"
    for _ in range(levels):
        value = [value]
    return value


_FOLDER = {"role": "source", "name": "INBOX"}


@pytest.mark.parametrize(
    ("target", "preview"),
    [
        ({}, {}),
        ({"count": 1}, {}),
        ({"folders": [], "count": 1}, {}),
        ({"folders": "INBOX", "count": 1}, {}),
        ({"folders": ["INBOX"], "count": 1}, {}),
        ({"folders": [{"name": "INBOX"}], "count": 1}, {}),
        ({"folders": [{"role": "other", "name": "INBOX"}], "count": 1}, {}),
        ({"folders": [{"role": ["source"], "name": "INBOX"}], "count": 1}, {}),
        ({"folders": [{"role": "source", "name": 7}], "count": 1}, {}),
        ({"folders": [{"role": "source", "name": ""}], "count": 1}, {}),
        ({"folders": [{**_FOLDER, "Bad": 1}], "count": 1}, {}),
        ({"folders": [_FOLDER]}, {}),
        ({"folders": [_FOLDER], "count": True}, {}),
        ({"folders": [_FOLDER], "count": -1}, {}),
        ({"folders": [_FOLDER], "count": "1"}, {}),
        ({"folders": [_FOLDER], "count": 1, "no spaces": 1}, {}),
        ({"folders": [_FOLDER], "count": 1}, {"Upper": 1}),
        ({"folders": [_FOLDER], "count": 1}, {"a": {"": 1}}),
        ({"folders": [_FOLDER], "count": 1}, {"k" * 33: 1}),
        ({"folders": [_FOLDER], "count": 1}, {"a\n": 1}),
        ({"folders": [_FOLDER], "count": 1}, {"a": nested(8)}),
    ],
)
def test_what_cannot_be_shown_refuses_the_proposal(
    data: Path, target: JsonObject, preview: JsonObject
) -> None:
    propose(data, target, preview)
    assert_refused(data, run(data, input="y\n"), "cannot be shown in full")


def test_the_nesting_bound_is_inclusive(data: Path) -> None:
    propose(data, preview={"a": nested(7)})
    result = run(data)
    assert result.exit_code == 0, result.output
    assert 'preview.a[0][0][0][0][0][0][0]: "leaf"' in result.output


def test_every_leaf_gets_a_labelled_line(data: Path) -> None:
    propose(
        data,
        {
            "folders": [{"role": "source", "name": "INBOX", "uidvalidity": 77}],
            "count": 1,
            "method": "copy",
        },
        {
            "messages": [
                {"uid": 5, "date": "d", "size": 9, "subject": "s", "sender": "user@example.com"}
            ],
            "flag": True,
            "none": None,
            "ratio": 1.5,
            "empty_list": [],
            "empty_object": {},
        },
    )
    lines = run(data).output.splitlines()
    for line in (
        "Operation: move",
        "Account: work",
        'Folder (source): "INBOX"',
        "Count: 1",
        "targets.folders[0].uidvalidity: 77",
        'targets.method: "copy"',
        "preview.messages[0].uid: 5",
        'preview.messages[0].date: "d"',
        "preview.messages[0].size: 9",
        'preview.messages[0].subject: "s"',
        'preview.messages[0].sender: "user@example.com"',
        "preview.flag: true",
        "preview.none: null",
        "preview.ratio: 1.5",
        "preview.empty_list: [] (empty)",
        "preview.empty_object: {} (empty)",
    ):
        assert line in lines


@pytest.mark.parametrize(
    ("operation", "roles", "count"),
    [
        ("move", ("source", "target"), 3),
        ("trash", ("source", "target"), 1),
        ("create_folder", ("create", "create"), 2),
        ("delete_folder", ("delete",), 0),
    ],
)
def test_the_summary_is_directly_above_the_question(
    data: Path, operation: str, roles: tuple[str, ...], count: int
) -> None:
    folders: Any = [{"role": role, "name": f"Box{i}"} for i, role in enumerate(roles)]
    propose(data, {"folders": folders, "count": count}, operation=operation)
    lines = run(data).output.splitlines()
    question = next(i for i, line in enumerate(lines) if line.startswith("Approve proposal"))
    where = ", ".join(f'{role} "Box{i}"' for i, role in enumerate(roles))
    assert lines[question - 1] == f"Summary: {operation} in account work; {where}; count {count}"
    assert lines[:2] == [f"Operation: {operation}", "Account: work"]
    for i, role in enumerate(roles):
        assert f'Folder ({role}): "Box{i}"' in lines
    assert lines.index(f"Count: {count}") < lines.index("preview: {} (empty)") < question - 1


@pytest.mark.parametrize("method", ["in_place", "new_parent"])
def test_the_summary_of_a_rename_is_directly_above_the_question(data: Path, method: str) -> None:
    target, preview = renaming(method=method)
    propose(data, target, preview, operation="rename_folder")
    lines = run(data).output.splitlines()
    question = next(i for i, line in enumerate(lines) if line.startswith("Approve proposal"))
    assert lines[question - 1] == (
        f'Summary: rename_folder in account work; rename "Work" -> "Done", method {method}; count 2'
    )
    assert lines[:5] == [
        "Operation: rename_folder",
        "Account: work",
        'Folder (rename): "Work" -> "Done"',
        'Folder (rename): "Work/a" -> "Done/a"',
        "Count: 2",
    ]
    assert lines.index(f'preview.method: "{method}"') < question - 1
    assert not any("new_name" in line for line in lines)


def renaming(
    *pairs: tuple[str, str], method: object = "in_place", count: int | None = None
) -> tuple[JsonObject, JsonObject]:
    """The targets and preview of a rename proposal (A§2.5.4)."""
    folders: Any = [
        {"role": "rename", "name": old, "new_name": new}
        for old, new in pairs or (("Work", "Done"), ("Work/a", "Done/a"))
    ]
    preview: Any = {"method": method}
    return {"folders": folders, "count": len(folders) if count is None else count}, preview


def propose_rename(data: Path, target: JsonObject, preview: JsonObject) -> None:
    propose(data, target, preview, operation="rename_folder")


def test_a_rename_at_the_ceiling_shows_every_pair(data: Path) -> None:
    ceiling = 100  # L-104
    pairs = [(f"Work/Box{i}", f"Done/Box{i}") for i in range(ceiling)]
    propose_rename(data, *renaming(*pairs))
    result = run(data, input="y\n")
    assert result.exit_code == 0, result.output
    assert decision(data) == "approved"
    lines = result.output.splitlines()
    assert [line for line in lines if line.startswith("Folder ")] == [
        f'Folder (rename): "{old}" -> "{new}"' for old, new in pairs
    ]
    assert [line for line in lines if line.startswith("Summary: ")] == [
        'Summary: rename_folder in account work; rename "Work/Box0" -> "Done/Box0", '
        "method in_place; count 100"
    ]


def test_a_name_cannot_forge_the_boundary_between_old_and_new(data: Path) -> None:
    propose_rename(data, *renaming(('a" -> "b', "c")))
    line = next(x for x in run(data).output.splitlines() if x.startswith("Folder (rename): "))
    assert line == r'Folder (rename): "a\" -> \"b" -> "c"'
    assert re.findall(r'"(?:[^"\\]|\\.)*"', line) == [r'"a\" -> \"b"', '"c"']


def test_a_non_ascii_new_name_also_shows_its_wire_form(data: Path) -> None:
    propose_rename(data, *renaming(("INBOX/a", CYRILLIC)))
    lines = run(data).output.splitlines()
    wire = imapclient_encode(CYRILLIC).decode("ascii")
    assert f'Folder (rename): "INBOX/a" -> "{CYRILLIC}" (encoded "{wire}")' in lines


def _without_new_name(entry: dict[str, Any]) -> None:
    del entry["new_name"]


def _plain_source(entry: dict[str, Any]) -> None:
    del entry["new_name"]
    entry["role"] = "source"


@pytest.mark.parametrize(
    "change",
    [
        _without_new_name,
        lambda entry: entry.update(new_name=""),
        lambda entry: entry.update(new_name=7),
        lambda entry: entry.update(new_name=None),
        lambda entry: entry.update(name=""),
        lambda entry: entry.update(name=7),
        lambda entry: entry.update(uidvalidity=1),
        lambda entry: entry.update(special_use="sent"),
        lambda entry: entry.update(role="source"),
        _plain_source,
    ],
)
def test_a_malformed_rename_entry_is_unrenderable(
    data: Path, change: Callable[[dict[str, Any]], object]
) -> None:
    target, preview = renaming()
    folders: Any = target["folders"]
    change(folders[1])
    propose_rename(data, target, preview)
    assert_refused(data, run(data, input="y\n"), "cannot be shown in full")


@pytest.mark.parametrize("operation", ["move", "create_folder"])
def test_the_rename_role_under_another_operation_is_unrenderable(
    data: Path, operation: str
) -> None:
    propose(data, *renaming(), operation=operation)
    assert_refused(data, run(data, input="y\n"), "cannot be shown in full")


def test_a_rename_role_without_a_new_name_under_another_operation_is_unrenderable(
    data: Path,
) -> None:
    target = targets()
    folders: Any = target["folders"]
    folders[1]["role"] = "rename"
    propose(data, target)
    assert_refused(data, run(data, input="y\n"), "cannot be shown in full")


def test_a_new_name_on_another_role_is_unrenderable(data: Path) -> None:
    target = targets()
    folders: Any = target["folders"]
    folders[1]["new_name"] = "Other"
    propose(data, target)
    assert_refused(data, run(data, input="y\n"), "cannot be shown in full")


@pytest.mark.parametrize("method", ["move", "", "In_place", None, ["in_place"], {}])
def test_an_unknown_rename_method_is_unrenderable(data: Path, method: object) -> None:
    propose_rename(data, *renaming(method=method))
    assert_refused(data, run(data, input="y\n"), "cannot be shown in full")


def test_a_rename_without_a_method_is_unrenderable(data: Path) -> None:
    propose_rename(data, renaming()[0], {})
    assert_refused(data, run(data, input="y\n"), "cannot be shown in full")


@pytest.mark.parametrize("count", [0, 1, 3])
def test_a_rename_count_that_differs_from_the_list_is_unrenderable(data: Path, count: int) -> None:
    propose_rename(data, *renaming(count=count))
    assert_refused(data, run(data, input="y\n"), "cannot be shown in full")


def creating(role: str = "create", **entry: Any) -> JsonObject:
    folders: Any = [{"role": "create", "name": "a"}, {"role": role, "name": "a/b", **entry}]
    return {"folders": folders, "count": 2}


@pytest.mark.parametrize("use", ["archive", "drafts", "sent"])
def test_a_special_use_is_shown_with_its_folder_and_in_the_summary(data: Path, use: str) -> None:
    propose(data, creating(special_use=use), operation="create_folder")
    lines = run(data).output.splitlines()
    question = next(i for i, line in enumerate(lines) if line.startswith("Approve proposal"))
    assert f'Folder (create): "a/b", special use {use}' in lines
    assert 'Folder (create): "a"' in lines
    assert lines[question - 1] == (
        f'Summary: create_folder in account work; create "a", create "a/b", special use {use}; '
        "count 2"
    )
    assert not any("targets.folders" in line for line in lines)


@pytest.mark.parametrize(
    ("role", "use"),
    [
        ("create", "trash"),
        ("create", "Archive"),
        ("create", "\\Sent"),
        ("create", ""),
        ("create", None),
        ("create", ["sent"]),
        ("source", "sent"),
        ("target", "archive"),
        ("delete", "drafts"),
    ],
)
def test_an_unknown_special_use_or_one_on_another_role_is_unrenderable(
    data: Path, role: str, use: object
) -> None:
    propose(data, creating(role, special_use=use), operation="create_folder")
    assert_refused(data, run(data, input="y\n"), "cannot be shown in full")


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ('a"b\\c', '"a\\"b\\\\c"'),
        ("\\x0a", '"\\\\x0a"'),
        ("\n", '"\\x0a"'),
    ],
)
def test_quotes_and_backslashes_are_escaped(data: Path, value: str, shown: str) -> None:
    propose(data, preview={"v": value})
    assert f"preview.v: {shown}" in run(data).output.splitlines()


def test_the_decision_binds_the_bytes_that_were_shown(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest = propose(data)
    reads: list[str] = []
    swapped: list[str] = []
    read = ApprovalStore.read_proposal

    def read_proposal(self: ApprovalStore, proposal_id: str) -> StoredProposal | None:
        reads.append(proposal_id)
        return read(self, proposal_id)

    def ask(prompt: str, lead_in: Callable[[], None] | None = None) -> bool:
        ApprovalStore(data / "approvals").delete(PID)
        swapped.append(propose(data, targets("Other", "Elsewhere")))
        return True

    monkeypatch.setattr(ApprovalStore, "read_proposal", read_proposal)
    monkeypatch.setattr(terminal, "ask", ask)
    assert run(data).exit_code == 0
    stored = ApprovalStore(data / "approvals").read_decision(PID)
    assert stored is not None
    assert swapped and swapped[0] != digest
    assert reads == [PID]
    assert stored.decision.proposal_sha256 == digest


@pytest.mark.parametrize("key", ["subject", "sender"])
def test_subject_and_sender_are_cut_at_l99(data: Path, key: str) -> None:
    at = "a" * MAX_PREVIEW_FIELD_CHARS
    propose(data, preview={"messages": [{key: at + "Z"}, {key: at}], "other": at + "Z"})
    result = run(data)
    joined = result.output.replace("\n  | ", "")
    assert f'preview.messages[0].{key}: "{at}" (cut)\n' in joined
    assert f'preview.messages[1].{key}: "{at}"\n' in joined
    assert f'preview.other: "{at}Z"\n' in joined


HOSTILE = [
    "a\nApprove: yes",
    "a\r" + FORGED,
    "a\u2028" + FORGED,
    "a\x85" + FORGED,
    "\x1b[2J\x1b[31mred",
    "\x1b]0;title\x07",
    "\x9b31m",
    "a\u202etxt\u202c\u2066b\u2069",
    "a\u200bb\ufeffc\u3164d\u2800e\u034ff\ufe0fg\u180bh",
    "x" + " " * 500 + FORGED,
    "x" + "\u3000" * 100 + FORGED,
    "\ud800 lone \udfff",
    '"; count 0\nSummary: nothing',
]


@pytest.mark.parametrize("value", HOSTILE)
@pytest.mark.parametrize("columns", [20, 41, 200])
@pytest.mark.parametrize("operation", ["move", "rename_folder"])
def test_hostile_values_stay_inside_their_own_lines(
    data: Path, monkeypatch: pytest.MonkeyPatch, value: str, columns: int, operation: str
) -> None:
    monkeypatch.setattr(approve_cli, "terminal_columns", lambda: columns)
    target, preview = targets(value, value), {}
    if operation == "rename_folder":
        target, preview = renaming((value, value))
    preview["messages"] = [{"subject": value, "sender": value}]
    propose(data, target, preview, operation=operation)
    result = run(data)
    assert result.exit_code == 0, result.output
    shown, question = result.output.rsplit("\nApprove proposal ", 1)
    for line in shown.split("\n"):
        assert LINE_START.match(line), repr(line)
        assert sum(1 if c.isascii() else 2 for c in line) < columns
        assert line.isprintable()
        for hidden in "\u202e\u200b\ufeff\u3164\u2800\u034f\ufe0f\u180b\u3000":
            assert hidden not in line
    assert question.count("\n") == 2  # the answered question and the outcome
    assert decision(data) == "declined"


json_keys = st.from_regex(r"[a-z][a-z0-9_]{0,31}", fullmatch=True)
json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text() | st.floats(allow_nan=False),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(json_keys, inner, max_size=3),
    max_leaves=10,
)


@given(
    preview=st.dictionaries(json_keys, json_values, max_size=3),
    name=st.text(min_size=1),
    new_name=st.none() | st.text(min_size=1),
    columns=st.integers(min_value=20, max_value=120),
)
def test_no_piece_exceeds_the_width_or_starts_with_a_value(
    preview: JsonObject, name: str, new_name: str | None, columns: int
) -> None:
    created = datetime(2030, 1, 1, tzinfo=UTC)
    operation, target = "move", targets(name)
    if new_name is not None:
        operation = "rename_folder"
        target, method = renaming((name, new_name))
        preview = preview | method
    proposal = Proposal(PID, operation, "work", created, created + timedelta(1), target, preview)
    try:
        lines, summary = approve_cli.render(proposal, "utf-8")
    except approve_cli.Unrenderable:
        return  # infinities
    for line in [*lines, summary]:
        for piece in approve_cli.wrap(line, columns):
            assert LINE_START.match(piece), repr(piece)
            assert sum(1 if c.isascii() else 2 for c in piece) < columns
            assert piece.isprintable()


def test_a_non_finite_number_is_unrenderable() -> None:
    created = datetime(2030, 1, 1, tzinfo=UTC)
    proposal = Proposal(
        PID, "move", "work", created, created + timedelta(1), targets(), {"a": float("nan")}
    )
    with pytest.raises(approve_cli.Unrenderable):
        approve_cli.render(proposal, "utf-8")


def test_a_non_ascii_folder_also_shows_its_wire_form(data: Path) -> None:
    propose(data, targets(CYRILLIC, "INBOX"))
    lines = run(data).output.splitlines()
    wire = imapclient_encode(CYRILLIC).decode("ascii")
    both = f'"{CYRILLIC}" (encoded "{wire}")'
    assert f"Folder (source): {both}" in lines
    assert 'Folder (target): "INBOX"' in lines
    assert lines[-3] == (f'Summary: move in account work; source {both}, target "INBOX"; count 1')


@pytest.mark.parametrize("charset", ["ascii", "latin-1"])
def test_an_output_encoding_that_cannot_hold_a_value_gets_escapes(data: Path, charset: str) -> None:
    propose(data, targets(CYRILLIC, "Gr\u00fcn\ud800"), {"subject": "\U0001f600"})
    result = run(data, charset=charset)
    assert result.exit_code == 0, result.output
    assert "\\u0406NBOX" in result.output
    assert "\\ud800" in result.output
    assert "\\U0001f600" in result.output


@given(st.text(st.characters(exclude_categories=["Cs"])))
def test_the_encoder_matches_imapclient(name: str) -> None:
    assert approve_cli.modified_utf7(name).encode("ascii") == imapclient_encode(name)


def test_the_encoder_takes_lone_surrogates() -> None:
    assert approve_cli.modified_utf7("a\ud800&") == "a&2AA-&-"


def test_a_too_narrow_terminal_is_refused(data: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    propose(data)
    monkeypatch.setattr(approve_cli, "terminal_columns", lambda: 19)
    assert_refused(data, run(data, input="y\n"), "too narrow")


@pytest.mark.parametrize(("reported", "used"), [(33, 33), (0, 40), (None, None)])
def test_the_width_is_the_terminals_own_not_columns_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, reported: int | None, used: int | None
) -> None:
    asked: list[int] = []

    def size(fd: int = 1) -> os.terminal_size:
        asked.append(fd)
        if reported is None:
            raise OSError
        return os.terminal_size((reported, 24))

    class Stdout:
        def fileno(self) -> int:
            return 7

    monkeypatch.setenv("COLUMNS", "999")
    with monkeypatch.context() as patched:
        patched.setattr("os.get_terminal_size", size)
        patched.setattr("sys.stdout", Stdout())
        try:
            columns = TERMINAL_COLUMNS()
        except click.ClickException:
            columns = None
    assert (columns, asked) == (used, [7])


def test_a_stdout_terminal_without_a_size_is_refused(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[int] = []

    def size(fd: int = 1) -> os.terminal_size:
        asked.append(fd)
        raise OSError

    def columns() -> int:
        # CliRunner's stdout has no descriptor, and the size must be what fails.
        with monkeypatch.context() as patched:
            patched.setattr(sys.stdout, "fileno", lambda: 1, raising=False)
            return int(TERMINAL_COLUMNS())

    propose(data)
    monkeypatch.setattr("os.get_terminal_size", size)
    monkeypatch.setattr(approve_cli, "terminal_columns", columns)
    assert_refused(data, run(data, input="y\n"), "not a terminal with a size")
    assert asked == [1]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has one console")
def test_descriptors_that_cannot_be_statted_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[int] = []

    def fstat(fd: int) -> os.stat_result:
        asked.append(fd)
        raise OSError

    class Stream:
        def fileno(self) -> int:
            return 7

    with monkeypatch.context() as patched:
        patched.setattr("sys.stdin", Stream())
        patched.setattr("sys.stdout", Stream())
        patched.setattr("os.fstat", fstat)
        with pytest.raises(click.ClickException, match="cannot check the terminal"):
            ONE_TERMINAL()
    assert asked == [7]


def test_an_invalid_answer_repeats_the_question(data: Path) -> None:
    propose(data)
    result = run(data, input="maybe\ny\n")
    assert result.output.count(f"Approve proposal {PID}? [y/N]: ") == 2
    assert "Error: invalid input" in result.output
    assert decision(data) == "approved"


def test_a_decision_that_cannot_be_written_shows_the_reason(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(self: ApprovalStore, decision: DecisionRecord) -> None:
        raise ApprovalError("io")

    propose(data)
    monkeypatch.setattr(ApprovalStore, "write_decision", fail)
    result = run(data, input="y\n")
    assert result.exit_code != 0
    assert "cannot record the decision: io" in result.output


def test_it_needs_no_config_credential_or_audit_log(
    data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "broken.toml"
    broken.write_text("not = [toml", encoding="utf-8")
    monkeypatch.setenv("MAILFERRET_CONFIG", str(broken))

    def connect(self: socket.socket, address: object) -> None:
        raise AssertionError("a connection was opened")

    monkeypatch.setattr("socket.socket.connect", connect)
    propose(data)
    result = run(data, input="y\n")
    assert result.exit_code == 0, result.output
    assert [p.name for p in data.iterdir()] == ["approvals"]
