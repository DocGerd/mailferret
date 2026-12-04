"""Read the ``by`` and ``for`` clauses of a ``Received`` value (RFC 5321 §4.4; A§2.6).

Only a value built of recognised forms is read: top-level tokens, balanced comments, and
quoted strings only inside an angle-bracket path. An open comment, quote or path at the end,
a ``;`` inside one, or a ``"`` outside a path gives ``None`` (fail closed), so text written by
the sending side (HELO, reverse DNS) can never open a span that hides or supplies a clause.
A clause that appears twice also yields ``None``. The scan is linear in the value, which the
caller has cut to `L-04`.
"""

from __future__ import annotations

_KEYWORDS = frozenset({"from", "by", "with", "id", "for", "via"})


def _tokens(text: str) -> list[str] | None:
    """Top-level whitespace-separated tokens up to the first top-level ``;``, else ``None``."""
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

    for char in text:
        if escaped:
            escaped = False
            if depth == 0:
                current.append(char)
        elif depth:
            if char == "\\":
                escaped = True
            else:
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
            elif char == ";":
                return None
        elif char == '"':
            return None
        elif char == "(":
            flush()
            depth = 1
        elif char == "<":
            angle = True
            current.append(char)
        elif char == ";":
            break
        elif char.isspace():
            flush()
        else:
            current.append(char)
    if depth or quoted or angle or escaped:
        return None
    flush()
    return tokens


def _argument(tokens: list[str] | None, keyword: str) -> str | None:
    if tokens is None:
        return None
    positions = [i for i, token in enumerate(tokens) if token.lower() == keyword]
    if len(positions) != 1 or positions[0] + 1 >= len(tokens):
        return None
    return tokens[positions[0] + 1]


def received_by(text: str) -> str | None:
    """The host after the only top-level ``by``, or ``None``."""
    host = _argument(_tokens(text), "by")
    if host is None or host[0] == "<" or host.lower() in _KEYWORDS:
        return None
    return host


def received_for(text: str) -> str | None:
    """The address after the only top-level ``for``, or ``None``; unbracketed or in ``<>``."""
    path = _argument(_tokens(text), "for")
    if path is None:
        return None
    if path.startswith("<"):
        if not path.endswith(">"):
            return None
        path = path[1:-1]
    return path if "@" in path and path.isprintable() else None
