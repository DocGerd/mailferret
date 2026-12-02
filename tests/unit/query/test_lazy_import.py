"""Importing a query module must not load the PDF host."""

from __future__ import annotations

import subprocess
import sys

import pytest

_PROBE = """
import sys
import mailferret.query.message_text
import mailferret.query
assert "mailferret.content.pdf_host" not in sys.modules
{extra}
"""


def _run(extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-c", _PROBE.format(extra=extra)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )


def test_importing_message_text_does_not_load_the_pdf_host() -> None:
    result = _run("")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "name", ["AttachmentList", "AttachmentText", "get_attachment_text", "list_attachments"]
)
def test_the_attachment_names_stay_public(name: str) -> None:
    extra = (
        f"from mailferret.query import {name}\n"
        f"import mailferret.query as q\nassert {name} is q.{name}\nassert '{name}' in q.__all__"
    )
    result = _run(extra)
    assert result.returncode == 0, result.stderr


def test_an_unknown_name_still_raises() -> None:
    result = _run("import mailferret.query as q\nq.nope")
    assert result.returncode != 0
    assert "AttributeError" in result.stderr


def test_the_attachment_names_list_before_first_use_without_loading_the_pdf_host() -> None:
    extra = (
        "import mailferret.query as q\n"
        "names = {'AttachmentList', 'AttachmentText', 'get_attachment_text', 'list_attachments'}\n"
        "assert names <= set(dir(q))\n"
        "assert 'mailferret.query.attachments' not in sys.modules\n"
        "assert 'mailferret.content.pdf_host' not in sys.modules"
    )
    result = _run(extra)
    assert result.returncode == 0, result.stderr
