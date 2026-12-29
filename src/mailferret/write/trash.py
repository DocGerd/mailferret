"""The ``trash`` operation (A§2.5.6): ``move`` into the Trash the config or server names."""

from __future__ import annotations

from typing import Final

from mailferret.approval import JsonObject
from mailferret.write.folders import FolderView, resolve_trash
from mailferret.write.move import MoveOperation, MoveRequest


def _to_trash(view: FolderView, _request: MoveRequest) -> tuple[str, JsonObject]:
    name, found_by = resolve_trash(view)
    return name, {"found_by": found_by}


STUB: Final = False
OPERATION: Final = MoveOperation("trash", _to_trash)
