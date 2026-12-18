import json
import traceback

import pytest
from pydantic import ConfigDict, ValidationError

from mailferret.config import ConfigError, parse
from mailferret.config.schema import _Strict
from mailferret.limits import CEILINGS as LIMIT_CEILINGS
from mailferret.limits import FETCH_LINE_ALLOWANCE_BYTES

ACCOUNT = """
[accounts.work]
host = "imap.example.com"
port = 993
tls = "implicit"
login = "user@example.com"
"""


def test_minimal_account_parses() -> None:
    config = parse("schema_version = 1\n" + ACCOUNT)
    assert config.accounts["work"].effective_port == 993
    assert config.accounts["work"].credential_backend == "keyring"


def test_empty_config_has_no_accounts() -> None:
    assert parse("").accounts == {}


KEY_RULE = "secret-named keys are not allowed"


@pytest.mark.parametrize("key", ["password", "token", "secret", "api_key", "Passphrase"])
def test_secret_named_keys_rejected_without_echoing_value(key: str) -> None:
    with pytest.raises(ConfigError) as info:
        parse(ACCOUNT + f'{key} = "hunter2-value"\n')
    assert KEY_RULE in str(info.value)
    assert "hunter2-value" not in str(info.value)


@pytest.mark.parametrize(
    "section",
    [
        "",
        "[accounts.work.aliases]",
        "[limits]",
        "[accounts.work.credential_command]",
        "[presets.x]",
    ],
)
def test_secret_named_keys_rejected_in_every_section(section: str) -> None:
    text = ACCOUNT if section == "" else ACCOUNT + section + "\n"
    with pytest.raises(ConfigError) as info:
        parse(text + 'token = "hunter2-value"\n')  # pii-check: ignore
    assert KEY_RULE in str(info.value)
    assert "hunter2-value" not in str(info.value)


def test_secret_rule_holds_where_extra_keys_are_allowed() -> None:
    class Loose(_Strict):
        model_config = ConfigDict(extra="allow")

    assert Loose.model_validate({"colour": "red"}).model_dump() == {"colour": "red"}
    with pytest.raises(ValidationError, match=KEY_RULE):
        Loose.model_validate({"api_key": "hunter2-value"})  # pii-check: ignore


def test_unknown_key_rejected() -> None:
    with pytest.raises(ConfigError):
        parse(ACCOUNT + 'colour = "red"\n')


def test_unknown_preset_key_rejected_without_echoing_value() -> None:
    marker = "x-marker"
    with pytest.raises(ConfigError) as info:
        parse(f'[presets.x]\nhost = "h.example.org"\ncolour = "{marker}"\n')
    error = info.value
    assert marker not in str(error)
    assert marker not in "".join(traceback.format_exception(error))
    assert error.__context__ is None
    assert error.__cause__ is None


def test_invalid_preset_name_rejected() -> None:
    with pytest.raises(ConfigError):
        parse('[presets.""]\nhost = "h.example.org"\n')


def test_credential_env_outside_allowlist_rejected() -> None:
    text = (
        ACCOUNT.replace('tls = "implicit"', 'tls = "implicit"\ncredential_backend = "command"')
        + '[accounts.work.credential_command]\nget = ["/usr/bin/pass", "show", "x"]\n'
        + '[accounts.work.credential_command.env]\nLD_PRELOAD = "/tmp/x.so"\n'
    )
    with pytest.raises(ConfigError):
        parse(text)


def test_credential_env_allowlisted_name_accepted() -> None:
    text = (
        ACCOUNT.replace('tls = "implicit"', 'tls = "implicit"\ncredential_backend = "command"')
        + '[accounts.work.credential_command]\nget = ["/usr/bin/pass", "show", "x"]\n'
        + "[accounts.work.credential_command.env]\n"
        + 'PASSWORD_STORE_GPG_OPTS = "--pinentry-mode=error"\n'
    )
    assert parse(text).accounts["work"].credential_command is not None


def test_command_backend_needs_command() -> None:
    with pytest.raises(ConfigError):
        parse(
            ACCOUNT.replace('tls = "implicit"', 'tls = "implicit"\ncredential_backend = "command"')
        )


