"""Doctor wording and echo limits, backend-selection errors, and the `auth set` marker message."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import Result

from mailferret.auth import AuthMarkers
from mailferret.cli import main
from mailferret.cli.context import Deps
from mailferret.cli.doctor_report import LINE_CAP, VALUE_CAP, Report, printable, shown
from mailferret.credentials import EntryKey
from mailferret.credentials.registry import BackendSelectionError, select_backend
from mailferret.limits import Limits
from tests.unit.cli.conftest import HOST, LOGIN, Env
from tests.unit.cli.test_auth import _command_config
from tests.unit.cli.test_doctor import DoctorEnv, _no_process
from tests.unit.registration.support import services

Tty = Callable[[bool], None]
KEY = EntryKey("work", LOGIN, HOST)


def _refusing(*_: object) -> None:
    select_backend("nonsense", Path("."), Limits())


def _invoke(env: Env, *args: str, input: str | None = None) -> Result:
    deps = Deps(env.data_dir, _refusing)  # type: ignore[arg-type]
    return env.runner.invoke(
        main, [*args, "--config", str(env.config)], obj=deps, input=input, catch_exceptions=False
    )


def test_the_selection_error_is_what_the_registry_raises() -> None:
    with pytest.raises(BackendSelectionError):
        _refusing()


@pytest.mark.parametrize(
    "args",
    [
        ("auth", "set", "work", "--stdin"),
        (
            "setup",
            "--account",
            "other",
            "--preset",
            "none",
            "--host",
            HOST,
            "--tls",
            "implicit",
            "--login",
            LOGIN,
            "--backend",
            "keyring",
            "--stdin",
        ),
    ],
)
def test_a_backend_selection_error_is_a_clean_message(
    env: Env, args: tuple[str, ...], tty: Tty
) -> None:
    result = _invoke(env, *args, input="pw\n")
    assert result.exit_code == 1
    assert "credential backend: unknown credential backend" in result.output
    assert "Traceback" not in result.output


def test_doctor_reports_a_backend_selection_error_as_one_failing_line(env: Env) -> None:
    obj = DoctorEnv(Deps(env.data_dir, _refusing), services(env.config.parent, run=_no_process))  # type: ignore[arg-type]
    result = env.runner.invoke(
        main, ["doctor", "--config", str(env.config)], obj=obj, catch_exceptions=False
    )
    assert "credential backend: unknown credential backend" in result.output
    assert result.exit_code == 1


def _attempt_in_flight(env: Env) -> None:
    AuthMarkers(env.data_dir).begin_attempt(KEY)


def test_auth_set_says_the_secret_was_stored_when_the_marker_clear_is_refused(
    env: Env, tty: Tty
) -> None:
    tty(True)
    _attempt_in_flight(env)
    result = env.run("auth", "set", "work")
    assert result.exit_code != 0
    assert "the secret was stored; a login attempt" in result.output
    assert env.backend.get(KEY).reveal()


def test_auth_retry_does_not_claim_a_stored_secret(env: Env, tty: Tty) -> None:
    tty(True)
    _attempt_in_flight(env)
    result = env.run("auth", "retry", "work", input="y\n")
    assert "in progress or paused" in result.output
    assert "stored" not in result.output


def test_shown_makes_values_printable_and_bounded() -> None:
    text = shown("a\x1b[31mb​c\x00" + "x" * 1000)
    assert text.isprintable()
    assert text.endswith(f"{'x' * 100} (cut, 1010 chars)")
    assert text.startswith("a?[31mb?c?")
    assert shown("plain") == "plain"
    assert printable("a\x00" + "x" * 1000) == "a?" + "x" * 1000


def test_a_report_line_is_bounded_and_printable() -> None:
    report = Report()
    report.warn("y\x07" * 5000)
    (line,) = report.lines()
    assert len(line) <= LINE_CAP + len("[WARN]  (cut, 10000 chars)")
    assert line.endswith("(cut, 10000 chars)")
    assert line.isprintable()


def test_a_registration_value_is_bounded_in_the_output(env: Env) -> None:
    root = env.config.parent
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    s = services(root, run=_no_process)
    claude_json = root / "home" / ".claude.json"
    claude_json.parent.mkdir(parents=True, exist_ok=True)
    hostile = "launcher\x1b[2J" + "z" * 5000
    claude_json.write_text(
        json.dumps({"mcpServers": {"mailferret": {"command": hostile, "args": []}}}),
        encoding="utf-8",
    )
    obj = DoctorEnv(Deps(env.data_dir, lambda *_: env.backend), s)
    result = env.runner.invoke(
        main, ["doctor", "--config", str(env.config)], obj=obj, catch_exceptions=False
    )
    assert "launcher?[2J" in result.output
    assert "z" * (VALUE_CAP + 1) not in result.output
    assert "\x1b" not in result.output


def test_the_plugin_hints_are_in_the_doctor_wording(env: Env) -> None:
    root = env.config.parent
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    package = root / "mnt" / "c" / "Users" / "u" / "AppData" / "Local" / "Packages" / "Claude_x"
    package.mkdir(parents=True)
    obj = DoctorEnv(
        Deps(env.data_dir, lambda *_: env.backend),
        services(root, run=_no_process, env={"WSL_DISTRO_NAME": "d"}),
    )
    result = env.runner.invoke(
        main, ["doctor", "--config", str(env.config)], obj=obj, catch_exceptions=False
    )
    assert "[WARN] Claude Desktop MSIX install" in result.output
    assert "not needed if you installed the plugin" in result.output
    assert "a plugin install is not visible to doctor, and that is fine" in result.output
    assert HOST not in result.output


def _doctor(env: Env, root: Path) -> Result:
    obj = DoctorEnv(Deps(env.data_dir, lambda *_: env.backend), services(root, run=_no_process))
    return env.runner.invoke(
        main, ["doctor", "--config", str(env.config)], obj=obj, catch_exceptions=False
    )


def test_a_very_long_project_key_keeps_the_finding_of_its_line(env: Env) -> None:
    root = env.config.parent
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    entry = {"mcpServers": {"mailferret": {"type": "stdio", "command": "/no/such/uvx"}}}
    claude_json = root / "home" / ".claude.json"
    claude_json.parent.mkdir(parents=True, exist_ok=True)
    project = "/" + "q" * 2000
    claude_json.write_text(json.dumps({"projects": {project: entry}}), encoding="utf-8")
    result = _doctor(env, root)
    (line,) = [x for x in result.output.splitlines() if x.startswith("[FAIL] Claude Code local")]
    assert "q" * (VALUE_CAP + 1) not in line
    assert f"{'q' * (VALUE_CAP - 1)} (cut, 2001 chars): launcher" in line


def test_the_plugin_line_values_are_bounded_and_printable(env: Env) -> None:
    root = env.config.parent
    env.config.write_text("schema_version = 1\n", encoding="utf-8")
    record = root / "home" / ".claude" / "plugins" / "installed_plugins.json"
    record.parent.mkdir(parents=True)
    scope = "s\x1b[2J" + "s" * 2000
    record.write_text(
        json.dumps(
            {
                "plugins": {
                    "mailferret@mailferret": [
                        {"scope": scope, "projectPath": "/" + "p" * 2000, "enabled": True}
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    result = _doctor(env, root)
    (line,) = [x for x in result.output.splitlines() if x.startswith("[info] plugin ")]
    assert "\x1b" not in line
    assert "plugin mailferret@mailferret scope=s?[2J" in line
    assert "(cut, 2005 chars) projectPath=/" in line
    assert "(cut, 2001 chars) enabled here=yes" in line


def test_a_get_only_bind_with_an_attempt_in_flight_says_the_credential_was_bound(
    env: Env, tty: Tty
) -> None:
    tty(True)
    env.config.write_text(_command_config("print('x')", None), encoding="utf-8")
    _attempt_in_flight(env)
    result = env.run("auth", "set", "work", input="y\n", memory=False)
    assert result.exit_code != 0
    assert "the credential was bound; a login attempt" in result.output
    assert "stored" not in result.output
