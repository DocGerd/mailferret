"""BODYSTRUCTURE shapes and malformed-boundary mails for C2, generated at test time."""

from __future__ import annotations

import base64
import quopri
from dataclasses import dataclass

from .generators import mail

Node = tuple[object, ...]


def text_leaf(size: int = 5, *, charset: bytes = b"utf-8", encoding: bytes = b"7bit") -> Node:
    return (
        b"text",
        b"plain",
        (b"charset", charset),
        None,
        None,
        encoding,
        size,
        1,
        None,
        None,
        None,
    )


def html_leaf(size: int = 5) -> Node:
    return (
        b"text",
        b"html",
        (b"charset", b"utf-8"),
        None,
        None,
        b"7bit",
        size,
        1,
        None,
        None,
        None,
    )


def attachment_leaf(name: bytes = b"a.bin", size: int = 10) -> Node:
    return (
        b"application",
        b"octet-stream",
        None,
        None,
        None,
        b"base64",
        size,
        None,
        (b"attachment", (b"filename", name)),
        None,
    )


def multipart(children: list[object], subtype: bytes = b"mixed") -> Node:
    return (children, subtype, (b"boundary", b"b"), None, None, None)


def deep_bodystructure(depth: int) -> Node:
    node: Node = text_leaf()
    for _ in range(depth):
        node = multipart([node])
    return node


def wide_bodystructure(count: int) -> Node:
    return multipart([text_leaf() for _ in range(count)])


def declared_size_bodystructure(size: int) -> Node:
    return multipart([text_leaf(size), attachment_leaf(size=size)])


def malformed_boundary_mails() -> dict[str, bytes]:
    body = b"--b\r\nContent-Type: text/plain\r\n\r\nx\r\n--b--\r\n"
    return {
        "missing": mail("multipart/mixed", body),
        "empty": mail('multipart/mixed; boundary=""', body),
        "overlong": mail(f'multipart/mixed; boundary="{"b" * 5000}"', body),
        "absent_from_body": mail('multipart/mixed; boundary="zz"', body),
        "prefix_only": mail(
            'multipart/mixed; boundary="b"',
            b"--b1\r\nContent-Type: text/plain\r\n\r\nx\r\n--b1--\r\n",
        ),
    }


def lf_only_mail() -> bytes:
    return (
        b"Content-Type: multipart/mixed; boundary=b\n\n"
        b"--b\nContent-Type: text/plain\n\none\n--b\nContent-Type: text/html\n\ntwo\n--b--\n"
    )


# --- forwarded mail: one model, rendered as raw bytes and as BODYSTRUCTURE wire text ----------

NESTED_CANARY = "NESTED-HEADER-CANARY"
IDENTITY = ("7bit", "8bit", "binary", "")
WRAPPED = ("base64", "quoted-printable")


@dataclass(frozen=True)
class Leaf:
    kind: str = "text/plain"


@dataclass(frozen=True)
class Multi:
    subtype: str
    children: tuple[Model, ...]


@dataclass(frozen=True)
class Forwarded:
    """A ``message/rfc822`` part; its own headers carry :data:`NESTED_CANARY`."""

    body: Model
    encoding: str = "7bit"


Model = Leaf | Multi | Forwarded

_RAW_LEAVES: dict[str, tuple[bytes, bytes]] = {
    "text/plain": (b"Content-Type: text/plain; charset=utf-8\r\n", b"plain text"),
    "text/html": (b"Content-Type: text/html; charset=utf-8\r\n", b"<p>html text</p>"),
    "application/pdf": (
        b'Content-Type: application/pdf; name="a.pdf"\r\n'
        b'Content-Disposition: attachment; filename="a.pdf"\r\n'
        b"Content-Transfer-Encoding: base64\r\n",
        b"JVBERi0xLjQK",
    ),
    "image/png": (b"Content-Type: image/png\r\nContent-Transfer-Encoding: base64\r\n", b"iVBORw0K"),
}
_WIRE_LEAVES: dict[str, str] = {
    "text/plain": '("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "7BIT" 10 1 NIL NIL NIL NIL)',
    "text/html": '("TEXT" "HTML" ("CHARSET" "UTF-8") NIL NIL "7BIT" 16 1 NIL NIL NIL NIL)',
    "application/pdf": (
        '("APPLICATION" "PDF" ("NAME" "a.pdf") NIL NIL "BASE64" 12 NIL '
        '("ATTACHMENT" ("FILENAME" "a.pdf")) NIL NIL)'
    ),
    "image/png": '("IMAGE" "PNG" NIL NIL NIL "BASE64" 8 NIL NIL NIL NIL)',
}
_NESTED_HEADERS = (
    f"From: {NESTED_CANARY} <canary@example.com>\r\nSubject: {NESTED_CANARY}\r\n"
    "MIME-Version: 1.0\r\n"
).encode()
_ENVELOPE = (
    f'("Mon, 1 Jan 2024 10:00:00 +0000" "{NESTED_CANARY}" '
    f'(("{NESTED_CANARY}" NIL "canary" "example.com")) NIL NIL NIL NIL NIL NIL '
    '"<canary@example.com>")'
)