@pytest.mark.parametrize("account_id", ["Work", "-a", "a" * 33, "a b", ""])
def test_bad_account_id_rejected(account_id: str) -> None:
    with pytest.raises(ConfigError):
        parse(ACCOUNT.replace("accounts.work", f'accounts."{account_id}"'))


def test_default_account_must_exist() -> None:
    with pytest.raises(ConfigError):
        parse('default_account = "ghost"\n' + ACCOUNT)


def test_preset_account_may_omit_host_and_tls() -> None:
    config = parse('[accounts.shop]\npreset = "hetzner"\nlogin = "shop@example.com"\n')
    assert config.accounts["shop"].host is None


def test_preset_less_account_needs_host() -> None:
    with pytest.raises(ConfigError):
        parse('[accounts.shop]\nlogin = "shop@example.com"\n')


def test_smtp_rejects_enabled() -> None:
    parse(ACCOUNT + "[smtp]\nenabled = false\n")
    with pytest.raises(ConfigError):
        parse(ACCOUNT + "[smtp]\nenabled = true\n")


def test_write_rejects_enabled_while_the_release_constant_is_off() -> None:
    parse(ACCOUNT + "[accounts.work.write]\nenabled = false\n")
    with pytest.raises(ConfigError, match="writes cannot be enabled in this version"):
        parse(ACCOUNT + '[accounts.work.write]\nenabled = true\noperations = ["move"]\n')


def floor_of(key: str) -> int:
    """The lowest value a key accepts: 1, but the line total must still hold one message."""
    if key == "max_response_line_bytes":
        return LIMIT_CEILINGS["max_line_bytes"] + FETCH_LINE_ALLOWANCE_BYTES
    return 1


@pytest.mark.parametrize(("key", "ceiling"), sorted(LIMIT_CEILINGS.items()))
def test_limit_may_lower_but_not_raise(key: str, ceiling: int) -> None:
    parse(f"[limits]\n{key} = {ceiling}\n")
    parse(f"[limits]\n{key} = {floor_of(key)}\n")
    with pytest.raises(ConfigError):
        parse(f"[limits]\n{key} = {ceiling + 1}\n")
    with pytest.raises(ConfigError):
        parse(f"[limits]\n{key} = 0\n")


@pytest.mark.parametrize(
    "text",
    [
        "max_response_line_bytes = 1",
        f"max_response_line_bytes = {LIMIT_CEILINGS['max_line_bytes']}",
        "max_line_bytes = 1048576\nmax_response_line_bytes = 1048577",
    ],
)
def test_a_line_total_that_cannot_hold_one_message_is_a_config_error(text: str) -> None:
    with pytest.raises(ConfigError, match="max_response_line_bytes") as err:
        parse(f"[limits]\n{text}\n")
    assert "Traceback" not in str(err.value)


def test_a_lowered_line_cap_lowers_the_floor_of_the_line_total() -> None:
    smallest = FETCH_LINE_ALLOWANCE_BYTES + 1024
    parse(f"[limits]\nmax_line_bytes = 1024\nmax_response_line_bytes = {smallest}\n")
    with pytest.raises(ConfigError):
        parse(f"[limits]\nmax_line_bytes = 1024\nmax_response_line_bytes = {smallest - 1}\n")


def test_unknown_limit_rejected() -> None:
    with pytest.raises(ConfigError):
        parse("[limits]\nmax_everything = 1\n")


def test_invalid_toml_error() -> None:
    with pytest.raises(ConfigError):
        parse("accounts = [")


@pytest.mark.parametrize(
    "text",
    [
        ACCOUNT.replace("port = 993", "port = true"),
        ACCOUNT.replace("port = 993", 'port = "993"'),
        ACCOUNT.replace("port = 993", "port = 993.0"),
        "[limits]\nmax_page_size = true\n",
        '[limits]\nmax_page_size = "50"\n',
        "schema_version = true\n",
        "schema_version = 2\n",
        ACCOUNT + "[accounts.work.write]\nenabled = 0\n",
        ACCOUNT + '[accounts.work.write]\nenabled = "false"\n',
        "[smtp]\nenabled = 0\n",
    ],
)
def test_toml_values_are_not_coerced(text: str) -> None:
    with pytest.raises(ConfigError):
        parse(text)


