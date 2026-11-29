from pathlib import Path

import click

from mailferret import __version__
from mailferret.config import ConfigError


@click.group()
@click.version_option(__version__, prog_name="mailferret")
def main() -> None:
    """Read-only IMAP access for MCP clients."""


@main.command()
@click.option(
    "--config",
    "config_path",
    type=click.Path(dir_okay=False, path_type=Path),
    help="Config file; overrides MAILFERRET_CONFIG.",
)
def serve(config_path: Path | None) -> None:
    """Serve the read-only tools over stdio."""
    from mailferret.server.serve import serve as run

    try:
        run(config_path)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from None
