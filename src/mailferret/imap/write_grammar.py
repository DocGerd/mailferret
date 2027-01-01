"""Write commands, the scope of one approved plan and the response codes read from them (A§6).

Pure. Anything not recognised is refused, or for a response code read as absent.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final, Literal

from imapclient.imap_utf7 import decode as decode_utf7  # type: ignore[import-untyped]
from imapclient.imap_utf7 import encode as encode_utf7

from mailferret.imap import grammar
from mailferret.imap.errors import ReadOnlyViolation
from mailferret.limits import (
    MAX_CREATE_FOLDER_LEVELS,
    WRITE_MAX_MESSAGES_CEILING,
    WRITE_MAX_RENAME_FOLDERS_CEILING,
)

MAX_UID: Final = 2**32 - 1

WriteReason = Literal[
    "malformed", "out_of_scope", "not_begun", "source_not_writable", "dependency_unmet"
]

_MESSAGES: Final[dict[WriteReason, str]] = {
    "malformed": "it is not a write command of the grammar",
    "out_of_scope": "it is not the next command of the approved plan",
    "not_begun": "writing has not begun",
    "source_not_writable": "the source folder is not selected for writing",
    "dependency_unmet": "the command it depends on has not succeeded",
}


class WriteRefused(ReadOnlyViolation):
    """Raised before a byte is sent; never carries the line."""

    def __init__(self, write_reason: WriteReason) -> None:
        super().__init__("verb_not_allowed")
        self.args = (f"a write command was refused: {_MESSAGES[write_reason]}",)
        self.write_reason: WriteReason = write_reason


SpecialUse = Literal["archive", "drafts", "sent"]
# RFC 6154; the only attributes a CREATE may ask for.
SPECIAL_USES: Final[Mapping[str, str]] = MappingProxyType(
    {"archive": "\\Archive", "drafts": "\\Drafts", "sent": "\\Sent"}
)


class WriteVerb(Enum):
    MOVE = "UID MOVE"
    COPY = "UID COPY"
    STORE_DELETED = r"UID STORE +FLAGS.SILENT (\Deleted)"
    EXPUNGE = "UID EXPUNGE"
    CREATE = "CREATE"
    DELETE = "DELETE"
    RENAME = "RENAME"
    SUBSCRIBE = "SUBSCRIBE"
    UNSUBSCRIBE = "UNSUBSCRIBE"


@dataclass(frozen=True)
class Step:
    """One exact write command. ``after`` is the index of the step that must have succeeded."""

    verb: WriteVerb
    name: str | None = None
    uids: tuple[int, ...] = ()
    after: int | None = None
    use: str | None = None
    """A key of ``SPECIAL_USES``; only on the last ``CREATE``."""
    new_name: str | None = None
    """The second name of a ``RENAME``."""


def wire_name(name: str) -> bytes:
    """The modified UTF-7 form of ``name``, unquoted; ``ValueError`` if it has no exact one."""
    if type(name) is not str or not name:
        raise ValueError("a folder name must be a non-empty str")
    try:
        encoded: bytes = encode_utf7(name)
        exact = decode_utf7(encoded) == name
    except UnicodeError:
        exact = False
    if not exact or any(byte < 0x20 or byte > 0x7E for byte in encoded):
        raise ValueError("a folder name that cannot be sent")
    return encoded


def _folder_key(name: str) -> bytes:
    """Equal for two names of one folder: ``INBOX`` ignores ASCII case (RFC 3501 5.1)."""
    encoded = wire_name(name)
    return b"INBOX" if encoded.upper() == b"INBOX" else encoded


def _is_number(value: object) -> bool:
    return type(value) is int and 1 <= value <= MAX_UID


def _move_steps(target: str, uids: tuple[int, ...]) -> tuple[Step, ...]:
    return (Step(WriteVerb.MOVE, target, uids),)


def _copy_delete_steps(target: str, uids: tuple[int, ...]) -> tuple[Step, ...]:
    return (
        Step(WriteVerb.COPY, target, uids),
        Step(WriteVerb.STORE_DELETED, None, uids, after=0),
        Step(WriteVerb.EXPUNGE, None, uids, after=1),
    )


def _create_steps(names: Sequence[str], use: str | None) -> tuple[Step, ...]:
    steps: list[Step] = []
    for level, name in enumerate(names):
        parent = 2 * (level - 1) if level else None
        last = level == len(names) - 1
        steps.append(Step(WriteVerb.CREATE, name, after=parent, use=use if last else None))
        steps.append(Step(WriteVerb.SUBSCRIBE, name, after=2 * level))
    return tuple(steps)


def _delete_steps(name: str) -> tuple[Step, ...]:
    return (Step(WriteVerb.DELETE, name), Step(WriteVerb.UNSUBSCRIBE, name, after=0))


def _rename_steps(source: str, target: str, subscribed: Sequence[str]) -> tuple[Step, ...]:
    """Each subscription step depends on the ``RENAME`` alone: a refused one blocks no other."""
    return (
        Step(WriteVerb.RENAME, source, new_name=target),
        *(Step(WriteVerb.SUBSCRIBE, target + old[len(source) :], after=0) for old in subscribed),
        *(Step(WriteVerb.UNSUBSCRIBE, old, after=0) for old in subscribed),
    )


@dataclass(frozen=True)
class WriteScope:
    """The write commands of one approved plan, in order; only the shapes of the plans exist.

    ``source`` and ``target_uidvalidity`` belong to a move, and to nothing else.
    """

    steps: tuple[Step, ...]
    source: str | None = None
    target_uidvalidity: int | None = None

    @classmethod
    def move(
        cls, source: str, target: str, uids: Iterable[int], *, target_uidvalidity: int
    ) -> WriteScope:
        return cls(_move_steps(target, tuple(sorted(uids))), source, target_uidvalidity)

    @classmethod
    def copy_delete(
        cls, source: str, target: str, uids: Iterable[int], *, target_uidvalidity: int
    ) -> WriteScope:
        """The fallback without ``MOVE``: copy, flag ``\\Deleted``, expunge those UIDs."""
        return cls(_copy_delete_steps(target, tuple(sorted(uids))), source, target_uidvalidity)

    @classmethod
    def create(cls, names: Sequence[str], use: str | None = None) -> WriteScope:
        """``names``: the full name of every missing level, top first; ``use``: of the last."""
        return cls(_create_steps(names, use))

    @classmethod
    def delete(cls, name: str) -> WriteScope:
        return cls(_delete_steps(name))

    @classmethod
    def rename(cls, source: str, target: str, subscribed: Sequence[str] = ()) -> WriteScope:
        """``subscribed``: the old names, of the affected folders, that are subscribed."""
        return cls(_rename_steps(source, target, subscribed))

    def __post_init__(self) -> None:
        if type(self.steps) is not tuple or not self.steps:
            raise ValueError("a scope needs steps")
        first = self.steps[0]
        if first.verb in (WriteVerb.MOVE, WriteVerb.COPY):
            expected = self._checked_move(first)
        elif self.source is not None or self.target_uidvalidity is not None:
            raise ValueError("only a move has a source and a target UIDVALIDITY")
        elif first.verb is WriteVerb.CREATE:
            expected = self._checked_create()
        elif first.verb is WriteVerb.DELETE:
            wire_name(first.name or "")
            expected = _delete_steps(first.name or "")
        elif first.verb is WriteVerb.RENAME:
            expected = self._checked_rename(first)
        else:
            raise ValueError("not a plan shape")
        if self.steps != expected or any(
            type(uid) is not int for step in self.steps for uid in step.uids
        ):
            raise ValueError("not a plan shape")

    def _checked_move(self, first: Step) -> tuple[Step, ...]:
        source, target, uids = self.source, first.name, first.uids
        if source is None or target is None or not _is_number(self.target_uidvalidity):
            raise ValueError("a move needs a source, a target and the target's UIDVALIDITY")
        if _folder_key(source) == _folder_key(target):
            raise ValueError("the target is the source")
        if type(uids) is not tuple or not uids or not all(_is_number(uid) for uid in uids):
            raise ValueError("a move needs UIDs")
        if len(set(uids)) != len(uids) or len(uids) > WRITE_MAX_MESSAGES_CEILING:
            raise ValueError("repeated UIDs, or more than L-94")
        if first.verb is WriteVerb.MOVE:
            return _move_steps(target, uids)
        return _copy_delete_steps(target, uids)

    def _checked_create(self) -> tuple[Step, ...]:
        creates = [step for step in self.steps if step.verb is WriteVerb.CREATE]
        names = [step.name or "" for step in creates]
        if not 1 <= len(names) <= MAX_CREATE_FOLDER_LEVELS:
            raise ValueError("levels outside L-100")
        for name in names:
            wire_name(name)
        for parent, child in itertools.pairwise(names):
            if len(child) <= len(parent) or not child.startswith(parent):
                raise ValueError("each level must lie below the one before")
        use = creates[-1].use
        if use is not None and (type(use) is not str or use not in SPECIAL_USES):
            raise ValueError("not a special use")
        return _create_steps(names, use)

    def _checked_rename(self, first: Step) -> tuple[Step, ...]:
        source, target = first.name or "", first.new_name or ""
        subscribed = [s.name or "" for s in self.steps if s.verb is WriteVerb.UNSUBSCRIBE]
        if len(subscribed) > WRITE_MAX_RENAME_FOLDERS_CEILING:
            raise ValueError("more than L-104")
        if len(set(subscribed)) != len(subscribed):
            raise ValueError("a repeated folder")
        keys = [_folder_key(source), _folder_key(target)]
        if keys[0] == keys[1]:
            raise ValueError("the target is the source")
        for old in subscribed:
            keys.append(_folder_key(old))
            if not old.startswith(source):
                raise ValueError("a folder that does not move along")
            keys.append(_folder_key(target + old[len(source) :]))
        if b"INBOX" in keys:
            raise ValueError("INBOX is not renamed")
        return _rename_steps(source, target, subscribed)


_SELECT: Final = "SELECT"
_NAMED_VERBS: Final = (
    WriteVerb.CREATE,
    WriteVerb.DELETE,
    WriteVerb.SUBSCRIBE,
    WriteVerb.UNSUBSCRIBE,
)
_UID_WRITE: Final = frozenset({"MOVE", "COPY", "STORE", "EXPUNGE"})
_PLAIN_WRITE: Final = frozenset(
    {_SELECT, WriteVerb.RENAME.value, *(verb.value for verb in _NAMED_VERBS)}
)
# Dispatched to the strict write grammar; EXAMINE is only there to be refused.
_STRICT: Final = _PLAIN_WRITE | _UID_WRITE | {"EXAMINE"}

_ASTRING: Final = (
    rb"""("(?:[^"\\\x00-\x1f\x7f-\xff]|\\["\\])*"|[A-Za-z0-9!#$&'+,\-./:;<=>?@^_`|~]+)"""
)
_UIDS: Final = rb"([1-9][0-9]{0,9}(?:,[1-9][0-9]{0,9})*)"
_NAMED_LINE: Final = re.compile(
    rb"(SELECT|CREATE|DELETE|SUBSCRIBE|UNSUBSCRIBE) " + _ASTRING,
)
_CREATE_USE_LINE: Final = re.compile(
    rb"CREATE " + _ASTRING + rb" \(USE \((\\Archive|\\Drafts|\\Sent)\)\)"
)
_RENAME_LINE: Final = re.compile(rb"RENAME " + _ASTRING + rb" " + _ASTRING)
_TRANSFER_LINE: Final = re.compile(rb"(UID MOVE|UID COPY) " + _UIDS + rb" " + _ASTRING)
_STORE_LINE: Final = re.compile(rb"UID STORE " + _UIDS + rb" \+FLAGS\.SILENT \(\\Deleted\)")
_EXPUNGE_UIDS_LINE: Final = re.compile(rb"UID EXPUNGE " + _UIDS)


@dataclass(frozen=True)
class WriteLine:
    """A parsed ``SELECT`` or write command; ``verb`` is None for ``SELECT``."""

    verb: WriteVerb | None
    name: bytes | None = None
    uids: tuple[int, ...] = ()
    use: str | None = None
    new_name: bytes | None = None


def _unquote(token: bytes) -> bytes:
    if token.startswith(b'"'):
        return re.sub(rb"\\(.)", rb"\1", token[1:-1])
    return token


def _uid_list(token: bytes) -> tuple[int, ...]:
    if token.count(b",") >= WRITE_MAX_MESSAGES_CEILING:
        raise WriteRefused("malformed")
    uids = tuple(int(part) for part in token.split(b","))
    if len(set(uids)) != len(uids) or max(uids) > MAX_UID:
        raise WriteRefused("malformed")
    return uids


def parse_write(data: bytes, tag: bytes) -> WriteLine | None:
    """The write command of an armed line, or None if the line is for the read grammar."""
    if not data.startswith(tag + b" "):
        raise ReadOnlyViolation("foreign_tag")
    line = grammar.split_line(data)
    rest = line.content[len(tag) + 1 :]
    words = rest.split(b" ", 2)
    verb = words[0].upper().decode("ascii")
    if verb == "UID" and len(words) > 1:
        verb = words[1].upper().decode("ascii")
        strict = verb in _UID_WRITE
    else:
        strict = verb in _STRICT
    if not strict:
        return None
    if not line.terminated:
        raise WriteRefused("malformed")
    if match := _NAMED_LINE.fullmatch(rest):
        word = match[1].decode("ascii")
        return WriteLine(None if word == _SELECT else WriteVerb(word), _unquote(match[2]))
    if match := _CREATE_USE_LINE.fullmatch(rest):
        attribute = match[2].decode("ascii")
        use = next(key for key, value in SPECIAL_USES.items() if value == attribute)
        return WriteLine(WriteVerb.CREATE, _unquote(match[1]), use=use)
    if match := _RENAME_LINE.fullmatch(rest):
        old, new = _unquote(match[1]), _unquote(match[2])
        if b"INBOX" in (old.upper(), new.upper()):
            raise WriteRefused("malformed")
        return WriteLine(WriteVerb.RENAME, old, new_name=new)
    if match := _TRANSFER_LINE.fullmatch(rest):
        verb_value = WriteVerb(match[1].decode("ascii"))
        return WriteLine(verb_value, _unquote(match[3]), _uid_list(match[2]))
    if match := _STORE_LINE.fullmatch(rest):
        return WriteLine(WriteVerb.STORE_DELETED, uids=_uid_list(match[1]))
    if match := _EXPUNGE_UIDS_LINE.fullmatch(rest):
        return WriteLine(WriteVerb.EXPUNGE, uids=_uid_list(match[1]))
    raise WriteRefused("malformed")


class WritePolicy(grammar.ReadPolicy):
    """The command policy of a write connection: the read grammar without ``EXAMINE``, plus
    ``SELECT`` and the write grammar. ``WRITE_POLICY`` is its one instance.

    What may be sent when is the write guard's, per connection.
    """

    __slots__ = ()

    @staticmethod
    def vet_name(name: str, first_arg: object) -> None:
        verb = name.upper()
        if verb == "EXAMINE":
            raise WriteRefused("out_of_scope")
        if verb in _PLAIN_WRITE or (verb == "UID" and str(first_arg).upper() in _UID_WRITE):
            return
        grammar.vet_name(name, first_arg)

    @staticmethod
    def parse_armed(data: bytes, tag: bytes) -> grammar.Command:
        command = parse_write(data, tag)
        if command is None:
            return grammar.parse_armed(data, tag)
        if command.verb is None:
            return grammar.Command(_SELECT, False, None, True)
        words = command.verb.value.split(" ")
        uid = words[0] == "UID"
        return grammar.Command(words[1] if uid else words[0], uid, None, True)


WRITE_POLICY: Final = WritePolicy()


# RFC 3501, RFC 5530 and RFC 6154; nothing else the server writes is passed on.
SERVER_CODES: Final = frozenset(
    {
        "ALERT",
        "BADCHARSET",
        "CAPABILITY",
        "PARSE",
        "PERMANENTFLAGS",
        "READ-ONLY",
        "READ-WRITE",
        "TRYCREATE",
        "UIDNEXT",
        "UIDVALIDITY",
        "UNSEEN",
        "UNAVAILABLE",
        "AUTHENTICATIONFAILED",
        "AUTHORIZATIONFAILED",
        "EXPIRED",
        "PRIVACYREQUIRED",
        "CONTACTADMIN",
        "NOPERM",
        "INUSE",
        "EXPUNGEISSUED",
        "CORRUPTION",
        "SERVERBUG",
        "CLIENTBUG",
        "CANNOT",
        "LIMIT",
        "OVERQUOTA",
        "ALREADYEXISTS",
        "NONEXISTENT",
        "USEATTR",
    }
)

# Loose on purpose: whatever looks like a code is then read strictly or counted against.
_LOOSE_CODE: Final = re.compile(rb"([^ ]+) +(OK|NO|BAD) +\[ *([A-Za-z0-9-]{1,32})", re.IGNORECASE)
_FAILURE_CODE: Final = re.compile(rb"([^ ]+) (?:NO|BAD) \[([A-Za-z0-9-]{1,32})[\] ]")
_COPYUID: Final = re.compile(
    rb"([^ ]+) OK \[COPYUID ([1-9][0-9]{0,9}) ([0-9:,]+) ([0-9:,]+)\](?: |\Z)", re.IGNORECASE
)
_UID_RANGE: Final = re.compile(rb"([1-9][0-9]{0,9})(?::([1-9][0-9]{0,9}))?")


def _loose_code(line: bytes, tag: bytes) -> tuple[bytes, bytes] | None:
    """``(status, code)`` of an untagged response or of the completion of ``tag``."""
    match = _LOOSE_CODE.match(line)
    if match is None or match[1] not in (b"*", tag):
        return None
    return match[2].upper(), match[3].upper()


def is_read_only(line: bytes, tag: bytes) -> bool:
    found = _loose_code(line, tag)
    return found is not None and found[1] == b"READ-ONLY"


def failure_code(line: bytes, tag: bytes) -> str | None:
    """The code of a tagged ``NO`` or ``BAD``, if it is one of ``SERVER_CODES``."""
    match = _FAILURE_CODE.match(line)
    if match is None or match[1] != tag:
        return None
    code = match[2].upper().decode("ascii")
    return code if code in SERVER_CODES else None


@dataclass(frozen=True)
class CopyUid:
    """The three fields of a ``COPYUID`` code as sent; None fields mark an unreadable one."""

    validity: bytes | None = None
    source: bytes | None = None
    target: bytes | None = None


def copyuid_of(line: bytes, tag: bytes) -> CopyUid | None:
    """None if the line carries no ``COPYUID``."""
    found = _loose_code(line, tag)
    if found != (b"OK", b"COPYUID"):
        return None
    match = _COPYUID.match(line)
    if match is None or match[1] not in (b"*", tag):
        return CopyUid()
    return CopyUid(match[2], match[3], match[4])


def _expand(uid_set: bytes, bound: int) -> list[int] | None:
    """The UIDs of a set in order, or None if it is malformed or longer than ``bound``."""
    if uid_set.count(b",") >= bound:
        return None
    found: list[int] = []
    for part in uid_set.split(b","):
        match = _UID_RANGE.fullmatch(part)
        if match is None:
            return None
        first = int(match[1])
        last = int(match[2]) if match[2] is not None else first
        if last < first or last > MAX_UID or len(found) + last - first + 1 > bound:
            return None
        found += range(first, last + 1)
    return found


def read_copyuid(
    code: CopyUid, *, approved: frozenset[int], uidvalidity: int
) -> dict[int, int] | None:
    """Source UID to target UID (A§2.5.6), or None for a malformed code."""
    if code.validity is None or code.source is None or code.target is None:
        return None
    if int(code.validity) != uidvalidity:
        return None
    bound = 2 * len(approved)
    sources, targets = _expand(code.source, bound), _expand(code.target, bound)
    if sources is None or targets is None or len(sources) != len(targets):
        return None
    forward: dict[int, int] = {}
    backward: dict[int, int] = {}
    for source, target in zip(sources, targets, strict=True):
        if (
            source not in approved
            or forward.setdefault(source, target) != target
            or backward.setdefault(target, source) != source
        ):
            return None
    return forward