def _raw_entity(node: Model, counter: list[int], in_digest: bool = False) -> bytes:
    """Content headers, a blank line and the body of ``node``."""
    if isinstance(node, Leaf):
        head, body = _RAW_LEAVES[node.kind]
        return head + b"\r\n" + body
    if isinstance(node, Multi):
        counter[0] += 1
        boundary = b"=_b%dx" % counter[0]
        head = b'Content-Type: multipart/%s; boundary="%s"\r\n' % (
            node.subtype.encode(),
            boundary,
        )
        digest = node.subtype == "digest"
        body = b"".join(
            b"--" + boundary + b"\r\n" + _raw_entity(c, counter, digest) + b"\r\n"
            for c in node.children
        )
        return head + b"\r\n" + body + b"--" + boundary + b"--\r\n"
    inner = _NESTED_HEADERS + _raw_entity(node.body, counter)
    if node.encoding == "base64":
        content = base64.encodebytes(inner)
    elif node.encoding == "quoted-printable":
        content = quopri.encodestring(inner)
    else:
        content = inner
    head = b"" if in_digest and node.encoding in IDENTITY else b"Content-Type: message/rfc822\r\n"
    if node.encoding:
        head += b"Content-Transfer-Encoding: " + node.encoding.encode() + b"\r\n"
    return head + b"\r\n" + content


def forwarded_raw(node: Model) -> bytes:
    """The message ``node`` describes, as ``BODY.PEEK[]`` would return it."""
    outer = b"From: user@example.com\r\nSubject: outer\r\nMIME-Version: 1.0\r\n"
    return outer + _raw_entity(node, [0])


def forwarded_wire(node: Model) -> str:
    """The BODYSTRUCTURE a server reports for :func:`forwarded_raw` of ``node``."""
    if isinstance(node, Leaf):
        return _WIRE_LEAVES[node.kind]
    if isinstance(node, Multi):
        kids = "".join(forwarded_wire(c) for c in node.children)
        return f'({kids} "{node.subtype.upper()}" ("BOUNDARY" "b") NIL NIL NIL)'
    encoding = (node.encoding or "7bit").upper()
    body = forwarded_wire(node.body)
    return f'("MESSAGE" "RFC822" NIL NIL NIL "{encoding}" 100 {_ENVELOPE} {body} 5 NIL NIL NIL NIL)'


def expected_parts(node: Model, max_depth: int) -> list[tuple[str, str, bool, int]]:
    """``(section, type, nested, depth)`` of each leaf as RFC 3501 numbers them, down to
    ``max_depth``: the oracle for both walks."""

    def join(section: str, index: int) -> str:
        return f"{section}.{index}" if section else str(index)

    out: list[tuple[str, str, bool, int]] = []
    todo: list[tuple[Model, str, bool, bool, int]] = [(node, "", False, True, 1)]
    while todo:
        item, section, nested, root, depth = todo.pop()
        if depth > max_depth:
            continue
        if isinstance(item, Multi):
            for index in reversed(range(len(item.children))):
                child = item.children[index]
                todo.append((child, join(section, index + 1), nested, False, depth + 1))
            continue
        own = join(section, 1) if root else section
        if isinstance(item, Leaf):
            out.append((own, item.kind, nested, depth))
            continue
        out.append((own, "message/rfc822", nested, depth))
        if item.encoding in IDENTITY:
            todo.append((item.body, own, True, True, depth + 1))
    return out


def forwarded_chain(levels: int) -> Model:
    """``levels`` messages, each forwarded inside the next, around one text part."""
    node: Model = Leaf()
    for _ in range(levels):
        node = Forwarded(node)
    return Multi("mixed", (Leaf(), node))
