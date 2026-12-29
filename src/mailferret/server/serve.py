"""``mailferret serve``: load the config and serve the tools over stdio."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from mailferret.config import Config, load
from mailferret.logging import configure_logging, event, get_logger
from mailferret.server.app import INSTRUCTIONS, build_server
from mailferret.server.errors import terminal
from mailferret.server.runtime import Runtime, RuntimeHolder, build_runtime

_FORBIDDEN_PREFIXES = (
    "mailferret.write",
    "mailferret.smtp",
    "mailferret.imap.write",
    "mailferret.server.write",
)
# With an operation enabled, the write modules are loaded on purpose.
_FORBIDDEN_WITH_WRITES = ("mailferret.smtp",)


class ServeRefused(Exception):
    """The process state breaks a guarantee ``serve`` must hold; nothing is served."""


def check_read_only_imports(*, writes_enabled: bool = False) -> None:
    """Fail closed if a write or SMTP module is loaded, however it got imported (R§9)."""
    forbidden = _FORBIDDEN_WITH_WRITES if writes_enabled else _FORBIDDEN_PREFIXES
    loaded = sorted(name for name in list(sys.modules) if name.startswith(forbidden))
    if loaded:
        raise ServeRefused(f"refusing to serve: write/SMTP module loaded: {', '.join(loaded)}")


def _enables_a_write(config: Config) -> bool:
    return any(a.write.enabled and a.write.operations for a in config.accounts.values())


def serve(config_path: Path | None = None) -> None:
    """Block until the client closes stdio. ``ConfigError`` and ``ServeRefused`` propagate."""
    check_read_only_imports()
    configure_logging(logging.INFO)
    config = load(config_path)
    if not config.accounts:
        print(f"no accounts configured; run {terminal('setup')}", file=sys.stderr, flush=True)
    runtime = build_runtime(config)
    writes = None
    if _enables_a_write(config):
        # The one import of the write tools (A§2.5.1).
        from mailferret.server import write_tools

        writes = write_tools.build(config, runtime, INSTRUCTIONS)

    def reload() -> Runtime | None:
        """``ConfigError`` leaves the server at zero accounts and answers ``BAD_CONFIG``."""
        fresh = load(config_path)
        if _enables_a_write(fresh):
            # The tool set is fixed at start.
            event(get_logger("server"), logging.WARNING, "writes_need_a_restart")
        return build_runtime(fresh) if fresh.accounts else None

    holder = RuntimeHolder(runtime, reload if not config.accounts else None)
    try:
        if writes is None:
            server = build_server(holder)
        else:
            server = build_server(
                holder, instructions=writes.instructions, register=[writes.register]
            )
        check_read_only_imports(writes_enabled=writes is not None)
        server.run("stdio")
    finally:
        if writes is not None:
            writes.close()
        holder.shutdown_builds()
        holder.current.close()
