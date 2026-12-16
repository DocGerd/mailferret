"""Built-in Postfix and Exim presets reorder alias headers and never promote trust (T-22..T-24)."""

from __future__ import annotations

from urllib.parse import urlsplit

import pytest

from mailferret.aliases import AliasRules, resolve_alias
from mailferret.config import Account, ConfigError, parse
from mailferret.limits import Limits
from mailferret.providers import (
    Preset,
    ProviderError,
    apply_preset,
    builtin_presets,
    resolve_presets,
)

POSTFIX = ["X-Original-To", "Delivered-To", "To", "Cc"]
EXIM = ["Envelope-To", "To", "Cc"]
OWN = "mx.example.com"
TOP = f"from relay.example.net (r.example.net [192.0.2.1]) by {OWN} (Postfix) with ESMTP id 1; Mon"
FORGED = "from x.example.net by other.example.net with SMTP; Mon"
Fields = list[tuple[str, str]]


def _account(body: str = "") -> Account:
    return parse(f'[accounts.a]\nlogin = "user@example.com"\n{body}').accounts["a"]


def _applied(name: str, extra: str = "") -> Account:
    account = _account(f'preset = "{name}"\nhost = "imap.example.com"\n{extra}')
    return apply_preset(account, resolve_presets())


def _resolve(account: Account, fields: Fields) -> tuple[str, str]:
    rules = AliasRules.create(
        account.aliases.domains or ["example.com"],
        account.aliases.plus_separator,
        account.aliases.header_priority,
        account.aliases.own_mta,
    )
    alias = resolve_alias(fields, rules, Limits()).alias
    assert alias is not None
    return alias.address, alias.trust


def test_presets_exist_with_expected_priority() -> None:
    presets = builtin_presets()
    assert presets["mta-postfix"].header_priority == POSTFIX
    assert presets["mta-exim"].header_priority == EXIM
    for name in ("mta-postfix", "mta-exim"):
        assert (presets[name].host, presets[name].port, presets[name].tls) == (
            None,
            None,
            "implicit",
        )


def test_every_priority_preset_cites_an_official_source() -> None:
    cited = 0
    for name, preset in builtin_presets().items():
        if preset.header_priority is None:
            continue
        cited += 1
        assert preset.source is not None, name
        parts = urlsplit(preset.source)
        assert parts.scheme == "https", name
        assert parts.hostname in {
            "postfix.org",
            "www.postfix.org",
            "exim.org",
            "www.exim.org",
        }, name
    assert cited >= 2


def test_apply_sets_header_priority() -> None:
    assert _applied("mta-postfix").aliases.header_priority == POSTFIX
    assert _applied("mta-exim").aliases.header_priority == EXIM


def test_a_preset_never_sets_own_mta() -> None:
    for name in ("mta-postfix", "mta-exim"):
        assert _applied(name).aliases.own_mta is None


@pytest.mark.parametrize("name", ["mta-postfix", "mta-exim"])
def test_explicit_header_priority_beats_the_preset(name: str) -> None:
    result = _applied(name, '[accounts.a.aliases]\nheader_priority = ["Cc"]')
    assert result.aliases.header_priority == ["Cc"]


def test_user_preset_named_like_a_builtin_is_rejected() -> None:
    with pytest.raises(ConfigError, match="mta-postfix"):
        parse('[presets.mta-postfix]\nhost = "imap.example.org"\n')
    user = {"mta-exim": Preset.model_validate({"host": "imap.example.org"})}
    with pytest.raises(ProviderError, match="shadows"):
        resolve_presets(user)


def test_existing_presets_keep_the_default_priority() -> None:
    default = ["Delivered-To", "X-Original-To", "To", "Cc"]
    assert _applied("generic").aliases.header_priority == default
    hetzner = apply_preset(_account('preset = "hetzner"'), resolve_presets())
    assert hetzner.aliases.header_priority == default


POSTFIX_FIELDS: Fields = [
    ("Delivered-To", "final@example.com"),
    ("X-Original-To", "shop@example.com"),
    ("Received", TOP),
    ("To", "someone@example.com"),
]
EXIM_FIELDS: Fields = [
    ("Envelope-to", "shop@example.com"),
    ("Received", TOP.replace("(Postfix)", "(Exim 4)")),
    ("To", "someone@example.com"),
]


def test_postfix_prefers_the_as_given_address_and_stays_claimed_without_own_mta() -> None:
    assert _resolve(_applied("mta-postfix"), POSTFIX_FIELDS) == ("shop@example.com", "claimed")
    default = _resolve(_applied("generic"), POSTFIX_FIELDS)
    assert default == ("final@example.com", "claimed")


def test_exim_envelope_to_in_any_case_is_read_and_claimed() -> None:
    assert _resolve(_applied("mta-exim"), EXIM_FIELDS) == ("shop@example.com", "claimed")


def test_exim_without_envelope_to_falls_back_to_to_claimed() -> None:
    fields: Fields = [("Received", TOP), ("To", "shop@example.com")]
    assert _resolve(_applied("mta-exim"), fields) == ("shop@example.com", "claimed")


def test_with_own_mta_the_postfix_header_above_the_boundary_is_trusted() -> None:
    account = _applied("mta-postfix", f'[accounts.a.aliases]\nown_mta = "{OWN}"')
    assert account.aliases.header_priority == POSTFIX
    assert _resolve(account, POSTFIX_FIELDS) == ("shop@example.com", "trusted")


def test_with_own_mta_exim_envelope_to_is_trusted() -> None:
    account = _applied("mta-exim", f'[accounts.a.aliases]\nown_mta = "{OWN}"')
    assert account.aliases.header_priority == EXIM
    assert _resolve(account, EXIM_FIELDS) == ("shop@example.com", "trusted")


def test_a_forged_header_below_the_boundary_stays_claimed() -> None:
    account = _applied("mta-postfix", f'[accounts.a.aliases]\nown_mta = "{OWN}"')
    fields: Fields = [
        ("Received", TOP),
        ("X-Original-To", "forged@example.com"),
        ("Delivered-To", "forged@example.com"),
    ]
    assert _resolve(account, fields) == ("forged@example.com", "claimed")


def test_a_forged_header_below_a_foreign_received_stays_claimed() -> None:
    account = _applied("mta-postfix", f'[accounts.a.aliases]\nown_mta = "{OWN}"')
    fields: Fields = [("Received", FORGED), ("X-Original-To", "forged@example.com")]
    assert _resolve(account, fields) == ("forged@example.com", "claimed")


DISPLACED: Fields = [
    ("Delivered-To", "shop@example.com"),
    ("Received", TOP),
    ("X-Original-To", "forged@example.com"),
]


def test_a_forged_header_below_the_boundary_displaces_the_genuine_one_but_stays_claimed() -> None:
    own = f'[accounts.a.aliases]\nown_mta = "{OWN}"'
    postfix = _resolve(_applied("mta-postfix", own), DISPLACED)
    generic = _resolve(_applied("generic", own), DISPLACED)
    assert postfix == ("forged@example.com", "claimed")
    assert generic == ("shop@example.com", "trusted")


def test_the_displacement_adds_no_conflict_note_without_own_mta() -> None:
    account = _applied("mta-postfix")
    rules = AliasRules.create(["example.com"], None, account.aliases.header_priority, None)
    result = resolve_alias(DISPLACED, rules, Limits())
    assert result.alias is not None
    assert (result.alias.address, result.alias.trust) == ("forged@example.com", "claimed")
    assert not result.conflict
