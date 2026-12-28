"""``mailferret serve``: load the config and serve the read tools over stdio."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from mailferret.config import load
from mailferret.logging import configure_logging
from mailferret.server.app import build_server
from mailferret.server.errors import terminal
from mailferret.server.runtime import Runtime, RuntimeHolder, build_runtime

_FORBIDDEN_PREFIXES = ("mailferret.write", "mailferret.smtp", "mailferret.imap.write")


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
        print(f"no accounts configured; run {terminal('setup')}", file=sys.stderr, flush=True)
    runtime = build_runtime(config)

    def reload() -> Runtime | None:
        """``ConfigError`` leaves the server at zero accounts and answers ``BAD_CONFIG``."""
        fresh = load(config_path)
        return build_runtime(fresh) if fresh.accounts else None

    holder = RuntimeHolder(runtime, reload if not config.accounts else None)
    try:
        build_server(holder).run("stdio")
    finally:
        holder.shutdown_builds()
        holder.current.close()
