import os
import stat
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mailferret.config import (
    ConfigError,
    default_data_dir,
    load,
    parse,
    paths,
    resolve_location,
    write,
)
from mailferret.config.paths import default_config_path as real_default_config_path
from mailferret.limits import MAX_CONFIG_BYTES

ACCOUNT = """# keep me
[accounts.work]
host = "imap.example.com"
tls = "implicit"
login = "user@example.com"
"""


@pytest.fixture(autouse=True)
def _isolated_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("MAILFERRET_CONFIG", raising=False)
    sandbox = tmp_path / "default" / "config.toml"
    monkeypatch.setattr(paths, "default_config_path", lambda: sandbox)


def test_missing_default_file_means_no_accounts() -> None:
    assert load().accounts == {}


def test_missing_env_override_means_no_accounts_not_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = paths.default_config_path()
    default.parent.mkdir(parents=True)
    default.write_text(ACCOUNT)
    assert "work" in load().accounts
    monkeypatch.setenv("MAILFERRET_CONFIG", str(tmp_path / "missing.toml"))
    assert load().accounts == {}


def test_missing_flag_means_no_accounts_not_default(tmp_path: Path) -> None:
    default = paths.default_config_path()
    default.parent.mkdir(parents=True)
    default.write_text(ACCOUNT)
    assert load(tmp_path / "missing.toml").accounts == {}


def test_flag_beats_env(tmp_path: Path) -> None:
    flag, env = tmp_path / "a.toml", tmp_path / "b.toml"
    location = resolve_location(flag, {"MAILFERRET_CONFIG": str(env)})
    assert location.path == flag
    assert location.overridden


def test_env_beats_default(tmp_path: Path) -> None:
    location = resolve_location(None, {"MAILFERRET_CONFIG": str(tmp_path / "b.toml")})
    assert location.path == tmp_path / "b.toml"


def test_empty_env_falls_back_to_default() -> None:
    location = resolve_location(None, {"MAILFERRET_CONFIG": ""})
    assert location.path == paths.default_config_path()
    assert not location.overridden


@pytest.mark.skipif(sys.platform == "win32", reason="XDG applies to POSIX")
def test_default_path_follows_xdg(tmp_path: Path) -> None:
    assert real_default_config_path() == tmp_path / "xdg" / "mailferret" / "config.toml"


