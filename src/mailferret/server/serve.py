"""``mailferret serve``: load the config and serve the read tools over stdio."""

from __future__ import annotations

import logging
from pathlib import Path

from mailferret.config import load
from mailferret.logging import configure_logging
from mailferret.server.app import build_server
from mailferret.server.runtime import build_runtime


def serve(config_path: Path | None = None) -> None:
    """Block until the client closes stdio. ``ConfigError`` propagates: nothing is served."""
    configure_logging(logging.INFO)
    runtime = build_runtime(load(config_path))
    try:
        build_server(runtime).run("stdio")
    finally:
        runtime.close()
