"""``message_ref``: round trip and rejection of every malformed form (T-14)."""

from __future__ import annotations

import base64

import pytest

from mailferret.server.refs import MAX_REF_CHARS, InvalidRef, MessageRef, decode_ref, encode_ref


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
