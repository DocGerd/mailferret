"""Read the ``by`` and ``for`` clauses of a ``Received`` value (RFC 5321 §4.4; A§2.6).

Only top-level tokens count: comments, quoted strings and angle-bracket paths are skipped or kept
whole, so a host name or comment written by the sending side cannot supply a clause. A clause
that appears twice, or a value this reader does not recognise, yields ``None`` (fail closed).
The scan is linear in the value, which the caller has cut to `L-04`.
"""

from __future__ import annotations


def _tokens(text: str) -> list[str]:
    """Top-level whitespace-separated tokens up to the first top-level ``;``."""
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
        elif char == "\\" and (quoted or depth):
            escaped = True
        elif depth:
            depth += (char == "(") - (char == ")")
        elif quoted:
            current.append(char)
            quoted = char != '"'
        elif char == '"':
            quoted = True
            current.append(char)
        elif angle:
            current.append(char)
            angle = char != ">"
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
    flush()
    return tokens


def _argument(tokens: list[str], keyword: str) -> str | None:
    positions = [i for i, token in enumerate(tokens) if token.lower() == keyword]
    if len(positions) != 1 or positions[0] + 1 >= len(tokens):
        return None
    return tokens[positions[0] + 1]


def received_by(text: str) -> str | None:
    """The host after the only top-level ``by``, or ``None``."""
    host = _argument(_tokens(text), "by")
    if host is None or host[0] in "<\"'" or host.lower() in {"from", "with", "id", "for", "via"}:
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
