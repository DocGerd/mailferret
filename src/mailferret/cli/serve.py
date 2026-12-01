from __future__ import annotations

from pathlib import Path

import click

from mailferret.cli.context import config_option, require_existing_config
from mailferret.config import ConfigError
from mailferret.credentials.registry import BackendSelectionError


@click.command()
@config_option
def serve(config_path: Path | None) -> None:
    """Serve the read-only tools over stdio."""
    from mailferret.server.serve import ServeRefused
    from mailferret.server.serve import serve as run

    require_existing_config(config_path)
    try:
        run(config_path)
    except (ConfigError, ServeRefused, BackendSelectionError) as exc:
        raise click.ClickException(str(exc)) from None
