from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
PLUGIN = REPO / "plugin"
_spec = importlib.util.spec_from_file_location(
    "plugin_versions", REPO / "scripts/plugin_versions.py"
)
assert _spec and _spec.loader
versions = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(versions)


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_plugin_manifest() -> None:
    manifest = load(PLUGIN / ".claude-plugin" / "plugin.json")
    assert manifest["name"] == "mailferret"
    assert isinstance(manifest["version"], str)
    assert "userConfig" not in manifest


def test_mcp_json_is_the_a9_2_launch() -> None:
    version = load(PLUGIN / ".claude-plugin" / "plugin.json")["version"]
    assert load(PLUGIN / ".mcp.json") == {
        "mcpServers": {
            "mailferret": {
                "command": "uvx",
                "args": [
                    "--no-build",
                    "--python",
                    f">=3.13,<3.{max(versions.ci_minors(REPO)) + 1}",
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
