"""``delete_folder`` against the scripted mailbox (A§2.5.6, T-26, T-27, T-32, T-34)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from mailferret.limits import Limits
from mailferret.query.folders import display_name
from tests.support.write_boxes import Box, Harness, Message, quoted

OP = "delete_folder"
STATUS = 'STATUS "Old" (MESSAGES UIDNEXT UIDVALIDITY)'
WRITES = ['DELETE "Old"', 'UNSUBSCRIBE "Old"']
OK = "{tag} OK done\r\n"


@pytest.fixture
def real(w: SimpleNamespace, box: Box, tmp_path: Path) -> Harness:
    made = Harness(w, box, tmp_path)
    assert made.operations[OP] is w.delete_folder.OPERATION
    return made


def _refused(harness: Harness, call: Callable[[], Any], code: str = "refused") -> str:
    with pytest.raises(harness.w.api.WriteError) as caught:
        call()
    assert caught.value.code == code, caught.value
    assert harness.box.writes() == []
    return str(caught.value)


def _not_proposed(harness: Harness, name: str = "Old", code: str = "refused") -> str:
    text = _refused(harness, lambda: harness.propose(OP, name), code)
    assert harness.files() == []
    return text


def _not_committed(harness: Harness, proposal: str, code: str) -> str:
    text = _refused(harness, lambda: harness.engine.commit(proposal), code)
    last = harness.audit_lines()[-1]
    assert (last["event"], last["outcome"], last["error_code"]) == ("result", "not_done", code)
    return text


def _last_connection(box: Box) -> list[str]:
    return box.commands(max(c.conn for c in box.server.commands))


def _commit(harness: Harness, proposal: str) -> Any:
    before = harness.box.server.connections
    logins = harness.connector.logins
    result = harness.engine.commit(proposal).outcome
    assert harness.box.server.connections == before + 1
    assert harness.connector.logins == logins + 1
    writes = harness.box.writes()
    assert len(writes) == len(set(writes))
    return result


def _outcome(result: Any) -> tuple[str, list[str], tuple[str, ...]]:
    return result.outcome, [f.state for f in result.folders], result.notes


# -- the plain case ------------------------------------------------------------------------


def test_an_empty_folder_is_deleted_and_unsubscribed(real: Harness, box: Box) -> None:
    validity = box.folders["Old"].uidvalidity
    box.subscribed.add("Old")
    proposal = real.propose(OP, "Old")
    assert [(f.role, f.name) for f in proposal.folders] == [("delete", "Old")]
    assert (proposal.count, proposal.uidvalidity, proposal.method) == (0, validity, None)
    assert proposal.messages == ()
    assert proposal.facts["message_count"] == 0
    assert "lost with the folder" in proposal.facts["warning"]
    assert "Old" not in proposal.facts["warning"]
    assert proposal.notes == ("mail_delivered_during_delete_is_lost",)
    assert box.writes() == []
    assert STATUS in box.commands()
    assert not any(line.startswith(("SELECT", "EXAMINE")) for line in box.commands())
    real.decide(proposal.proposal_id)

    result = _commit(real, proposal.proposal_id)

    assert _outcome(result) == ("done", ["deleted"], ())
    assert [(s.command, s.status) for s in result.steps] == [
        ("DELETE", "ok"),
        ("UNSUBSCRIBE", "ok"),
    ]
    assert "Old" not in box.folders and "Old" not in box.subscribed
    assert box.writes() == WRITES
    wire = _last_connection(box)
    assert wire[wire.index('DELETE "Old"') - 1] == STATUS
    assert wire.count(STATUS) == 1
    assert not any(line.startswith(("SELECT", "EXAMINE")) for line in wire)
    after = wire[wire.index('UNSUBSCRIBE "Old"') + 1 :]
    assert any(line.startswith("LIST") for line in after)


# -- emptiness and children ----------------------------------------------------------------


def test_a_folder_with_a_message_is_refused(real: Harness, box: Box) -> None:
    box.deliver("Old", Message())
    assert "not empty" in _not_proposed(real)


def test_a_message_flagged_deleted_counts(real: Harness, box: Box) -> None:
    box.deliver("Old", Message(flags={"\\Deleted"}))
    assert "not empty" in _not_proposed(real)


def test_a_listed_child_without_has_children_is_refused(real: Harness, box: Box) -> None:
    box.add("Old/sub")
    assert "below it" in _not_proposed(real)


def test_has_children_without_a_listed_child_is_refused(real: Harness, box: Box) -> None:
    box.folders["Old"].attributes = ("\\HasChildren",)
    assert "below it" in _not_proposed(real)


def test_has_children_in_the_special_use_list_only_is_refused(real: Harness, box: Box) -> None:
    box.folders["Old"].special = ("\\HasChildren",)
    assert "below it" in _not_proposed(real)


@pytest.mark.parametrize(
    "names",
    [
        ["Old/", "Old/sub"],
        ["INBOX/"],
        ["Inbox/Old", "INBOX/Old/sub"],
        ["INBOX/Old", "Inbox/Old/sub"],
    ],
)
def test_a_child_the_raw_spelling_hides_is_refused(
    real: Harness, box: Box, names: list[str]
) -> None:
    for name in names:
        box.add(name)
    assert "below it" in _not_proposed(real, names[0])


def test_a_trailing_delimiter_counts_without_one_on_the_folder(real: Harness, box: Box) -> None:
    box.add("Gone/").delimiter = None
    assert "below it" in _not_proposed(real, "Gone/")


def test_without_a_delimiter_on_the_folder_the_inbox_case_is_folded(
    real: Harness, box: Box
) -> None:
    box.add("Inbox/Old").delimiter = None
    box.add("INBOX/Old2")
    assert "below it" in _not_proposed(real, "Inbox/Old")


def test_a_child_in_another_inbox_case_at_commit(real: Harness, box: Box) -> None:
    box.add("Inbox/Old")
    proposal = real.approved(OP, "Inbox/Old")
    box.add("INBOX/Old/sub")
    _not_committed(real, proposal, "state_changed")


def test_a_longer_sibling_is_no_child(real: Harness, box: Box) -> None:
    box.add("Older")
    box.add("Old.x")
    assert real.propose(OP, "Old").count == 0


def test_a_delimiter_of_another_folder_counts(real: Harness, box: Box) -> None:
    box.add("Old.sub").delimiter = "."
    assert "below it" in _not_proposed(real)


def test_a_delimiter_of_a_namespace_counts(real: Harness, box: Box) -> None:
    box.add("Old|sub")
    box.namespaces = ([("", "/")], [("#other|", "|")], None)
    assert "below it" in _not_proposed(real)


@pytest.mark.parametrize("child", ["Old/sub", "Older"])
def test_without_a_delimiter_on_the_folder_any_longer_name_counts(
    real: Harness, box: Box, child: str
) -> None:
    box.folders["Old"].delimiter = None
    box.add(child)
    assert "below it" in _not_proposed(real)


def test_without_any_delimiter_any_longer_name_counts(real: Harness, box: Box) -> None:
    box.add("Older")
    for folder in box.folders.values():
        folder.delimiter = None
    box.namespaces = (None, None, None)
    box.server.capabilities.remove("NAMESPACE")
    assert "below it" in _not_proposed(real)
    del box.folders["Older"]
    assert real.propose(OP, "Old").count == 0


@pytest.mark.parametrize("item", ["MESSAGES", "UIDNEXT", "UIDVALIDITY"])
@pytest.mark.parametrize("when", ["plan", "recheck"])
def test_a_status_without_a_value_is_refused(real: Harness, box: Box, item: str, when: str) -> None:
    folder = box.folders["Old"]
    values = {"MESSAGES": 0, "UIDNEXT": folder.uidnext, "UIDVALIDITY": folder.uidvalidity}
    del values[item]
    shown = " ".join(f"{key} {value}" for key, value in values.items())
    reply = [f'* STATUS "Old" ({shown})\r\n', OK]
    if when == "plan":
        box.script("STATUS", reply)
        _not_proposed(real)
    else:
        proposal = real.approved(OP, "Old")
        box.script("STATUS", reply)
        _not_committed(real, proposal, "refused")


@pytest.mark.parametrize("when", ["plan", "recheck"])
def test_a_status_of_another_folder_is_refused(real: Harness, box: Box, when: str) -> None:
    folder = box.folders["Old"]
    values = f"MESSAGES 0 UIDNEXT {folder.uidnext} UIDVALIDITY {folder.uidvalidity}"
    reply = [f'* STATUS "Other" ({values})\r\n', OK]
    proposal = real.approved(OP, "Old") if when == "recheck" else ""
    box.deliver("Old", Message())
    box.script("STATUS", reply)
    if when == "plan":
        _not_proposed(real)
    else:
        _not_committed(real, proposal, "refused")


# -- the recheck ---------------------------------------------------------------------------


def _deliver(box: Box) -> None:
    box.deliver("Old", Message())


def _deliver_and_remove(box: Box) -> None:
    del box.folders["Old"].messages[box.deliver("Old", Message())]


def _message_without_uidnext(box: Box) -> None:
    box.folders["Old"].messages[1] = Message()


def _new_validity(box: Box) -> None:
    box.folders["Old"].uidvalidity += 100


def _vanish(box: Box) -> None:
    del box.folders["Old"]


def _unlisted_but_answering(box: Box) -> None:
    listed = box._list

    def without(*, special: bool) -> Any:
        folder = box.folders.pop("Old")
        lines = listed(special=special)
        box.folders["Old"] = folder
        return lines

    box._list = without  # type: ignore[method-assign]


def _has_children(box: Box) -> None:
    box.folders["Old"].attributes = ("\\HasChildren",)


CHANGES: dict[str, Callable[[Box], Any]] = {
    "delivered": _deliver,
    "uidnext_only": _deliver_and_remove,
    "messages_only": _message_without_uidnext,
    "uidvalidity_only": _new_validity,
    "recreated": lambda box: box.recreate("Old"),
    "vanished": _vanish,
    "unlisted": _unlisted_but_answering,
    "child": lambda box: box.add("Old/sub"),
    "has_children": _has_children,
}


@pytest.mark.parametrize("change", CHANGES)
def test_a_changed_fact_is_state_changed(real: Harness, box: Box, change: str) -> None:
    proposal = real.approved(OP, "Old")
    CHANGES[change](box)
    _not_committed(real, proposal, "state_changed")
    assert _last_connection(box)[-2:] == [STATUS, "LOGOUT"]


def test_mail_delivered_as_the_status_is_asked_stops_the_delete(real: Harness, box: Box) -> None:
    proposal = real.approved(OP, "Old")
    box.before("STATUS", lambda: _deliver(box))
    _not_committed(real, proposal, "state_changed")


def test_a_changed_fact_wins_over_a_failing_rule(real: Harness, box: Box) -> None:
    proposal = real.approved(OP, "Old")
    _deliver(box)
    box.folders["Old"].special = ("\\Sent",)
    _not_committed(real, proposal, "state_changed")


# -- the folder matrix ---------------------------------------------------------------------


def _special(attribute: str) -> Callable[[Box], None]:
    def change(box: Box) -> None:
        box.folders["Old"].special = (attribute,)

    return change


def _attribute(attribute: str) -> Callable[[Box], None]:
    def change(box: Box) -> None:
        box.folders["Old"].attributes = (attribute,)

    return change


def _foreign(box: Box) -> None:
    box.namespaces = ([("", "/")], [("Old", "/")], None)


def _twin(box: Box) -> None:
    box.add("Old\u200b")


RULES: dict[str, tuple[Callable[[Box], Any], str]] = {
    **{
        attribute: (_special(attribute), "refused")
        for attribute in (
            "\\Trash",
            "\\Sent",
            "\\Drafts",
            "\\Junk",
            "\\Archive",
            "\\All",
            "\\Flagged",
            "\\Important",
        )
    },
    "shared": (_foreign, "refused"),
    "noselect": (_attribute("\\Noselect"), "not_found"),
    "nonexistent": (_attribute("\\NonExistent"), "not_found"),
    "twin": (_twin, "not_found"),
}


@pytest.mark.parametrize("rule", RULES)
def test_a_folder_rule_at_propose(real: Harness, box: Box, rule: str) -> None:
    change, code = RULES[rule]
    change(box)
    _not_proposed(real, "Old", code)


@pytest.mark.parametrize("rule", RULES)
def test_a_folder_rule_newly_true_at_commit(real: Harness, box: Box, rule: str) -> None:
    proposal = real.approved(OP, "Old")
    RULES[rule][0](box)
    # A rule, not a fact: the folder is still listed and unchanged.
    _not_committed(real, proposal, "refused")


def test_inbox_cannot_be_deleted(real: Harness, box: Box) -> None:
    box.folders["INBOX"].messages.clear()
    assert "INBOX" in _not_proposed(real, "inbox")


@pytest.mark.parametrize(
    ("policy", "name"),
    [
        ({"trash_folder": "Old"}, "Old"),
        ({"protected_folders": ("Old",)}, "Old"),
        ({"protected_folders": ("Top",)}, "Top/Old"),
    ],
)
def test_a_configured_folder_is_refused(
    w: SimpleNamespace, box: Box, tmp_path: Path, policy: dict[str, Any], name: str
) -> None:
    box.add("Top")
    box.add("Top/Old")
    _not_proposed(Harness(w, box, tmp_path, **policy), name)


def test_a_folder_that_turns_out_to_be_below_a_protected_one(
    w: SimpleNamespace, box: Box, tmp_path: Path
) -> None:
    box.add("Keep.Sub")
    harness = Harness(w, box, tmp_path, protected_folders=("Keep",))
    proposal = harness.approved(OP, "Keep.Sub")
    box.folders["Keep.Sub"].delimiter = "."
    _not_committed(harness, proposal, "refused")


def test_noinferiors_is_deleted_only_if_empty(real: Harness, box: Box) -> None:
    box.folders["Old"].attributes = ("\\Noinferiors",)
    box.deliver("Old", Message())
    _not_proposed(real)
    box.folders["Old"].messages.clear()
    assert real.engine.commit(real.approved(OP, "Old")).outcome.outcome == "done"


# -- failures ------------------------------------------------------------------------------

KINDS = ["no", "bad", "drop_before", "drop_during", "drop_after", "stall", "deadline"]


def _arm(harness: Harness, command: str, kind: str, after: int = 0) -> None:
    """``deadline``: a stall during which the `L-13` timer fires."""
    box = harness.box
    if kind != "deadline":
        box.fail(command, kind, after=after)
        return

    def at(left: int) -> None:
        if left:
            box.before(command, lambda: at(left - 1))
        else:
            harness.expire_deadline()

    box.before(command, lambda: at(after))
    box.fail(command, "stall", after=after)


def _stalls(w: SimpleNamespace, box: Box, tmp_path: Path, kind: str) -> Harness:
    """A stall without the deadline ends at the read timeout."""
    limits = Limits(imap_read_seconds=1) if kind == "stall" else Limits()
    return Harness(w, box, tmp_path, limits=limits)


# The command, and how many good ones come first on the commit connection.
RECHECK = {
    "list": ("LIST", 0),
    "special": ("LIST", 1),
    "namespace": ("NAMESPACE", 0),
    "status": ("STATUS", 0),
}


# The code of a commit whose recheck failed.
CODES = {
    "no": "refused",
    "bad": "refused",
    "drop_before": "connection_dropped",
    "drop_during": "connection_dropped",
    "drop_after": "connection_dropped",
    "stall": "timeout",
    "deadline": "timeout",
}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("step", RECHECK)
def test_a_failure_during_the_recheck(
    w: SimpleNamespace, box: Box, tmp_path: Path, step: str, kind: str
) -> None:
    harness = _stalls(w, box, tmp_path, kind)
    command, after = RECHECK[step]
    proposal = harness.approved(OP, "Old")
    before = box.server.connections
    _arm(harness, command, kind, after)
    if (step, kind) == ("status", "drop_after"):
        # The last answer arrived: the recheck passes and DELETE meets a closed connection.
        result = harness.engine.commit(proposal).outcome
        assert _outcome(result) == ("unknown", ["unknown"], ())
        assert [(s.command, s.status) for s in result.steps] == [("DELETE", "unknown")]
        assert not any(line.startswith("UNSUBSCRIBE") for line in box.writes())
    else:
        with pytest.raises(Exception) as caught:
            harness.engine.commit(proposal)
        assert getattr(caught.value, "code", None) == CODES[kind]
        assert box.writes() == []
        assert harness.audit_lines()[-1]["outcome"] == "not_done"
    assert box.pending(command) == 0
    assert box.server.connections == before + 1
    assert harness.connector.logins == 1


STEPS = [
    ("DELETE", "no", "not_done", "present", ()),
    ("DELETE", "bad", "not_done", "present", ()),
    ("DELETE", "drop_before", "unknown", "unknown", ()),
    ("DELETE", "drop_during", "unknown", "unknown", ()),
    ("DELETE", "drop_after", "unknown", "unknown", ("unsubscribe_failed",)),
    ("DELETE", "stall", "unknown", "unknown", ()),
    ("DELETE", "deadline", "unknown", "unknown", ()),
    ("UNSUBSCRIBE", "no", "done", "deleted", ("unsubscribe_failed",)),
    ("UNSUBSCRIBE", "bad", "done", "deleted", ("unsubscribe_failed",)),
    ("UNSUBSCRIBE", "drop_before", "unknown", "unknown", ("unsubscribe_failed",)),
    ("UNSUBSCRIBE", "drop_during", "unknown", "unknown", ("unsubscribe_failed",)),
    ("UNSUBSCRIBE", "drop_after", "unknown", "unknown", ("read_back_failed",)),
    ("UNSUBSCRIBE", "stall", "unknown", "unknown", ("unsubscribe_failed",)),
    ("UNSUBSCRIBE", "deadline", "unknown", "unknown", ("unsubscribe_failed",)),
]


@pytest.mark.parametrize(("command", "kind", "outcome", "state", "notes"), STEPS)
def test_a_failure_at_each_write_command(
    w: SimpleNamespace,
    box: Box,
    tmp_path: Path,
    command: str,
    kind: str,
    outcome: str,
    state: str,
    notes: tuple[str, ...],
) -> None:
    harness = _stalls(w, box, tmp_path, kind)
    proposal = harness.approved(OP, "Old")
    _arm(harness, command, kind)
    result = _commit(harness, proposal)
    assert _outcome(result) == (outcome, [state], notes)
    sent = [line for line in box.writes() if line.startswith(command)]
    assert len(sent) == 1
    last = harness.audit_lines()[-1]
    assert (last["event"], last["outcome"]) == ("result", outcome)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("step", ["list", "special", "namespace"])
def test_a_failed_read_back(
    w: SimpleNamespace, box: Box, tmp_path: Path, step: str, kind: str
) -> None:
    harness = _stalls(w, box, tmp_path, kind)
    command, after = RECHECK[step]
    after += 2 if command == "LIST" else 1
    proposal = harness.approved(OP, "Old")
    _arm(harness, command, kind, after)
    result = _commit(harness, proposal)
    assert box.pending(command) == 0
    assert box.writes() == WRITES
    if (step, kind) == ("namespace", "drop_after"):
        # The last answer of the read-back arrived.
        assert _outcome(result) == ("done", ["deleted"], ())
    else:
        assert _outcome(result) == ("unknown", ["unknown"], ("read_back_failed",))


def test_a_failed_read_back_after_a_refused_delete_is_not_done(real: Harness, box: Box) -> None:
    proposal = real.approved(OP, "Old")
    box.fail("DELETE", "no")
    box.fail("LIST", "no", after=2)
    result = _commit(real, proposal)
    assert _outcome(result) == ("not_done", ["unknown"], ("read_back_failed",))


def test_an_ok_delete_of_a_folder_still_listed_is_unknown(real: Harness, box: Box) -> None:
    proposal = real.approved(OP, "Old")
    box.script("DELETE", [OK])
    result = _commit(real, proposal)
    assert _outcome(result) == ("unknown", ["present"], ("folder_still_listed",))


def test_a_folder_someone_else_deleted_is_not_done(real: Harness, box: Box) -> None:
    proposal = real.approved(OP, "Old")
    box.before("DELETE", lambda: _vanish(box))
    result = _commit(real, proposal)
    assert _outcome(result) == ("not_done", ["not_listed"], ())


@pytest.mark.parametrize(
    ("verb", "outcome", "state", "steps"),
    [("DELETE", "not_done", "unknown", 0), ("UNSUBSCRIBE", "unknown", "unknown", 1)],
)
def test_a_command_the_guard_refuses(
    real: Harness,
    monkeypatch: pytest.MonkeyPatch,
    verb: str,
    outcome: str,
    state: str,
    steps: int,
) -> None:
    proposal = real.approved(OP, "Old")
    session = real.w.session.WriteSession
    send = session.send

    def refusing(self: Any, step: Any) -> Any:
        if step.verb.value == verb:
            raise real.w.grammar.WriteRefused("out_of_scope")
        return send(self, step)

    monkeypatch.setattr(session, "send", refusing)
    result = real.engine.commit(proposal).outcome
    assert (result.outcome, [f.state for f in result.folders]) == (outcome, [state])
    assert len(result.steps) == steps
    assert "command_not_sent" in result.notes


# -- hostile names -------------------------------------------------------------------------

HOSTILE = ['say "hi"', "back\\slash", "Entw\u00fcrfe & Co", "a\u202eb"]
# A name with a control character is listed as not openable, so no command ever carries it.
CONTROL = ["\x1b[31mred", 'x" (MESSAGES)\r\nDELETE "INBOX']


def _as_literal(box: Box, name: str) -> None:
    """LIST sends the name raw in a literal, control characters and all."""
    listed = box._list
    raw = name.replace("&", "&-").encode("ascii")

    def relisted(*, special: bool) -> Any:
        folder = box.folders.pop(name, None)
        lines = listed(special=special)
        if folder is None:
            return lines
        box.folders[name] = folder
        head = f'* LIST () "/" {{{len(raw)}}}\r\n'.encode()
        return [*lines, head + raw + b"\r\n"]

    box._list = relisted  # type: ignore[method-assign]


@pytest.mark.parametrize(
    ("name", "literal"),
    [(n, False) for n in HOSTILE] + [(n, True) for n in HOSTILE if n.isascii()],
)
def test_a_hostile_server_name(real: Harness, box: Box, name: str, literal: bool) -> None:
    box.add(name)
    if literal:
        _as_literal(box, name)
    proposal = real.propose(OP, display_name(name)[0])
    assert [f.name for f in proposal.folders] == [name]
    assert name not in repr((proposal.facts, proposal.notes))
    real.decide(proposal.proposal_id)

    result = _commit(real, proposal.proposal_id)

    assert result.outcome == "done" and name not in box.folders
    wire = quoted(name)
    assert box.writes() == [f"DELETE {wire}", f"UNSUBSCRIBE {wire}"]
    assert f"STATUS {wire} (MESSAGES UIDNEXT UIDVALIDITY)" in _last_connection(box)
    assert "INBOX" in box.folders
    assert all(line.isprintable() for line in box.commands())


@pytest.mark.parametrize("literal", [False, True])
@pytest.mark.parametrize("name", CONTROL)
def test_a_name_with_a_control_character_is_not_found(
    real: Harness, box: Box, name: str, literal: bool
) -> None:
    box.add(name)
    if literal:
        _as_literal(box, name)
    for asked in (name, display_name(name)[0]):
        assert name not in _not_proposed(real, asked, "not_found")
    assert not any(line.startswith("STATUS") for line in box.commands())
    assert all(line.isprintable() for line in box.commands())
