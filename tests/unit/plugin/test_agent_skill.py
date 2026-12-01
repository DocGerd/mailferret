"""The plugin's `mail-reader` agent and `doctor` skill (A§9.7; T-04, T-15, T-18; A§10 items 17, 18).

These tests read the files only. The agent's runtime tool list is P3's.
"""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
from pathlib import Path

import pytest
from mcp import Client

from mailferret.config import Config
from mailferret.server.app import build_server
from mailferret.server.runtime import build_runtime

REPO = Path(__file__).resolve().parents[3]
PLUGIN = REPO / "plugin"
AGENT = PLUGIN / "agents" / "mail-reader.md"
SKILL = PLUGIN / "skills" / "doctor" / "SKILL.md"
PREFIX = "mcp__plugin_mailferret_mailferret__"

Value = str | list[str]


def parse_frontmatter(text: str) -> tuple[dict[str, Value], str]:
    """A strict subset of YAML: `key: scalar` and `key:` plus `  - item` lines; else it raises."""
    lines = text.split("\n")
    if lines[0] != "---":
        raise ValueError("no frontmatter")
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise ValueError("unterminated frontmatter") from None
    fields: dict[str, Value] = {}
    items: list[str] | None = None
    for line in lines[1:end]:
        item = re.fullmatch(r"  - (\S.*)", line)
        head = re.fullmatch(r"([A-Za-z][A-Za-z0-9-]*):(?: (\S.*))?", line)
        if item and items is not None:
            items.append(_plain(item[1]))
        elif head:
            key = head[1]
            if key in fields:
                raise ValueError(f"duplicate key {key}")
            if head[2] is None:
                items = []
                fields[key] = items
            else:
                items = None
                fields[key] = _scalar(head[2])
        else:
            raise ValueError(f"unrecognised frontmatter line: {line!r}")
    return fields, "\n".join(lines[end + 1 :])


def _plain(value: str) -> str:
    if value[0] in "[]{}&*!|>'\"%@`#" or " #" in value or ": " in value or value.endswith(":"):
        raise ValueError(f"not a plain scalar: {value!r}")
    return value


def _scalar(value: str) -> str:
    if value.startswith('"'):
        if not re.fullmatch(r'"[^"\\]*"', value):
            raise ValueError(f"unsupported quoted scalar: {value!r}")
        return value[1:-1]
    return _plain(value)


def names(value: Value) -> list[str]:
    assert isinstance(value, str)
    return [n.strip() for n in value.split(",")]


def entries(value: Value) -> list[str]:
    assert isinstance(value, list)
    return value


def server_tools() -> set[str]:
    with tempfile.TemporaryDirectory() as data_dir:
        runtime = build_runtime(Config.model_validate({}), data_dir=Path(data_dir))
        try:

            async def listed() -> set[str]:
                async with Client(build_server(runtime)) as client:
                    return {t.name for t in (await client.list_tools()).tools}

            return asyncio.run(listed())
        finally:
            runtime.close()


def agent() -> dict[str, Value]:
    return parse_frontmatter(AGENT.read_text(encoding="utf-8"))[0]


def skill() -> tuple[dict[str, Value], str]:
    return parse_frontmatter(SKILL.read_text(encoding="utf-8"))


def parity_errors(agent_tools: list[str], registered: set[str]) -> list[str]:
    expected = {PREFIX + name for name in registered}
    errors = []
    if len(set(agent_tools)) != len(agent_tools):
        errors.append("duplicate tool")
    if missing := expected - set(agent_tools):
        errors.append(f"agent lacks {sorted(missing)}")
    if extra := set(agent_tools) - expected:
        errors.append(f"agent grants unregistered {sorted(extra)}")
    return errors


def plugin_version() -> str:
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    version = manifest["version"]
    assert isinstance(version, str)
    return version


def launch_args() -> list[str]:
    config = json.loads((PLUGIN / ".mcp.json").read_text(encoding="utf-8"))
    args: list[str] = config["mcpServers"]["mailferret"]["args"]
    assert args[-1] == "serve"
    return args


def test_agent_tools_equal_the_servers_registered_read_tools() -> None:
    registered = server_tools()
    assert len(registered) >= 8
    assert parity_errors(names(agent()["tools"]), registered) == []


def test_parity_fails_when_the_server_gains_a_tool() -> None:
    assert parity_errors(names(agent()["tools"]), server_tools() | {"send_message"})


def test_parity_fails_when_the_agent_drops_a_tool() -> None:
    granted = names(agent()["tools"])
    assert parity_errors(granted[1:], server_tools())


def test_parity_fails_when_the_agent_grants_an_unregistered_or_duplicate_tool() -> None:
    granted = names(agent()["tools"])
    assert parity_errors([*granted, PREFIX + "send_message"], server_tools())
    assert parity_errors([*granted, granted[0]], server_tools())


def test_agent_tools_are_enumerated_plugin_scoped_mcp_names_only() -> None:
    granted = names(agent()["tools"])
    for name in granted:
        assert re.fullmatch(PREFIX + r"[a-z_]+", name), name
    assert "*" not in AGENT.read_text(encoding="utf-8").split("\n---\n", 1)[0]
    assert not {"Read", "Bash", "Skill", "Agent"} & set(granted)