def test_write_then_load_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "config.toml"
    config = parse(ACCOUNT)
    write(config, path)
    assert load(path) == config


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_write_modes_and_no_leftover(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "config.toml"
    write(parse(ACCOUNT), path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert [p.name for p in path.parent.iterdir()] == ["config.toml"]


def test_write_keeps_comments(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(ACCOUNT)
    write(parse(ACCOUNT.replace("work", "other")), path)
    text = path.read_text()
    assert "# keep me" in text
    assert "other" in text
    assert "accounts.work" not in text
    assert load(path).accounts.keys() == {"other"}


def _chain(error: BaseException) -> list[BaseException]:
    seen: list[BaseException] = []
    pending: list[BaseException | None] = [error]
    while pending:
        item = pending.pop()
        if item is not None and item not in seen:
            seen.append(item)
            pending += [item.__cause__, item.__context__]
    return seen


@pytest.mark.parametrize(
    ("content", "marker"),
    [
        (ACCOUNT.encode() + b'password = "hunter2-value"\n', "hunter2-value"),  # pii-check: ignore
        (b'password = "hunter2-value"\naccounts = [\n', "hunter2-value"),  # pii-check: ignore
        (b'# file-text-marker\nlogin = "\xff\xfe"\n', "file-text-marker"),
    ],
    ids=["validation", "toml-syntax", "undecodable"],
)
def test_invalid_file_error_does_not_leak_values(
    tmp_path: Path, content: bytes, marker: str
) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(content)
    with pytest.raises(ConfigError) as info:
        load(path)
    assert marker not in str(info.value)
    assert _chain(info.value) == [info.value]
    assert info.value.__context__ is None
    assert info.value.__cause__ is None


A7_EXAMPLE = """schema_version = 1
default_account = "work"            # optional

[limits]                            # optional
max_body_chars = 50000              # L-03
max_page_size = 100                 # L-15

[accounts.work]
preset = "generic"
host = "imap.example.com"
port = 993
tls = "implicit"                    # implicit | starttls
login = "user@example.com"
credential_backend = "keyring"      # keyring | command
# ca_file = "/path/to/ca.pem"       # added to the system trust store

[accounts.work.aliases]
domains = ["example.com"]
plus_separator = "+"
header_priority = ["Delivered-To", "X-Original-To", "To", "Cc"]

[accounts.shop]
preset = "hetzner"                  # supplies host, port and TLS mode
login = "shop@example.com"
credential_backend = "command"

[accounts.shop.credential_command]
get = ["/usr/bin/pass", "show", "mailferret/shop"]
set = ["/usr/bin/pass", "insert", "--multiline", "--force", "mailferret/shop"]
env = { PASSWORD_STORE_GPG_OPTS = "--pinentry-mode=error" }   # allowlisted names only
"""


def test_write_leaves_the_example_config_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(A7_EXAMPLE)
    write(parse(A7_EXAMPLE), path)
    assert path.read_text() == A7_EXAMPLE


def test_write_keeps_inline_table_comment_when_it_changes(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(A7_EXAMPLE)
    changed = A7_EXAMPLE.replace("--pinentry-mode=error", "--quiet")
    write(parse(changed), path)
    assert path.read_text() == changed
    assert "# allowlisted names only" in path.read_text()


def test_write_does_not_reorder_out_of_order_tables(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    text = (
        "schema_version = 1\n\n"
        '[accounts.a]\nhost = "h"\ntls = "implicit"\nlogin = "a@example.com"\n'
        "\n[limits]\nmax_page_size = 5\n"
        '\n[accounts.b]\nhost = "h"\ntls = "implicit"\nlogin = "b@example.com"\n'
    )
    path.write_text(text)
    write(parse(text), path)
    assert path.read_text() == text
    changed = text.replace("max_page_size = 5", "max_page_size = 6")
    write(parse(changed), path)
    assert path.read_text() == changed


def test_write_adds_only_keys_that_were_set(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    write(parse(ACCOUNT), path)
    assert path.read_text() == (
        "schema_version = 1\n\n"
        "[accounts.work]\n"
        'host = "imap.example.com"\n'
        'tls = "implicit"\n'
        'login = "user@example.com"\n'
    )


def test_write_drops_a_key_set_back_to_its_default(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(ACCOUNT + 'port = 143\n[accounts.work.aliases]\nplus_separator = "+"\n')
    write(parse(ACCOUNT), path)
    text = path.read_text()
    assert load(path) == parse(ACCOUNT)
    assert "port" not in text
    assert "plus_separator" not in text
    assert "# keep me" in text


def test_ca_file_survives_write_and_load(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    config = parse(ACCOUNT + 'ca_file = "/path/to/ca.pem"\n')
    write(config, path)
    assert load(path) == config
    assert load(path).accounts["work"].ca_file == "/path/to/ca.pem"


def test_data_dir_lives_with_the_config_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(paths, "user_data_dir", lambda *a, **k: str(tmp_path / "d"))
    assert default_data_dir() == tmp_path / "d"
    assert default_data_dir.__module__ == "mailferret.config.paths"


CANARY = "hunter2-canary"
NOT_REGULAR = "not a regular file"
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX special files")


def _within(seconds: float, call: Callable[[], object], fifo: Path) -> list[BaseException | None]:
    """Run `call` in a thread; a read that blocks on the FIFO is released afterwards."""
    outcome: list[BaseException | None] = []

    def run() -> None:
        try:
            call()
        except BaseException as exc:
            outcome.append(exc)
        else:
            outcome.append(None)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        os.close(os.open(fifo, os.O_RDWR))
        thread.join(seconds)
        pytest.fail("reading a FIFO blocked")
    return outcome


@posix_only
def test_load_does_not_block_on_a_fifo(tmp_path: Path) -> None:
    fifo = tmp_path / "config.toml"
    os.mkfifo(fifo)
    (error,) = _within(5, lambda: load(fifo), fifo)
    assert isinstance(error, ConfigError)
    assert NOT_REGULAR in str(error)


@posix_only
def test_write_does_not_block_on_a_fifo(tmp_path: Path) -> None:
    fifo = tmp_path / "config.toml"
    os.mkfifo(fifo)
    (error,) = _within(5, lambda: write(parse(ACCOUNT), fifo), fifo)
    assert isinstance(error, ConfigError)
    assert NOT_REGULAR in str(error)
    assert "left untouched" in str(error)
    assert stat.S_ISFIFO(fifo.stat().st_mode)


@posix_only
def test_load_follows_a_symlink_to_a_regular_file(tmp_path: Path) -> None:
    target = tmp_path / "real.toml"
    target.write_text(ACCOUNT)
    link = tmp_path / "config.toml"
    link.symlink_to(target)
    assert "work" in load(link).accounts


@pytest.mark.parametrize("operation", ["load", "write"])
def test_a_directory_is_not_a_config_file(tmp_path: Path, operation: str) -> None:
    path = tmp_path / "config.toml"
    path.mkdir()
    with pytest.raises(ConfigError, match="cannot read config") as info:
        load(path) if operation == "load" else write(parse(ACCOUNT), path)
    assert path.is_dir()
    if sys.platform != "win32":
        assert NOT_REGULAR in str(info.value)


def test_write_refuses_to_replace_a_file_that_does_not_parse(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    broken = f'# my notes\n[accounts.work\nlogin = "{CANARY}"\n'
    path.write_text(broken)
    with pytest.raises(ConfigError, match="left untouched") as info:
        write(parse(ACCOUNT), path)
    assert path.read_text() == broken
    assert CANARY not in str(info.value)
    assert info.value.__context__ is None
    assert list(tmp_path.iterdir()) == [path]


def test_write_refuses_to_replace_a_file_that_is_not_utf8(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(b"# \xff\xfe\n")
    with pytest.raises(ConfigError, match="left untouched"):
        write(parse(ACCOUNT), path)
    assert path.read_bytes() == b"# \xff\xfe\n"


def test_load_reports_a_file_that_is_not_utf8(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(b"\xff\xfe")
    with pytest.raises(ConfigError, match="UnicodeDecodeError"):
        load(path)


@pytest.mark.parametrize(
    "text", [f'key = "{CANARY}\x01"\n', f"{CANARY} = = 1\n", f"a = {CANARY}\n"]
)
def test_invalid_toml_never_echoes_file_text(text: str) -> None:
    with pytest.raises(ConfigError, match="config is not valid TOML") as info:
        parse(text)
    message = str(info.value)
    assert CANARY not in message
    assert "x01" not in message
    assert "Illegal" not in message
    assert info.value.__context__ is None


def test_invalid_toml_reports_the_position() -> None:
    with pytest.raises(ConfigError, match=r"\(line 2, column \d+\)"):
        parse("a = 1\nb = = 2\n")


def test_crlf_files_round_trip_without_doubled_carriage_returns(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(ACCOUNT.replace("\n", "\r\n").encode())
    assert load(path) == parse(ACCOUNT)
    write(parse(ACCOUNT), path)
    assert b"\r\r" not in path.read_bytes()


def test_write_refuses_a_file_with_duplicate_keys(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    text = f'a = "{CANARY}"\na = 2\n'
    path.write_text(text)
    with pytest.raises(ConfigError, match="left untouched") as info:
        write(parse(ACCOUNT), path)
    assert CANARY not in str(info.value)
    assert path.read_text() == text


def _padded(size: int) -> bytes:
    body = ACCOUNT.encode()
    return body + b"#" * (size - len(body) - 1) + b"\n"


def test_a_config_of_exactly_l45_loads(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(_padded(MAX_CONFIG_BYTES))
    assert path.stat().st_size == MAX_CONFIG_BYTES
    assert "work" in load(path).accounts


def test_a_config_over_l45_is_refused_by_load_and_write(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    data = _padded(MAX_CONFIG_BYTES + 1)
    path.write_bytes(data)
    with pytest.raises(ConfigError, match="L-45") as loaded:
        load(path)
    with pytest.raises(ConfigError, match="L-45") as written:
        write(parse(ACCOUNT), path)
    assert "left untouched" in str(written.value)
    assert path.read_bytes() == data
    assert "work" not in str(loaded.value)


def _watch_open(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    opened: list[int] = []
    real = os.open

    def recording(*args: Any, **kwargs: Any) -> int:
        fd = real(*args, **kwargs)
        opened.append(fd)
        return fd

    monkeypatch.setattr(os, "open", recording)
    return opened


def _is_closed(fd: int) -> bool:
    try:
        os.fstat(fd)
    except OSError:
        return True
    return False


@pytest.mark.parametrize("failing", ["fstat", "fdopen"])
def test_the_descriptor_is_closed_when_inspecting_it_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(ACCOUNT)
    opened = _watch_open(monkeypatch)

    def boom(*args: Any, **kwargs: Any) -> None:
        raise OSError("injected")

    monkeypatch.setattr(os, failing, boom)
    with pytest.raises(ConfigError, match="OSError"):
        load(path)
    monkeypatch.undo()
    assert len(opened) == 1
    assert _is_closed(opened[0])


def test_deeply_nested_toml_is_a_config_error() -> None:
    text = "a = " + "[" * 100_000 + "]" * 100_000 + "\n"
    with pytest.raises(ConfigError, match=r"not valid TOML \(nesting too deep\)") as info:
        parse(text)
    assert info.value.__context__ is None


def test_write_refuses_a_deeply_nested_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    text = "a = " + "[" * 100_000 + "]" * 100_000 + "\n"
    path.write_text(text)
    with pytest.raises(ConfigError, match="left untouched"):
        write(parse(ACCOUNT), path)
    assert path.read_text() == text


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions and a non-root user",
)
def test_write_leaves_an_unreadable_config_untouched(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(ACCOUNT.encode())
    path.chmod(0)
    try:
        with pytest.raises(ConfigError, match="left untouched") as info:
            write(parse(ACCOUNT), path)
        assert info.value.__context__ is None
    finally:
        path.chmod(0o600)
    assert path.read_bytes() == ACCOUNT.encode()
    assert list(tmp_path.iterdir()) == [path]
