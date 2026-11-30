from __future__ import annotations

import json
from pathlib import Path

from mailferret.registration.plugin import (
    PluginInstall,
    _from_list,
    _from_record,
    describe,
    detect_plugins,
)
from tests.unit.registration.support import fake_claude, posix_only, services

LISTED = json.dumps(
    [
        {"id": "mailferret@mailferret", "scope": "user", "enabled": True},
        {
            "id": "mailferret@other",
            "scope": "project",
            "projectPath": "/home/<user>/proj",
            "enabled": False,
        },
        {"id": "mailferret@builtin", "scope": "user", "enabled": True},
        {"id": "unrelated@mailferret", "scope": "user", "enabled": True},
        "junk",
    ]
)


@posix_only
def test_cli_listing_reports_scope_and_project_path(tmp_path: Path) -> None:
    claude = fake_claude(tmp_path, plugins=LISTED)
    found = detect_plugins(str(claude), services(tmp_path))
    assert found == [
        PluginInstall("mailferret@mailferret", "user", None, True),
        PluginInstall("mailferret@other", "project", "/home/<user>/proj", False),
    ]
    text = "\n".join(describe(found))
    assert "projectPath=/home/<user>/proj" in text
    assert "per directory" in text
    assert "claude plugin disable mailferret@mailferret" in text
    assert "claude plugin uninstall mailferret@other -s project" in text


def _record(home: Path, data: object) -> None:
    path = home / ".claude" / "plugins" / "installed_plugins.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_install_record_is_read_without_the_cli(tmp_path: Path) -> None:
    s = services(tmp_path)
    _record(
        s.home,
        {
            "version": 2,
            "plugins": {
                "mailferret@mailferret": [
                    {"scope": "project", "projectPath": "/home/<user>/p"},
                    {"scope": "user"},
                ],
                "x@builtin": [{"scope": "user"}],
            },
        },
    )
    found = detect_plugins(None, s)
    assert [(i.scope, i.project_path, i.enabled) for i in found] == [
        ("project", "/home/<user>/p", None),
        ("user", None, None),
    ]
    assert "enabled here=unknown" in "\n".join(describe(found))


@posix_only
def test_a_garbled_cli_falls_back_to_the_record(tmp_path: Path) -> None:
    s = services(tmp_path)
    _record(s.home, {"plugins": {"mailferret@m": [{"scope": "user"}]}})
    claude = fake_claude(tmp_path, plugins="not json")
    assert [i.id for i in detect_plugins(str(claude), s)] == ["mailferret@m"]


def test_missing_or_malformed_record_means_no_plugin(tmp_path: Path) -> None:
    s = services(tmp_path)
    assert detect_plugins(None, s) == []
    _record(s.home, ["not", "an", "object"])
    assert detect_plugins(None, s) == []


def test_ids_are_quoted_and_control_characters_masked() -> None:
    nasty = PluginInstall("mailferret@a b\x1b[31m", "user")
    text = "\n".join(describe([nasty]))
    assert "\x1b" not in text
    assert "'mailferret@a b?[31m'" in text


def test_a_deeply_nested_document_is_no_listing_and_no_record(tmp_path: Path) -> None:
    deep = "[" * 200_000
    assert _from_list(deep) is None
    record = tmp_path / "installed_plugins.json"
    record.write_text(deep, encoding="utf-8")
    assert _from_record(record) == []


@posix_only
def test_a_deeply_nested_cli_listing_falls_back_to_the_record(tmp_path: Path) -> None:
    s = services(tmp_path)
    _record(s.home, {"plugins": {"mailferret@m": [{"scope": "user"}]}})
    claude = fake_claude(tmp_path, plugins="[" * 200_000)
    assert [i.id for i in detect_plugins(str(claude), s)] == ["mailferret@m"]