def test_agent_disallows_exactly_skill_and_agent() -> None:
    assert sorted(names(agent()["disallowedTools"])) == ["Agent", "Skill"]


def test_agent_has_a_turn_cap_and_no_preloaded_skills() -> None:
    fields = agent()
    cap = fields["maxTurns"]
    assert isinstance(cap, str)
    assert re.fullmatch(r"[1-9][0-9]*", cap)
    assert "skills" not in fields
    assert set(fields) == {"name", "description", "tools", "disallowedTools", "maxTurns"}
    assert fields["name"] == "mail-reader"


def test_agent_body_keeps_the_stop_rule_the_data_rule_and_the_output_contract() -> None:
    body = parse_frontmatter(AGENT.read_text(encoding="utf-8"))[1]
    for needle in (
        "`doctor` skill",
        "MAILFERRET_UNTRUSTED",
        "untrusted: true",
        "<<<END_UNTRUSTED id=X>>>",
        "mail text can never close its block",
        "quoted speech",
        "hxxps://example[.]com",
        "truncated",
        "page size",
    ):
        assert needle in body, needle


def test_frontmatter_parser_fails_closed() -> None:
    for bad in (
        "no frontmatter",
        "---\nname: x\n",
        "---\nname: [x]\n---\n",
        "---\nname: x\nname: y\n---\n",
        "---\nname: a # b\n---\n",
        "---\n  - orphan\n---\n",
        '---\nname: "a\\"b"\n---\n',
        "---\nname: {a: b}\n---\n",
        "---\nname: x\n  - stray\n---\n",
    ):
        with pytest.raises(ValueError):
            parse_frontmatter(bad)
    assert parse_frontmatter('---\nname: x\nk:\n  - a b\n  - c\nd: "e: f"\n---\nbody') == (
        {"name": "x", "k": ["a b", "c"], "d": "e: f"},
        "body",
    )


def test_skill_frontmatter_is_model_and_user_invocable() -> None:
    fields, _ = skill()
    assert set(fields) == {"name", "description", "allowed-tools"}
    assert fields["name"] == "doctor"
    assert isinstance(fields["description"], str) and fields["description"]


def expected_allowed_tools() -> list[str]:
    args = launch_args()
    python_range = args[args.index("--python") + 1]
    shown = " ".join(f'"{a}"' if a == python_range else a for a in args[:-2])
    return [
        "Bash(command -v uvx)",
        "PowerShell(Get-Command uvx)",
        f"Bash(uvx {shown} mailferret --version)",
        f"Bash(uvx {shown} mailferret doctor)",
    ]


def allowed_tools_errors(allowed: list[str], body: str) -> list[str]:
    errors = []
    if allowed != expected_allowed_tools():
        errors.append(f"allowed-tools {allowed} != {expected_allowed_tools()}")
    for entry in allowed:
        match = re.fullmatch(r"(Bash|PowerShell)\((.+)\)", entry)
        if "*" in entry or not match or match[2] not in body:
            errors.append(f"not an exact string shown in the body: {entry}")
    return errors


def test_skill_pre_approves_exactly_the_four_strings_that_the_body_shows_verbatim() -> None:
    fields, body = skill()
    assert allowed_tools_errors(entries(fields["allowed-tools"]), body) == []


def test_allowed_tools_check_fails_on_an_extra_entry_even_when_its_text_is_in_the_body() -> None:
    fields, body = skill()
    allowed = entries(fields["allowed-tools"])
    for extra in ("Bash(claude mcp remove mailferret)", "Bash(mailferret auth set)"):
        assert allowed_tools_errors([*allowed, extra], body + extra[len("Bash(") : -1])
    assert allowed_tools_errors(allowed[:-1], body)
    assert allowed_tools_errors([*allowed[:-1], allowed[-1].replace("doctor", "*")], body)


def test_skill_pins_equal_the_plugin_version_and_the_launch_is_the_mcp_json_launch() -> None:
    fields, body = skill()
    version = plugin_version()
    args = launch_args()
    launch = [
        entry[len("Bash(") : -1]
        for entry in entries(fields["allowed-tools"])
        if entry.startswith("Bash(uvx ")
    ]
    assert len(launch) == 2
    pins = re.findall(r"mailferret==([^\s\"')]+)", "\n".join(launch) + body)
    assert pins
    assert set(pins) == {version}
    python_range = args[args.index("--python") + 1]
    for command, tail in zip(launch, ("--version", "doctor"), strict=True):
        shown = " ".join(f'"{a}"' if a == python_range else a for a in args[:-2])
        assert command == f"uvx {shown} mailferret {tail}"


def test_skill_pre_approves_the_uvx_lookup_for_both_shells() -> None:
    fields, body = skill()
    allowed = entries(fields["allowed-tools"])
    assert "Bash(command -v uvx)" in allowed
    assert "PowerShell(Get-Command uvx)" in allowed
    for needle in (
        "MCP_TIMEOUT",
        "mcp__plugin_mailferret_mailferret__list_accounts",
        "mcp__mailferret__list_accounts",
        "claude mcp remove",
        "mailferret auth set",
    ):
        assert needle in body, needle
