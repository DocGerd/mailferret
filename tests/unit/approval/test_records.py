from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta

import pytest

from mailferret.approval import ApprovalError, decision_binds, is_valid_id, new_id
from mailferret.approval.records import (
    decode_decision,
    decode_proposal,
    encode_decision,
    encode_proposal,
    require_id,
    sha256_hex,
)
from mailferret.limits import MAX_PROPOSAL_FILE_BYTES
from tests.unit.approval.helpers import ID_A, ID_B, T0, make_decision, make_proposal


def reason(call: object) -> str:
    assert callable(call)
    with pytest.raises(ApprovalError) as info:
        call()
    return info.value.reason


BAD_IDS = [
    "",
    "..",
    ".",
    "../" + "a" * 13,
    "0123456789abcde",
    "0123456789abcdef0",
    "0123456789ABCDEF",
    "0123456789abcdef\n",
    "\n0123456789abcdef",
    "0123456789abcde/",
    "0123456789abcde\\",
    "٠١٢٣٤٥٦٧٨٩٠١٢٣٤٥",
    "0123456789abcdeg",
    "0123456789abcde\0",
    " 0123456789abcdef",
]


@pytest.mark.parametrize("value", BAD_IDS)
def test_an_id_of_another_form_is_refused(value: str) -> None:
    assert not is_valid_id(value)
    assert reason(lambda: require_id(value)) == "invalid_id"


def test_an_id_is_sixteen_lowercase_hex_digits() -> None:
    assert is_valid_id(ID_A)
    assert all(is_valid_id(new_id()) for _ in range(20))
    assert len({new_id() for _ in range(50)}) == 50
    assert not is_valid_id(None)
    assert not is_valid_id(1234567890123456)


def test_a_proposal_round_trips_and_is_bound_to_the_bytes() -> None:
    proposal = make_proposal()
    data = encode_proposal(proposal)
    stored = decode_proposal(data, expected_id=ID_A)
    assert stored.proposal == proposal
    assert stored.raw == data
    assert stored.sha256 == sha256_hex(data)
    assert encode_proposal(proposal) == data


def test_the_bytes_are_canonical_ascii() -> None:
    data = encode_proposal(make_proposal(preview={"name": "Entw\u00fcrfe \U0001f600"}))
    assert data.isascii()
    assert b"\n" not in data
    assert decode_proposal(data, expected_id=ID_A).proposal.preview == {
        "name": "Entw\u00fcrfe \U0001f600"
    }


def test_an_edited_proposal_has_another_hash() -> None:
    a = encode_proposal(make_proposal())
    b = encode_proposal(make_proposal(preview={"summary": "Move 3 messages"}))
    decision = make_decision(sha=sha256_hex(a))
    assert decision_binds(decision, sha256_hex(a))
    assert not decision_binds(decision, sha256_hex(b))


def test_a_decision_round_trips() -> None:
    decision = make_decision()
    data = encode_decision(decision)
    stored = decode_decision(data, expected_id=ID_A)
    assert stored.decision == decision
    assert stored.raw == data


def raw_proposal(**changes: object) -> bytes:
    document: dict[str, object] = json.loads(encode_proposal(make_proposal()))
    for key, value in changes.items():
        if value is KeyError:
            del document[key]
        else:
            document[key] = value
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode()


def raw_decision(**changes: object) -> bytes:
    document: dict[str, object] = json.loads(encode_decision(make_decision()))
    for key, value in changes.items():
        if value is KeyError:
            del document[key]
        else:
            document[key] = value
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode()