@pytest.mark.parametrize(
    "text",
    [
        ACCOUNT.replace('host = "imap.example.com"', 'host = ""'),
        '[accounts.shop]\npreset = ""\nlogin = "shop@example.com"\n',
        '[accounts.shop]\npreset = "x"\nhost = ""\nlogin = "shop@example.com"\n',
        ACCOUNT + '[accounts.work.aliases]\nplus_separator = ""\n',
    ],
)
def test_empty_strings_rejected(text: str) -> None:
    with pytest.raises(ConfigError):
        parse(text)


def _account(**fields: str) -> str:
    body = {
        "host": '"imap.example.com"',
        "tls": '"implicit"',
        "login": '"user@example.com"',
        **fields,
    }
    return "[accounts.work]\n" + "".join(f"{key} = {value}\n" for key, value in body.items())


def _command_account(command: str) -> str:
    return (
        _account(credential_backend='"command"') + "[accounts.work.credential_command]\n" + command
    )


CONTROL = [
    "\\r",
    "\\n",
    "\\u0000",
    "\\u001f",
    "\\u007f",
    "\\u0085",
    "\\u200b",
    "\\u202e",
    "\\u2028",
    "\\u2029",
]


@pytest.mark.parametrize("char", CONTROL)
@pytest.mark.parametrize("key", ["login", "host", "ca_file"])
def test_account_text_with_control_character_rejected(key: str, char: str) -> None:
    with pytest.raises(ConfigError, match="control or invisible characters") as info:
        parse(_account(**{key: f'"a{char}b"'}))
    assert "a" + char not in str(info.value)


@pytest.mark.parametrize("char", CONTROL)
def test_preset_host_with_control_character_rejected(char: str) -> None:
    with pytest.raises(ConfigError, match="control or invisible characters"):
        parse(f'[presets.mine]\nhost = "a{char}b"\n')


def test_empty_ca_file_rejected() -> None:
    with pytest.raises(ConfigError):
        parse(_account(ca_file='""'))


@pytest.mark.parametrize("key", ["get", "set"])
@pytest.mark.parametrize("argv", ["pass", "./pass", "bin/pass", "~/bin/pass", "C:pass"])
def test_relative_credential_command_rejected(key: str, argv: str) -> None:
    command = '["/usr/bin/pass", "show"]'
    other = "set" if key == "get" else "get"
    text = _command_account(f'{other} = {command}\n{key} = ["{argv}", "show", "hunter2-arg"]\n')
    with pytest.raises(ConfigError, match="absolute") as info:
        parse(text)
    assert argv not in str(info.value)
    assert "hunter2-arg" not in str(info.value)


@pytest.mark.parametrize(
    "argv", ["/usr/bin/pass", "C:\\\\tools\\\\pass.exe", "\\\\\\\\host\\\\share\\\\p"]
)
def test_absolute_credential_command_accepted(argv: str) -> None:
    text = _command_account(f'get = ["{argv}", "show"]\nset = ["{argv}", "insert"]\n')
    assert parse(text).accounts["work"].credential_command is not None


@pytest.mark.parametrize("name", ["Work", "-a", "a" * 33, "a b", ""])
def test_account_preset_must_be_a_preset_name(name: str) -> None:
    with pytest.raises(ConfigError):
        parse(_account(preset=f'"{name}"'))


def test_account_preset_name_accepted() -> None:
    assert parse(_account(preset='"hetzner"')).accounts["work"].preset == "hetzner"


@pytest.mark.parametrize("opts", ["--homedir=/tmp/x", "--pinentry-mode=error --output=/x", "-v"])
def test_gpg_opts_outside_allowlist_rejected_without_echo(opts: str) -> None:
    text = _command_account(
        f'get = ["/usr/bin/pass", "show"]\nenv = {{ PASSWORD_STORE_GPG_OPTS = "{opts}" }}\n'
    )
    with pytest.raises(ConfigError, match="outside the allowlist") as info:
        parse(text)
    assert opts not in str(info.value)


