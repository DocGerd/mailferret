from __future__ import annotations

import pytest

from mailferret.config import ConfigError, parse
from mailferret.config.schema import WriteConfig
from mailferret.limits import MAX_FOLDER_NAME_BYTES

ACCOUNT = (
    '[accounts.work]\nhost = "imap.example.com"\ntls = "implicit"\nlogin = "user@example.com"\n'
)


def write(body: str) -> WriteConfig:
    return parse(ACCOUNT + "[accounts.work.write]\n" + body).accounts["work"].write


def test_the_defaults_switch_everything_off() -> None:
    for section in (parse(ACCOUNT), parse(ACCOUNT + "[accounts.work.write]\n")):
        cfg = section.accounts["work"].write
        assert cfg.enabled is False
        assert cfg.operations == []
        assert cfg.trash_folder is None
        assert cfg.protected_folders == []
        assert cfg.max_messages == 25
        assert cfg.max_rename_folders == 25


def test_a_full_section_parses() -> None:
    cfg = write(
        'enabled = true\noperations = ["move", "trash", "create_folder", "delete_folder"]\n'
        'trash_folder = "Trash"\nprotected_folders = ["Archive"]\nmax_messages = 100\n'
    )
    assert cfg.enabled is True
    assert cfg.operations == ["move", "trash", "create_folder", "delete_folder"]
    assert cfg.trash_folder == "Trash"
    assert cfg.protected_folders == ["Archive"]
    assert cfg.max_messages == 100


def test_smtp_cannot_be_enabled() -> None:
    with pytest.raises(ConfigError, match="cannot be enabled in this version"):
        parse("[smtp]\nenabled = true\n")


def test_enabled_needs_an_operation() -> None:
    with pytest.raises(ConfigError, match="at least one operation"):
        write("enabled = true\n")
    assert write('enabled = false\noperations = ["move"]\n').enabled is False


@pytest.mark.parametrize("value", [1, 100])
def test_max_messages_bounds_are_accepted(value: int) -> None:
    assert write(f"max_messages = {value}\n").max_messages == value


@pytest.mark.parametrize("value", ["0", "-1", "101", "true", '"25"', "25.0"])
def test_max_messages_outside_the_bounds_or_not_an_int_is_rejected(value: str) -> None:
    with pytest.raises(ConfigError):
        write(f"max_messages = {value}\n")


@pytest.mark.parametrize(
    "body",
    [
        "confirm = false\n",
        'operations = ["copy"]\n',
        'operations = ["move", "move"]\n',
        "enabled = 0\n",
        'enabled = "false"\n',
        'operations = "move"\n',
        'trash_folder = ""\n',
        'trash_folder = "a\\nb"\n',
        'trash_folder = "a\\u007fb"\n',
        'trash_folder = "a\\u2028b"\n',
        'protected_folders = ["Tra\\u200bsh"]\n',
        'trash_folder = "INBOX"\n',
        'trash_folder = "inbox"\n',
        'trash_folder = "Trash"\nprotected_folders = ["Trash"]\n',
        'protected_folders = [""]\n',
        'protected_folders = ["a\\u0000b"]\n',
        'protected_folders = ["Archive", 1]\n',
        f'trash_folder = "{"a" * (MAX_FOLDER_NAME_BYTES + 1)}"\n',
        f'protected_folders = ["{"a" * (MAX_FOLDER_NAME_BYTES + 1)}"]\n',
        f'protected_folders = ["{"\u00e9" * (MAX_FOLDER_NAME_BYTES // 2 + 1)}"]\n',
    ],
)
def test_rejected_forms_even_when_disabled(body: str) -> None:
    with pytest.raises(ConfigError):
        write(body)


def test_folder_names_at_the_cap_and_inbox_as_protected_are_accepted() -> None:
    name = "\u00e9" * (MAX_FOLDER_NAME_BYTES // 2)
    cfg = write(f'trash_folder = "{name}"\nprotected_folders = ["INBOX", "{"a" * 1024}"]\n')
    assert cfg.trash_folder == name
    assert "INBOX" in cfg.protected_folders


@pytest.mark.parametrize(
    "body",
    [
        'operations = ["rename_folder"]\n',
        'enabled = false\noperations = ["rename_folder"]\n',
        'enabled = true\noperations = ["rename_folder"]\n',
        'enabled = true\noperations = ["move", "rename_folder"]\n',
    ],
)
def test_rename_folder_is_rejected_by_this_version(body: str) -> None:
    with pytest.raises(ConfigError, match="rename_folder cannot be enabled in this version"):
        write(body)


@pytest.mark.usefixtures("rename_enableable")
def test_rename_folder_parses_once_the_constant_is_lifted() -> None:
    cfg = write('enabled = true\noperations = ["rename_folder"]\nmax_rename_folders = 100\n')
    assert cfg.operations == ["rename_folder"]
    assert cfg.max_rename_folders == 100


@pytest.mark.parametrize("value", [1, 100])
def test_max_rename_folders_bounds_are_accepted(value: int) -> None:
    assert write(f"max_rename_folders = {value}\n").max_rename_folders == value


@pytest.mark.parametrize("value", ["0", "-1", "101", "true", '"25"', "25.0"])
def test_max_rename_folders_outside_the_bounds_or_not_an_int_is_rejected(value: str) -> None:
    with pytest.raises(ConfigError):
        write(f"max_rename_folders = {value}\n")
