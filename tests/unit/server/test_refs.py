"""``message_ref``: round trip and rejection of every malformed form (T-14)."""

from __future__ import annotations

import base64

import pytest

from mailferret.config.schema import ACCOUNT_ID_PATTERN
from mailferret.limits import MAX_FOLDER_NAME_BYTES, MAX_REF_CHARS
from mailferret.query.windows import MAX_UID
from mailferret.server.refs import InvalidRef, MessageRef, decode_ref, encode_ref


@pytest.mark.parametrize(
    "ref",
    [
        MessageRef("personal", "INBOX", 7, 42),
        MessageRef("a", "Archive/2024", 1, 1),
        MessageRef("a-b_c", "odd:name:with:colons", 4294967295, 4294967295),
        MessageRef("a", "Entwürfe ☃", 12, 3),
    ],
)
def test_a_ref_round_trips(ref: MessageRef) -> None:
    text = encode_ref(ref)
    assert text.isascii() and "=" not in text
    assert decode_ref(text) == ref


def _b64(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode()).rstrip(b"=").decode()


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not base64!",
        "A" * (MAX_REF_CHARS + 1),
        _b64("INBOX:7:42"),
        _b64("Acct:INBOX:7:42"),
        _b64("a::7:42"),
        _b64("a:INBOX:0:42"),
        _b64("a:INBOX:7:0"),
        _b64("a:INBOX:07:42"),
        _b64("a:INBOX:7:x"),
        _b64("a:INBOX:4294967296:1"),
        _b64("a:INBOX:7:4294967296"),
        _b64("a:INBOX:-7:1"),
        base64.urlsafe_b64encode(b"\xff\xfe").decode(),
        _b64("a:INBOX:7:42") + "+/",
    ],
)
def test_a_malformed_ref_is_rejected_with_a_fixed_text(text: str) -> None:
    with pytest.raises(InvalidRef) as info:
        decode_ref(text)
    assert text[:20] not in str(info.value) or not text


def _longest_account() -> str:
    """The longest id the config accepts."""
    text = ACCOUNT_ID_PATTERN
    length = int(text[text.rindex(",") + 1 : text.rindex("}")]) + 1
    return "a" * length


def test_a_ref_for_the_longest_account_and_a_capped_name_fits_the_ref_ceiling() -> None:
    name = "\U0001f4c1" * (MAX_FOLDER_NAME_BYTES // 4)
    assert len(name.encode()) == MAX_FOLDER_NAME_BYTES
    ref = MessageRef(_longest_account(), name, MAX_UID, MAX_UID)
    text = encode_ref(ref)
    assert len(text) <= MAX_REF_CHARS
    assert decode_ref(text) == ref


def test_the_ref_ceiling_has_room_to_spare_over_the_name_cap() -> None:
    raw = len(_longest_account()) + 1 + MAX_FOLDER_NAME_BYTES + len(f":{MAX_UID}:{MAX_UID}")
    assert -(-raw * 4 // 3) <= MAX_REF_CHARS


def test_a_ref_longer_than_the_ceiling_is_never_made() -> None:
    too_long = MessageRef("a", "x" * MAX_REF_CHARS, 1, 1)
    with pytest.raises(InvalidRef):
        encode_ref(too_long)


def test_every_ref_that_is_made_decodes() -> None:
    edge = MessageRef("a", "x" * (MAX_REF_CHARS * 3 // 4 - 12), 1, 1)
    assert decode_ref(encode_ref(edge)) == edge
