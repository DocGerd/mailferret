from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from mailferret.cli import main
from tests.unit.registration.support import fake_claude, posix_only, services, tools_of


def _run(root: Path, *args: str) -> tuple[int, str, str]:
    s = services(root, which=tools_of(uvx=root / "bin" / "uvx"))
    result = CliRunner().invoke(main, ["register", "claude-code", "--print", *args], obj=s)
    return result.exit_code, result.stdout, result.stderr


def test_project_scope_warns_on_stderr_only(tmp_path: Path) -> None:
    base_code, _, _ = _run(tmp_path, "--scope", "user")
    code, out, err = _run(tmp_path, "--scope", "project")
    assert code == base_code == 0
    assert "--scope user" in err
    assert "--scope local" in err
    assert "absolute paths" in err
    assert "absolute paths" not in out
    assert "warning" not in out
    assert "claude mcp add-json --scope project" in out


@pytest.mark.parametrize("scope", ["user", "local"])
def test_other_scopes_do_not_warn(tmp_path: Path, scope: str) -> None:
    code, _, err = _run(tmp_path, "--scope", scope)
    assert code == 0
    assert "warning" not in err


@posix_only
def test_project_scope_warns_on_a_real_run(tmp_path: Path) -> None:
    tools = {"uvx": tmp_path / "bin" / "uvx", "claude": fake_claude(tmp_path)}
    s = services(tmp_path, which=tools_of(**tools))
    result = CliRunner().invoke(main, ["register", "claude-code", "--scope", "project"], obj=s)
    assert result.exit_code == 0
    assert "absolute paths" in result.stderr
    assert "absolute paths" not in result.stdout
    assert "Registered" in result.stdout
