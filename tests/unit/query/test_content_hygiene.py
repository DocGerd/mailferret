"""Content-hygiene regressions seen from the query layer (#14, cluster 9)."""

from __future__ import annotations

import base64
import subprocess
import sys
from dataclasses import replace

import pytest

from mailferret.content.extractors import DEFAULT_EXTRACTORS
from mailferret.content.mime import DecodedPart, MimeTree, PartInfo
from mailferret.imap import ReadOnlySession
from mailferret.limits import Limits
from mailferret.query import attachments, get_attachment_text
from tests.support.imap_fake import FakeImapServer
from tests.unit.query.conftest import Opener
from tests.unit.query.message_box import build
from tests.unit.query.test_attachments import leaf, mixed, stored

_PROBE = """
import sys, types
import mailferret
stub = types.ModuleType("mailferret.query")
stub.__path__ = [mailferret.__path__[0] + "/query"]
sys.modules["mailferret.query"] = stub
import mailferret.query.message_text
loaded = {"mailferret.content.pdf_host", "mailferret.content.extractors"} & set(sys.modules)
print(sorted(loaded))
"""


def test_the_body_path_does_not_load_the_pdf_host() -> None:
    """``query/__init__`` is bypassed: it imports the attachment tools, which do need the host."""
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-c", _PROBE], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"


# --- attachment type check ---------------------------------------------------------------------


def _stub_pdf(part: PartInfo, data: bytes, limits: Limits) -> DecodedPart:
    return DecodedPart(part.section, "pdf text", None, False)


@pytest.mark.parametrize(
    ("kind", "body", "expected"),
    [
        ("Text/Plain", b"Hello attachment", "Hello attachment"),
        ("TEXT/HTML", b"<p>Hello page</p>", "Hello page"),
        ("APPLICATION/PDF", b"%PDF", "pdf text"),
    ],
)
def test_the_type_check_is_case_insensitive_like_the_extractor(
    server: FakeImapServer,
    opener: Opener,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    body: bytes,
    expected: str,
) -> None:
    encoding = "BASE64" if kind == "APPLICATION/PDF" else "7BIT"
    stored_body = base64.b64encode(body) if encoding == "BASE64" else body
    box = build(stored(mixed(leaf(kind.lower(), len(body), "n.bin", encoding)), {"2": stored_body}))
    box.install(server)
    real = attachments._structure

    def shouty(session: ReadOnlySession, uid: int, limits: Limits) -> MimeTree | None:
        tree = real(session, uid, limits)
        assert tree is not None
        return replace(tree, parts=tuple(replace(p, content_type=kind) for p in tree.parts))

    monkeypatch.setattr(attachments, "_structure", shouty)
    extractors = {**DEFAULT_EXTRACTORS, "application/pdf": _stub_pdf}
    got = get_attachment_text(
        opener(server), "INBOX", 1, box.uidvalidity, "2", extractors=extractors
    )
    assert got.text is not None and got.text.strip() == expected
    assert "unsupported" not in {n.kind for n in got.notes}
