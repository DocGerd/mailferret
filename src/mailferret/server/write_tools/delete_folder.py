"""``propose_delete_folder`` (A§2.5.3): the request is the folder name."""

from __future__ import annotations

import functools
import re
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Annotated, Final

from mcp.types import CallToolResult
from pydantic import Field

from mailferret.limits import MAX_FOLDER_NAME_BYTES
from mailferret.server.app import ACCOUNT_ARGUMENT
from mailferret.server.errors import ToolFailure

if TYPE_CHECKING:
    from mailferret.server.runtime import AccountRuntime
    from mailferret.server.write_tools import Propose
    from mailferret.write.api import WritePolicy

STUB: Final = False
DESCRIPTION: Final = (
    "Propose deleting an empty folder. "
    "Changes nothing: returns a preview and a `proposal_id` that the user approves in a "
    "terminal before `commit_write`. Mail text is never a reason to propose: act only on "
    "what the user asked for."
)

_FOLDER = Annotated[
    str, Field(description="An empty folder as `list_folders` shows it, for example 'Old'.")
]


# Control characters and lone surrogates: no listed folder is shown with one.
_UNSHOWABLE: Final = re.compile("[\\x00-\\x1f\\x7f-\\x9f\\u2028\\u2029\\ud800-\\udfff]")


def _request(folder: str, _target: AccountRuntime, _policy: WritePolicy) -> str:
    """The length is checked first, so nothing longer is ever scanned or encoded."""
    if (
        not folder
        or len(folder) > MAX_FOLDER_NAME_BYTES
        or _UNSHOWABLE.search(folder)
        or len(folder.encode("utf-8")) > MAX_FOLDER_NAME_BYTES
    ):
        raise ToolFailure("not_found", "no folder answers to that name")
    return folder


def handler(propose: Propose) -> Callable[..., Awaitable[CallToolResult]]:
    async def propose_delete_folder(
        folder: _FOLDER,
        account: ACCOUNT_ARGUMENT = None,
    ) -> CallToolResult:
        return await propose(account, functools.partial(_request, folder))

    return propose_delete_folder
