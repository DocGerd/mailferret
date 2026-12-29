"""The ``mailferret`` command line (A§2)."""

import click

from mailferret import __version__
from mailferret.cli.accounts import accounts
from mailferret.cli.approve import approve
from mailferret.cli.auth import auth
from mailferret.cli.doctor import doctor
from mailferret.cli.register import register
from mailferret.cli.serve import serve
from mailferret.cli.setup import setup


@click.group()
@click.version_option(__version__, prog_name="mailferret")
def main() -> None:
    """IMAP access for MCP clients, read-only by default."""


main.add_command(serve)
main.add_command(accounts)
main.add_command(auth)
main.add_command(register)
main.add_command(setup)
main.add_command(doctor)
main.add_command(approve)

__all__ = ["main"]
