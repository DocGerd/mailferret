"""``doctor``: report what is wrong, change nothing (A§9.5, A§9.6, T-10, T-11, T-12, T-17).

No login is sent, no file is written and no secret is printed. Every line is one finding;
the exit status is non-zero when any is a failure.
"""

from __future__ import annotations

import contextlib
import platform
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path

import click
from pydantic import ValidationError

from mailferret.approval import ApprovalError, ApprovalStore
from mailferret.cli.context import Deps, config_option, deps_of
from mailferret.cli.doctor_accounts import check_account
from mailferret.cli.doctor_registrations import check_registrations
from mailferret.cli.doctor_report import Report, permission_problems, posix, resolve_links
from mailferret.config import Config, ConfigError, load, resolve_location
from mailferret.content.pdf_worker import cap_unenforced_here, free_threaded_build
from mailferret.imap import ConnectError
from mailferret.imap.selfcheck import check_hooks
from mailferret.limits import Limits
from mailferret.registration.launch import PYTHON_RANGE
from mailferret.registration.runtime import Services, euid
from mailferret.subproc import job_memory_cap_unavailable


@dataclass
class DoctorEnv:
    """Where tests substitute everything doctor would read from the machine."""

    deps: Deps = field(default_factory=Deps)
    services: Services | None = None


def _env_of(ctx: click.Context) -> tuple[Deps, Services]:
    found = ctx.find_object(DoctorEnv)
    deps = found.deps if found is not None else deps_of(ctx)
    services = found.services if found is not None else None
    if services is None:
        services = ctx.find_object(Services) or Services(data_dir=deps.directory())
    return deps, services


def _check_interpreter(report: Report, pdf_memory_bytes: int) -> None:
    report.info(f"Python {platform.python_version()} on {sys.platform}")
    if free_threaded_build():
        report.warn(
            "this is a free-threaded Python: it fails on Windows and the PDF memory cap is not "
            "enforced; install the GIL build of the same minor (uv then prefers it) or launch "
            f"with --python {shlex.quote(PYTHON_RANGE)} on a GIL build"
        )
    elif cap_unenforced_here():
        report.warn("the PDF memory cap is not enforced on this platform; PDF results note it")
    if job_memory_cap_unavailable(pdf_memory_bytes):
        report.warn("the PDF memory cap cannot be applied: no job object could be created")


def _probe_memory_bytes(config: Config | ConfigError) -> int:
    """The configured PDF memory cap; the default when there is no valid config to ask."""
    if isinstance(config, Config):
        with contextlib.suppress(ValidationError):
            return config.limits.resolve().pdf_worker_memory_bytes
    return Limits().pdf_worker_memory_bytes


def _check_hooks(report: Report) -> bool:
    try:
        check_hooks()
    except ConnectError as exc:
        report.fail(f"imaplib hook self-check (R5): {exc}; no connection will be made")
        return False
    report.ok("imaplib hook self-check (R5) passed")
    return True


def _limits(report: Report, config: Config) -> Limits | None:
    try:
        return config.limits.resolve()
    except ValidationError as exc:
        for item in exc.errors(include_input=False, include_url=False):
            report.fail(f"[limits] {item['msg']}")
        return None


def _check_tree(report: Report, label: str, path: Path, owner: int | None) -> None:
    for problem in permission_problems(path, owner=owner):
        report.warn(f"{label}: {problem} (T-11)")


def _owner() -> int | None:
    return None if sys.platform == "win32" else euid()


def _describe_writes(report: Report, config: Config) -> None:
    for account_id in sorted(config.accounts):
        write = config.accounts[account_id].write
        state = "writes are off"
        if write.enabled:
            state = f"writes enabled: {', '.join(write.operations)}"
        report.info(f"account {account_id}: {state}")


def _check_private_directory(report: Report, label: str, path: Path) -> None:
    """Looks only: an absent directory is left absent."""
    try:
        path.lstat()
    except FileNotFoundError:
        report.info(f"{label}: not created yet ({path})")
        return
    except OSError:
        report.fail(f"{label}: cannot be inspected ({path})")
        return
    try:
        # Reading a proposal that cannot exist runs the directory check and creates nothing.
        ApprovalStore(path).read_proposal("0" * 16)
    except ApprovalError as error:
        report.fail(f"{label}: unusable, {error.reason} ({path})")
    else:
        if posix():
            report.ok(f"{label}: private ({path})")
        else:
            report.info(f"{label}: present, its access list is not checked ({path})")


def _check_links(report: Report, path: Path) -> None:
    """A symlinked config, or one behind a symlinked directory, is only as safe as the
    directories that hold the links and the one that holds the real file (T-11)."""
    if not posix():
        return
    walk = resolve_links(path)
    if not walk.homes and walk.complete:
        return
    report.warn(f"the config path goes through a symlink; it resolves to {walk.final} (T-11)")
    if not walk.complete:
        report.warn("the config's symlinks are cyclic or too many to follow (T-11)")
    for directory in sorted(walk.homes):
        _check_tree(report, "config symlink directory", directory, _owner())
    _check_tree(report, "config target directory", walk.final.parent, _owner())


def _check_config(report: Report, s: Services, data_dir: Path, config_path: Path | None) -> None:
    location = resolve_location(config_path, s.env)
    path = location.path
    source = "set by flag or MAILFERRET_CONFIG" if location.overridden else "default location"
    if path.is_file():
        report.ok(f"config {path} ({source})")
        _check_tree(report, "config file", path, _owner())
        _check_tree(report, "config directory", path.parent, _owner())
        _check_links(report, path)
    elif location.overridden and not path.exists():
        report.fail(
            f"no config file at {path} ({source}); `mailferret setup` creates it, "
            "or fix --config / MAILFERRET_CONFIG"
        )
    else:
        report.info(f"no config file at {path} ({source})")
    if data_dir.is_dir():
        _check_tree(report, "data directory", data_dir, _owner())


@click.command()
@click.option(
    "--desktop-config",
    "desktop_config",
    multiple=True,
    type=click.Path(dir_okay=False, path_type=Path),
    help="A Claude Desktop config to check as well (repeatable); needed for an MSIX install.",
)
@config_option
@click.pass_context
def doctor(ctx: click.Context, config_path: Path | None, desktop_config: tuple[Path, ...]) -> None:
    """Check config, credentials and registrations.

    Reports what is wrong and changes nothing.
    """
    deps, services = _env_of(ctx)
    report = Report()
    data_dir = deps.directory()
    try:
        loaded: Config | ConfigError = load(config_path, services.env)
    except ConfigError as exc:
        loaded = exc
    _check_interpreter(report, _probe_memory_bytes(loaded))
    hooks_ok = _check_hooks(report)
    _check_config(report, services, data_dir, config_path)
    if isinstance(loaded, ConfigError):
        for line in str(loaded).splitlines():
            report.fail(line)
    else:
        config = loaded
        if not config.accounts:
            report.warn("no account is configured; run `mailferret setup`")
        limits = _limits(report, config)
        if limits is not None:
            for account_id in sorted(config.accounts):
                check_account(
                    report,
                    config,
                    account_id,
                    limits,
                    data_dir,
                    deps.backend_factory,
                    connect_allowed=hooks_ok,
                )
    if isinstance(loaded, Config):
        _describe_writes(report, loaded)
    for name in ("approvals", "audit"):
        _check_private_directory(report, f"{name} directory", data_dir / name)
    check_registrations(services, report, desktop_config)
    for line in report.lines():
        click.echo(line)
    if report.failed:
        raise click.exceptions.Exit(1)
