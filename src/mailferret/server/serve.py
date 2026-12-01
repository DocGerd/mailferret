"""``mailferret serve``: load the config and serve the read tools over stdio."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from mailferret.config import load
from mailferret.logging import configure_logging
from mailferret.server.app import build_server
from mailferret.server.runtime import build_runtime

_FORBIDDEN_PREFIXES = ("mailferret.write", "mailferret.smtp")


class ServeRefused(Exception):
    """The process state breaks a guarantee ``serve`` must hold; nothing is served."""


def check_read_only_imports() -> None:
    """Fail closed if a write or SMTP module is loaded, however it got imported (R§9)."""
    loaded = sorted(name for name in list(sys.modules) if name.startswith(_FORBIDDEN_PREFIXES))
    if loaded:
        raise ServeRefused(f"refusing to serve: write/SMTP module loaded: {', '.join(loaded)}")


def serve(config_path: Path | None = None) -> None:
    """Block until the client closes stdio. ``ConfigError`` and ``ServeRefused`` propagate."""
    check_read_only_imports()
    configure_logging(logging.INFO)
    config = load(config_path)
    if not config.accounts:
        print("no accounts configured; run `mailferret setup`", file=sys.stderr, flush=True)
    runtime = build_runtime(config)
    try:
        build_server(runtime).run("stdio")
    finally:
        runtime.close()
