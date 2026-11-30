"""Launch line of a mailferret helper process (A§2.1, T-06)."""

from __future__ import annotations

import sys
from collections.abc import Sequence


def isolated_module_argv(module: str, args: Sequence[str] = ()) -> list[str]:
    """``python -I -m module args``: no user site, no ``PYTHON*`` variables, no cwd on the path.

    ``-I`` implies ``-s``, so a ``--user`` install is not importable by the helper.
    """
    return [sys.executable, "-I", "-m", module, *args]