def test_gpg_opts_empty_and_allowed_accepted() -> None:
    for opts in ("", "--quiet --no-tty"):
        text = _command_account(
            f'get = ["/usr/bin/pass", "show"]\nenv = {{ PASSWORD_STORE_GPG_OPTS = "{opts}" }}\n'
        )
        assert parse(text).accounts["work"].credential_command is not None


def test_config_errors_drop_pydantics_value_error_prefix() -> None:
    with pytest.raises(ConfigError) as info:
        parse('default_account = "ghost"\n')
    assert "default_account names no configured account" in str(info.value)
    assert "Value error" not in str(info.value)


def test_an_unsupported_schema_version_names_the_supported_ones() -> None:
    with pytest.raises(ConfigError) as info:
        parse("schema_version = 2\n")
    assert "schema_version: unsupported schema_version; supported: 1" in str(info.value)


def test_error_names_declared_fields_but_not_user_chosen_keys() -> None:
    text = (
        'distinctive_extra = 1\n[accounts.acct-marker]\nlogin = "user@example.com"\n'
        'bogus-marker = 1\nhost = 3\n[presets.preset-marker]\nport = "x"\n'
    )
    with pytest.raises(ConfigError) as info:
        parse(text)
    message = str(info.value)
    for marker in ("distinctive_extra", "acct-marker", "bogus-marker", "preset-marker"):
        assert marker not in message
    assert "accounts.<key>.host" in message
    assert "presets.<key>.port" in message
    assert "<key>" in message


@pytest.mark.parametrize(
    "text",
    [
        _command_account(
            'get = ["/bin/x"]\nset = ["/bin/y"]\nenv = { DISTINCT_ENV_MARKER = "v" }\n'
        ),
        _command_account(
            'get = ["/bin/x"]\nset = ["/bin/y"]\n'
            'env = { PASSWORD_STORE_GPG_OPTS = "--distinct-opt-marker" }\n'
        ),
        _account(**{"distinct-key-marker": "1"}),
        "schema_version = 99\n",
    ],
)
def test_validator_messages_never_echo_file_content(text: str) -> None:
    with pytest.raises(ConfigError) as info:
        parse(text)
    assert "marker" not in str(info.value).lower()


def test_own_mta_is_an_optional_plain_host_name() -> None:
    assert parse(ACCOUNT).accounts["work"].aliases.own_mta is None
    text = ACCOUNT + '[accounts.work.aliases]\nown_mta = "mx.example.com"\n'
    assert parse(text).accounts["work"].aliases.own_mta == "mx.example.com"


@pytest.mark.parametrize(
    "value",
    ["", "mx example.com", "mx.example.com>", "a@example.com", "mx(c).example.com", '"mx"', "a;b"],
)
def test_own_mta_rejects_anything_but_a_plain_host_name(value: str) -> None:
    with pytest.raises(ConfigError):
        parse(ACCOUNT + f'[accounts.work.aliases]\nown_mta = "{value}"\n')


@pytest.mark.parametrize(
    "value",
    [
        "http://www.postfix.org/local.8.html",
        "ftp://www.postfix.org/x",
        "www.postfix.org/local.8.html",
        "https://",
        "https://user@www.postfix.org/x",  # pii-check: ignore
        "https://www.postfix.org/a b",
        "https://www.postfix.org/a\\b",
        "https://www.postfix.org/a​b",
        "https://www.postfix.org/a\nb",
        "https://[::1/x",
        "https://www.postfix.org:port/x",
        "",
    ],
)
def test_preset_source_must_be_a_plain_https_url(value: str) -> None:
    with pytest.raises(ConfigError):
        parse(f'[presets.x]\nhost = "h.example.org"\nsource = {json.dumps(value)}\n')


def test_preset_source_accepts_an_https_url() -> None:
    url = "https://docs.example.org/page#part"
    config = parse(f'[presets.x]\nhost = "h.example.org"\nsource = "{url}"\n')
    assert config.presets["x"].source == url
