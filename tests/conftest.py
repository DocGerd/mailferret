from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest

from tests.support.imap_fake import (
    FakeImapServer,
    OpensslUnavailable,
    TlsMaterial,
    make_tls_material,
)
from tests.support.imap_fake.tls import DEFAULT_NAMES
from tests.support.pdf import pdf_refused_here


def tls_material_or_skip(directory: Path, names: Sequence[str] = DEFAULT_NAMES) -> TlsMaterial:
    try:
        return make_tls_material(directory, names)
    except OpensslUnavailable:
        if os.environ.get("CI"):
            raise
        pytest.skip("openssl CLI not available")


@pytest.fixture(scope="session")
def tls_material(tmp_path_factory: pytest.TempPathFactory) -> TlsMaterial:
    return tls_material_or_skip(tmp_path_factory.mktemp("fake-imap-tls"))


@pytest.fixture(scope="session")
def wrong_host_material(tmp_path_factory: pytest.TempPathFactory) -> TlsMaterial:
    return tls_material_or_skip(tmp_path_factory.mktemp("fake-imap-tls-wrong"), ("example.com",))


@pytest.fixture(scope="session")
def ip_only_material(tmp_path_factory: pytest.TempPathFactory) -> TlsMaterial:
    return tls_material_or_skip(tmp_path_factory.mktemp("fake-imap-tls-ip"), ("192.0.2.1",))


@pytest.fixture
def fake_imap() -> Iterator[FakeImapServer]:
    with FakeImapServer() as server:
        yield server


@pytest.fixture
def fake_imap_tls(tls_material: TlsMaterial) -> Iterator[FakeImapServer]:
    with FakeImapServer(tls=tls_material) as server:
        yield server


# Tests of layers above content/ that need PDF text and carry no ``pdf_extraction`` mark.
_NEEDS_PDF_TEXT = frozenset(
    f"tests/unit/query/test_attachments.py::{name}"
    for name in (
        "test_a_pdf_is_read_in_the_worker_by_one_peek_of_its_part",
        "test_format_controls_in_pdf_text_are_removed_and_noted",
        "test_a_pdf_inside_a_forwarded_message_is_read_by_its_nested_section",
    )
)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if item.nodeid in _NEEDS_PDF_TEXT:
            item.fixturenames.append("pdf_extraction")  # type: ignore[attr-defined]


@pytest.fixture(scope="session")
def pdf_extraction() -> None:
    """For tests that need PDF text; test_pdf.py asserts that a GIL build is never refused."""
    if pdf_refused_here():
        pytest.skip("the PDF worker refuses here: no room under its memory cap")


@pytest.fixture
def writes_enableable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lifts the release constant, so `[accounts.<id>.write] enabled = true` validates."""
    monkeypatch.setattr("mailferret.config.schema.WRITES_ENABLEABLE", True)