def test_the_helpers_alone_reproduce_the_canonical_bytes() -> None:
    assert raw_proposal() == encode_proposal(make_proposal())
    assert raw_decision() == encode_decision(make_decision())


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (raw_proposal(format=2), "format"),
        (raw_proposal(format=True), "format"),
        (raw_proposal(format="1"), "format"),
        (raw_proposal(format=1.0), "format"),
        (raw_proposal(format=KeyError), "format"),
        (raw_proposal(extra=1), "fields"),
        (raw_proposal(preview=KeyError), "fields"),
        (raw_proposal(targets=KeyError), "fields"),
        (raw_proposal(id=ID_B), "id_mismatch"),
        (raw_proposal(id="short"), "id_mismatch"),
        (raw_proposal(id=5), "fields"),
        (raw_proposal(operation="Move"), "fields"),
        (raw_proposal(operation=""), "fields"),
        (raw_proposal(account="A B"), "fields"),
        (raw_proposal(targets=[]), "fields"),
        (raw_proposal(preview="x"), "fields"),
        (raw_proposal(created_at="2026-12-18T12:00:00+00:00"), "fields"),
        (raw_proposal(created_at="2026-1-1T00:00:00Z"), "fields"),
        (raw_proposal(created_at=5), "fields"),
        (raw_proposal(expires_at="2026-12-18T12:00:00Z"), "fields"),
        (raw_proposal(expires_at="2026-12-18T11:59:00Z"), "fields"),
        (b"", "malformed"),
        (b"[]", "malformed"),
        (b"null", "malformed"),
        (b"{", "malformed"),
        (b"\xff\xfe{}", "malformed"),
        (b"\xef\xbb\xbf" + raw_proposal(), "malformed"),
        (raw_proposal() + b"\n", "malformed"),
        (raw_proposal() + b" {}", "malformed"),
        (raw_proposal().replace(b'"account":', b'"account": '), "malformed"),
        (raw_proposal().replace(b'"id":"', b'"id":"0123456789abcdef","id":"', 1), "malformed"),
        (raw_proposal().replace(b'"format":1', b'"format":NaN'), "malformed"),
        (raw_proposal(preview={"n": float("inf")}), "malformed"),
        (b'{"format":1' + b"[" * 100000, "malformed"),
        (
            raw_proposal(preview={"a": [[]] * 3}).replace(b"[[],[],[]]", b"[ [],[],[] ]"),
            "malformed",
        ),
    ],
)
def test_a_proposal_that_is_not_exactly_the_format_is_refused(data: bytes, expected: str) -> None:
    assert reason(lambda: decode_proposal(data, expected_id=ID_A)) == expected


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (raw_decision(decision="maybe"), "fields"),
        (raw_decision(decision=True), "fields"),
        (raw_decision(decision="Approved"), "fields"),
        (raw_decision(proposal_sha256="0" * 63), "fields"),
        (raw_decision(proposal_sha256="A" * 64), "fields"),
        (raw_decision(proposal_sha256=KeyError), "fields"),
        (raw_decision(id=ID_B), "id_mismatch"),
        (raw_decision(format=2), "format"),
        (raw_decision(extra="x"), "fields"),
        (raw_decision(decided_at="yesterday"), "fields"),
        (raw_proposal(), "fields"),
        (b"", "malformed"),
    ],
)
def test_a_decision_that_is_not_exactly_the_format_is_refused(data: bytes, expected: str) -> None:
    assert reason(lambda: decode_decision(data, expected_id=ID_A)) == expected


def test_a_decoder_refuses_a_bad_expected_id_before_parsing() -> None:
    data = encode_proposal(make_proposal())
    assert reason(lambda: decode_proposal(data, expected_id="../x")) == "invalid_id"
    assert reason(lambda: decode_decision(data, expected_id="")) == "invalid_id"


def padded_proposal(extra: int) -> bytes:
    base = len(encode_proposal(make_proposal(preview={"pad": ""})))
    return encode_proposal(
        make_proposal(preview={"pad": "a" * (MAX_PROPOSAL_FILE_BYTES - base + extra)})
    )


def test_l98_a_proposal_of_exactly_the_limit_is_kept_and_one_byte_more_fails() -> None:
    at_limit = padded_proposal(0)
    assert len(at_limit) == MAX_PROPOSAL_FILE_BYTES
    assert decode_proposal(at_limit, expected_id=ID_A).proposal.id == ID_A
    assert reason(lambda: padded_proposal(1)) == "too_large"
    assert reason(lambda: decode_proposal(at_limit + b" ", expected_id=ID_A)) == "too_large"


def test_a_preview_is_never_cut() -> None:
    proposal = make_proposal(preview={"pad": "a" * MAX_PROPOSAL_FILE_BYTES})
    assert reason(lambda: encode_proposal(proposal)) == "too_large"


@pytest.mark.parametrize(
    "changes",
    [
        {"id": "x"},
        {"operation": "Bad op"},
        {"account": "UPPER"},
        {"expires_at": T0},
        {"created_at": T0.replace(tzinfo=None)},
        {"created_at": T0 + timedelta(microseconds=1), "expires_at": T0 + timedelta(seconds=9)},
    ],
)
def test_a_record_is_validated_on_construction(changes: dict[str, object]) -> None:
    proposal = make_proposal()
    assert reason(lambda: replace(proposal, **changes)) in {"invalid_id", "invalid_record"}


def test_a_json_value_that_cannot_be_encoded_is_malformed() -> None:
    proposal = make_proposal(preview={"n": float("nan")})
    assert reason(lambda: encode_proposal(proposal)) == "malformed"
    deep: dict[str, object] = {}
    node = deep
    for _ in range(200_000):
        child: dict[str, object] = {}
        node["k"] = child
        node = child
    assert reason(lambda: encode_proposal(make_proposal(preview=deep))) == "malformed"
