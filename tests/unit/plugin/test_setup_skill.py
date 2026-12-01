"""The plugin's guide-only `setup` skill (A§9.7; T-20)."""

from __future__ import annotations

import re
from pathlib import Path

from tests.unit.plugin.test_agent_skill import parse_frontmatter

SKILLS = Path(__file__).resolve().parents[3] / "plugin" / "skills"
SETUP = SKILLS / "setup" / "SKILL.md"

RULES = (
    "Never ask for, accept or repeat a password",
    "hidden prompt",
    "Never run `mailferret setup`, `mailferret auth set` or `mailferret auth retry`",
    "`uvx mailferret ...`",
    "`--stdin`",
    "Never read or echo the config",
    "untrusted",
)
ASKS = re.compile(
    r"(enter|type|paste|send|share|give|tell) (me |us )?(your|the|a|its) (\w+ )?password"
    r"|send me|password (here|below)",
    re.IGNORECASE,
)


def rule_errors(body: str) -> list[str]:
    errors = [f"missing rule: {needle}" for needle in RULES if needle not in body]
    errors += [
        f"asks for a password: {m[0]}" for line in body.splitlines() if (m := ASKS.search(line))
    ]
    return errors


def setup() -> tuple[dict[str, str | list[str]], str]:
    return parse_frontmatter(SETUP.read_text(encoding="utf-8"))


def test_setup_frontmatter_is_name_and_description_only() -> None:
    fields, _ = setup()
    assert set(fields) == {"name", "description"}
    assert "allowed-tools" not in fields
    assert fields["name"] == "setup"
    assert isinstance(fields["description"], str) and fields["description"]


def test_setup_body_keeps_the_hard_rules_and_never_asks_for_a_password() -> None:
    assert rule_errors(setup()[1]) == []


def test_rule_check_fails_when_a_rule_is_removed() -> None:
    body = setup()[1]
    for needle in RULES:
        assert rule_errors(body.replace(needle, "")), needle


def test_rule_check_fails_on_a_line_that_asks_for_a_password() -> None:
    body = setup()[1]
    for ask in (
        "Enter your password.",
        "Please send me the app password.",
        "Paste your password here.",
    ):
        assert rule_errors(f"{body}\n{ask}"), ask


def test_skills_directory_holds_exactly_doctor_and_setup() -> None:
    dirs = {p.name for p in SKILLS.iterdir() if p.is_dir()}
    assert dirs == {"doctor", "setup"}
    for name in dirs:
        fields, _ = parse_frontmatter((SKILLS / name / "SKILL.md").read_text(encoding="utf-8"))
        assert fields["name"] == name
