"""Read the ``by`` and ``for`` clauses of a ``Received`` value (RFC 5321 §4.4; A§2.6).

Only a value built of recognised forms is read, else ``None`` (fail closed, so ``claimed``):
- the clause word (``by``, ``for``) appears exactly once anywhere, comments and quotes included,
  so text written by the sending side (HELO, MAIL FROM, RCPT TO) cannot supply a second one;
- exactly one top-level ``;``, the date separator the receiving MTA always writes;
- comments are balanced, open after whitespace, close before whitespace, ``)`` or ``;``, and hold
  no ``"``, backslash or ``;``, so sender text cannot change their depth;
- a ``<`` path follows ``for`` and may hold quoted strings; a ``"`` elsewhere is refused.
The scan is linear in the value, which the caller has cut to `L-04`.
"""

from __future__ import annotations

import re

_KEYWORDS = frozenset({"from", "by", "with", "id", "for", "via"})


def _opens_here(text: str, index: int) -> bool:
    """A comment opens at the start, after whitespace or after another opening parenthesis."""
    return index == 0 or text[index - 1].isspace() or text[index - 1] == "("


def _closes_here(text: str, index: int) -> bool:
    """A comment closes before the end, whitespace, ``;`` or another closing parenthesis."""
    after = text[index + 1 : index + 2]
    return not after or after.isspace() or after in ");"


def _tokens(text: str) -> list[str] | None:
    """Tokens before the one top-level ``;`` (none or two of them give ``None``)."""
    tokens: list[str] = []
    current: list[str] = []
    depth = 0
    quoted = False
    angle = False
    escaped = False

    def flush() -> None:
        if current:
            tokens.append("".join(current))
            current.clear()

    for index, char in enumerate(text):
        if escaped:
            escaped = False
            current.append(char)
        elif depth:
            if char in '"\\;':
                return None
            if char == "(" and not _opens_here(text, index):
                return None
            if char == ")" and not _closes_here(text, index):
                return None
            depth += (char == "(") - (char == ")")
        elif quoted:
            current.append(char)
            if char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            elif char == ";":
                return None
        elif angle:
            current.append(char)
            if char == '"':
                quoted = True
            elif char == ">":
                angle = False
            elif char in ";<":
                return None
        elif char == '"':
            return None
        elif char == "(":
            if not _opens_here(text, index):
                return None
            flush()
            depth = 1
        elif char == "<":
            if current or not tokens or tokens[-1].lower() != "for":
                return None
            angle = True
            current.append(char)
        elif char == ";":
            flush()
            if ";" in tokens:
                return None
            tokens.append(";")
        elif char.isspace():
            flush()
        else:
            current.append(char)
    if depth or quoted or angle or escaped:
        return None
    flush()
    if ";" not in tokens:
        return None
    return tokens[: tokens.index(";")]


def _argument(text: str, keyword: str) -> str | None:
    """The token after the only ``keyword``, which must also be the only such word anywhere.

    The word count covers comments, quotes and paths too: sender text that hides the real
    clause or supplies a second one leaves two, whatever it does to the nesting.
    """
    if len(re.findall(rf"\b{keyword}\b", text, re.IGNORECASE)) != 1:
        return None
    tokens = _tokens(text)
    if tokens is None:
        return None
    positions = [i for i, token in enumerate(tokens) if token.lower() == keyword]
    if len(positions) != 1 or positions[0] + 1 >= len(tokens):
        return None
    return tokens[positions[0] + 1]


def received_by(text: str) -> str | None:
    """The host after the only top-level ``by``, or ``None``."""
    host = _argument(text, "by")
    if host is None or host[0] == "<" or host.lower() in _KEYWORDS:
        return None
    return host


def received_for(text: str) -> str | None:
    """The address after the only top-level ``for``, or ``None``; unbracketed or in ``<>``."""
    path = _argument(text, "for")
    if path is None:
        return None
    if path.startswith("<"):
        if not path.endswith(">"):
            return None
        path = path[1:-1]
    return path if "@" in path and path.isprintable() else None
