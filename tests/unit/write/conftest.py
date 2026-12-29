from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.support.imap_fake import TlsMaterial
from tests.support.write_boxes import CAPABILITIES, Box, Harness, Message
from tests.support.write_modules import write_package
from tests.unit.write.fakes import operations


@pytest.fixture
def w() -> Iterator[SimpleNamespace]:
    with write_package() as modules:
        yield modules


@pytest.fixture
def make_box(tls_material: TlsMaterial) -> Iterator[Callable[..., Box]]:
    boxes: list[Box] = []

    def make(capabilities: Any = CAPABILITIES, **kwargs: Any) -> Box:
        box = Box(tls_material, capabilities=capabilities, **kwargs)
        box.server.start()
        boxes.append(box)
        return box

    yield make
    for box in boxes:
        box.server.stop()


@pytest.fixture
def box(make_box: Callable[..., Box]) -> Box:
    """``INBOX`` with three messages, ``Archive``, ``Trash``, ``Old`` (empty)."""
    made = make_box()
    for _ in range(3):
        made.deliver("INBOX", Message())
    made.add("Archive", special=["\\Archive"])
    made.add("Trash", special=["\\Trash"])
    made.add("Old")
    return made


@pytest.fixture
def harness(w: SimpleNamespace, box: Box, tmp_path: Path) -> Harness:
    return Harness(w, box, tmp_path, operations=operations(w))
