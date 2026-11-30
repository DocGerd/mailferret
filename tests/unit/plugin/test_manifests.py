from __future__ import annotations

import json
import re
import shlex
import tomllib
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
PLUGIN = REPO / "plugin"


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_plugin_manifest() -> None:
    manifest = load(PLUGIN / ".claude-plugin" / "plugin.json")
    assert manifest["name"] == "mailferret"
    assert isinstance(manifest["version"], str)
    assert "userConfig" not in manifest
    assert manifest["homepage"] == "https://github.com/DocGerd/mailferret"
    assert manifest["repository"] == manifest["homepage"]
    assert manifest["license"] == "MIT"


def test_mcp_json_is_the_a9_2_launch() -> None:
    """The `--python` bounds are the release's; scripts/plugin_versions.py checks them."""
    version = load(PLUGIN / ".claude-plugin" / "plugin.json")["version"]
    launch = load(PLUGIN / ".mcp.json")["mcpServers"]["mailferret"]["args"]
    assert re.fullmatch(r">=3\.[0-9]+,<3\.[0-9]+", launch[2])
    assert load(PLUGIN / ".mcp.json") == {
        "mcpServers": {
            "mailferret": {
                "command": "uvx",
                "args": [
                    "--no-build",
                    "--python",
                    launch[2],
                    "--constraints",
                    "${CLAUDE_PLUGIN_ROOT}/constraints.txt",
                    "--from",
                    f"mailferret=={version}",
                    "mailferret",
                    "serve",
                ],
            }
        }
    }


def test_marketplace_sources_the_plugin_dir() -> None:
    marketplace = load(REPO / ".claude-plugin" / "marketplace.json")
    assert marketplace["name"] == "mailferret"
    assert isinstance(marketplace["owner"]["name"], str)
    for entry in marketplace["plugins"]:
        assert entry == {**entry, "name": "mailferret", "source": "./plugin"}


def test_constraints_pin_exactly_without_hashes() -> None:
    text = (PLUGIN / "constraints.txt").read_text(encoding="utf-8")
    assert "--hash" not in text
    lines = text.splitlines()
    reqs = [line.split(";")[0].strip() for line in lines if line and not line[0].isspace()]
    reqs = [r for r in reqs if not r.startswith("#")]
    assert reqs
    assert all("==" in r for r in reqs)
    names = {r.split("==")[0] for r in reqs}
    assert "mailferret" not in names


def test_constraints_exclude_dev_dependencies() -> None:
    text = (PLUGIN / "constraints.txt").read_text(encoding="utf-8")
    names = {line.split("==")[0] for line in text.splitlines() if re.match(r"[a-z0-9]", line)}
    dev = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    for requirement in dev["dependency-groups"]["dev"]:
        assert re.split(r"[<>=!~ ]", requirement)[0] not in names
    assert not {"mailferret", "ruff", "mypy", "pytest"} & names


def test_runtime_dependencies_keep_their_pins_and_no_extras() -> None:
    project = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    dependencies = project["dependencies"]
    assert any(re.fullmatch(r"imapclient==\d+(\.\d+)*", d) for d in dependencies)
    assert "mcp>=2.3,<3" in dependencies
    assert not any("[" in d for d in dependencies)
    assert "optional-dependencies" not in project


def test_the_a9_6_launcher_line_carries_the_a9_2_args_verbatim() -> None:
    text = (REPO / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
    block = re.search(r'^\{"mcpServers": .*\}\}\}$', text, re.M)
    line = re.search(r"\(`(--no-build [^`]*?)` for the `uvx` launcher", text)
    assert block
    assert line
    args = json.loads(block[0])["mcpServers"]["mailferret"]["args"]
    constraints = ["<constraints>" if a.endswith("/constraints.txt") else a for a in args]
    documented = line[1].replace("<absolute constraints path>", "<constraints>")
    assert shlex.split(documented) == constraints
