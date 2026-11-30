"""The ``mailferret`` command line (A§2)."""

import click

from mailferret import __version__
from mailferret.cli.accounts import accounts
from mailferret.cli.auth import auth
from mailferret.cli.register import register
from mailferret.cli.serve import serve
from mailferret.cli.setup import setup


@click.group()
@click.version_option(__version__, prog_name="mailferret")
def main() -> None:
    """Read-only IMAP access for MCP clients."""


main.add_command(serve)
main.add_command(accounts)
main.add_command(auth)
main.add_command(register)
main.add_command(setup)

__all__ = ["main"]
