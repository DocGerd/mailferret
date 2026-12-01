from __future__ import annotations

from pathlib import Path

import click

from mailferret.auth import AuthMarkers
from mailferret.cli.context import config_option, deps_of, load_config, resolve

_STATES = {
    None: "ok",
    "rejected": "auth_failed (run `mailferret auth set` or `auth retry`)",
    "indeterminate": "login paused",
}


def _plain(text: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in text)


@click.group()
def accounts() -> None:
    """Configured accounts."""


@accounts.command("list")
@config_option
@click.pass_context
def list_accounts(ctx: click.Context, config_path: Path | None) -> None:
    """List configured accounts and their login state; no secret is read."""
    config = load_config(config_path, must_exist=True)
    if not config.accounts:
        click.echo("No accounts configured. Run `mailferret setup`.")
        return
    data_dir = deps_of(ctx).directory()
    pause = config.limits.resolve().auth_pause_seconds
    for account_id in sorted(config.accounts):
        marker = "*" if account_id == config.default_account else " "
        try:
            info = resolve(config, account_id)
        except click.ClickException:
            click.echo(f"{marker} {account_id}  unusable (run `mailferret doctor`)")
            continue
        state = _STATES[AuthMarkers(data_dir, pause_seconds=pause).blocked(info.key)]
        click.echo(
            _plain(
                f"{marker} {account_id}  {info.account.login} ({info.host})"
                f"  {info.account.credential_backend}  {state}"
            )
        )
