"""``message_ref``: ``account:folder:uidvalidity:uid`` as base64url (A§2.3, T-14).

A folder name may contain ``:``, so the account is split from the left and the two numbers from
the right. A ref is model input: its size is capped before decoding and every part is checked.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass
from typing import Final

from mailferret.config.schema import ACCOUNT_ID_PATTERN
from mailferret.limits import MAX_REF_CHARS
from mailferret.query.windows import MAX_UID

_ACCOUNT: Final = re.compile(ACCOUNT_ID_PATTERN)
_NUMBER: Final = re.compile(r"[1-9][0-9]{0,9}")
_ALPHABET: Final = re.compile(r"[A-Za-z0-9_-]+")


class InvalidRef(ValueError):
    """The text is fixed; it never repeats the ref."""

    def __init__(self) -> None:
        super().__init__("the message_ref is not valid")


@dataclass(frozen=True, slots=True)
class MessageRef:
    account: str
    folder: str
    uidvalidity: int
    uid: int


def encode_ref(ref: MessageRef) -> str:
    """The ref text; a ref `decode_ref` would refuse as too long is never made (`L-41`)."""
    raw = f"{ref.account}:{ref.folder}:{ref.uidvalidity}:{ref.uid}".encode()
    text = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
    if len(text) > MAX_REF_CHARS:
        raise InvalidRef
    return text


def decode_ref(text: str) -> MessageRef:
    if not isinstance(text, str) or not 0 < len(text) <= MAX_REF_CHARS:
        raise InvalidRef
    if not _ALPHABET.fullmatch(text):
        raise InvalidRef
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        raise InvalidRef from None
    account, sep, rest = raw.partition(":")
    parts = rest.rsplit(":", 2)
    if not sep or len(parts) != 3:
        raise InvalidRef
    folder, uidvalidity, uid = parts
    if not (_ACCOUNT.fullmatch(account) and folder):
        raise InvalidRef
    if not (_NUMBER.fullmatch(uidvalidity) and _NUMBER.fullmatch(uid)):
        raise InvalidRef
    if int(uidvalidity) > MAX_UID or int(uid) > MAX_UID:
        raise InvalidRef
    return MessageRef(account, folder, int(uidvalidity), int(uid))
