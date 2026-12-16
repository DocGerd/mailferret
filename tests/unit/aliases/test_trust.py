"""Alias trust by header position, ``Received`` fallback and local-part folding (T-22 to T-24)."""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mailferret.aliases import (
    AliasRules,
    Resolution,
    aggregate_aliases,
    compile_pattern,
    resolve_alias,
)
from mailferret.aliases.idn import lower_adds_ascii
from mailferret.aliases.received import received_by, received_for
from mailferret.aliases.rules import validate_own_mta
from mailferret.limits import MAX_RECEIVED, Limits
from tests.unit.content.timing import assert_scales_linearly

FULLWIDTH_S = chr(0xFF53)
FI_LIGATURE = chr(0xFB01)
SHARP_S = chr(0x00DF)
E_ACUTE = chr(0x00E9)
KELVIN = chr(0x212A)
DOTTED_I = chr(0x0130)
CYRILLIC_A = chr(0x0430)
ZWSP = chr(0x200B)
U_UML = chr(0x00FC)
ACUTE = chr(0x0301)
OWN = "mx.example.com"
RULES = AliasRules.create(["example.com"], "+", own_mta=OWN)
NO_OWN = AliasRules.create(["example.com"], "+")
TOP = f"from relay.example.net (relay.example.net [192.0.2.1]) by {OWN} with ESMTP id 1; Mon"
FOREIGN = "from a.example.net by other.example.net with SMTP; Mon"
Fields = list[tuple[str, str]]


def resolve(fields: Fields, rules: AliasRules = RULES, limits: Limits | None = None) -> Resolution:
    return resolve_alias(fields, rules, limits or Limits())


def trust_of(fields: Fields, rules: AliasRules = RULES, limits: Limits | None = None) -> str | None:
    alias = resolve(fields, rules, limits).alias
    return None if alias is None else alias.trust


def test_delivered_to_above_the_own_received_is_trusted() -> None:
    assert trust_of([("Delivered-To", "shop@example.com"), ("Received", TOP)]) == "trusted"


@pytest.mark.parametrize("name", ["Delivered-To", "X-Original-To", "Envelope-To"])
def test_the_three_delivery_headers_can_be_trusted(name: str) -> None:
    rules = AliasRules.create(["example.com"], None, [name], OWN)
    assert trust_of([(name, "shop@example.com"), ("Received", TOP)], rules) == "trusted"


def test_without_own_mta_everything_is_claimed() -> None:
    fields = [("Delivered-To", "shop@example.com"), ("Received", TOP)]
    assert trust_of(fields, NO_OWN) == "claimed"


def test_a_mapping_has_no_cross_field_order_so_it_is_claimed() -> None:
    headers = {"Delivered-To": ["shop@example.com"], "Received": [TOP]}
    alias = resolve_alias(headers, RULES, Limits()).alias
    assert alias is not None and alias.trust == "claimed"


def test_forged_top_delivered_to_without_an_own_received_is_claimed() -> None:
    fields = [("Delivered-To", "shop@example.com"), ("Received", FOREIGN), ("Received", TOP)]
    assert trust_of(fields) == "claimed"


def test_a_forged_own_received_below_a_foreign_one_stays_claimed() -> None:
    forged = f"from x by {OWN}; Mon"
    fields = [
        ("Received", FOREIGN),
        ("Delivered-To", "shop@example.com"),
        ("Received", forged),
    ]
    assert trust_of(fields) == "claimed"


def test_no_received_at_all_is_claimed() -> None:
    assert trust_of([("Delivered-To", "shop@example.com")]) == "claimed"


def test_fields_below_the_boundary_are_claimed() -> None:
    fields = [("Received", TOP), ("Delivered-To", "shop@example.com")]
    assert trust_of(fields) == "claimed"


@pytest.mark.parametrize("name", ["To", "Cc", "X-Forwarded-To"])
def test_other_headers_above_the_boundary_are_claimed(name: str) -> None:
    rules = AliasRules.create(["example.com"], None, [name], OWN)
    assert trust_of([(name, "shop@example.com"), ("Received", TOP)], rules) == "claimed"


@pytest.mark.parametrize(
    "top",
    [
        f"from {OWN} by other.example.net; Mon",
        f"from by (x) by other.example.net by {OWN}; Mon",
        f"from x ( by {OWN} ) by other.example.net; Mon",
        f'from x " by {OWN} " by other.example.net; Mon',
        f'from x by "{OWN}"; Mon',
        'from h" (rdns [192.0.2.1]) by relay.example.net (Postfix) with ESMTP id X '
        f'for <"a by {OWN} b"@example.com>; Mon',
        "from h( (rdns [192.0.2.1]) by relay.example.net (Postfix) with ESMTP id X "
        f'for <") by {OWN} ("@example.com>; Mon',
        "from x()by()mx.example.com( (rdns [192.0.2.1]) by other.example.net with ESMTP; Mon",
        f'from x by {OWN} "unterminated by other.example.net',
        f"from x by {OWN} (unterminated by other.example.net",
        f"from x by {OWN} for <a@example.com; by other.example.net",
        # comment depth changed by HELO and a quoted RCPT local part (review threads)
        "from h( (rdns [192.0.2.1]) by relay.example.net (Postfix) with ESMTP id X "
        f'for <") by {OWN};"@example.com>; Mon',
        "from ( (rdns [192.0.2.1]) by relay.example.net (Postfix) with ESMTP id X "
        f'for <") by {OWN};"@example.com>; Mon',
        "from h ([192.0.2.1] helo=x)by()mx.example.com(() by other.example.net "
        'with esmtp id X for ");"@example.com; Mon',
        "from h( (rdns [192.0.2.1]) by relay.example.net (Postfix) with ESMTP id X "
        f'for <") by {OWN} <\\""@example.com>; Mon',
        "from h( (rdns [192.0.2.1]) by relay.example.net with ESMTP id X "
        f'for <") by {OWN} <x\\" y\\""@example.com>; Mon',
        f"from x(y) by {OWN} with ESMTP; Mon",
        f"from x (y)z by {OWN} with ESMTP; Mon",
        "from x by with ESMTP; Mon",
        f"from x; by {OWN}",
        "from x by",
        f"from x by {OWN}.evil.example",
    ],
)
def test_the_by_clause_must_be_one_top_level_clause_naming_own_mta(top: str) -> None:
    assert trust_of([("Delivered-To", "shop@example.com"), ("Received", top)]) == "claimed"


def test_by_compares_case_insensitively_and_in_a_label_form() -> None:
    rules = AliasRules.create(["example.com"], None, own_mta=f"MX.B{U_UML}cher.Example.")
    top = "from x by mx.xn--bcher-kva.example with ESMTP; Mon"
    assert trust_of([("Delivered-To", "shop@example.com"), ("Received", top)], rules) == "trusted"


BENIGN = [
    "from mail.example.net (mail.example.net [192.0.2.10]) by {by} (Postfix) with ESMTPS id 4F1 "
    "for <user@example.com>; Mon, 1 Jan 2024 10:00:00 +0000 (UTC)",
    "from relay.example.net (relay.example.net [192.0.2.10]) (using TLSv1.3 with cipher "
    "TLS_AES_256_GCM_SHA384 (256/256 bits) key-exchange X25519) (No client certificate "
    "requested) by {by} (Postfix) with ESMTPS id 4F1 for <user@example.com>; Mon",
    "from [192.0.2.10] (helo=client) by {by} with esmtps (TLS1.3) tls TLS_AES_256_GCM_SHA384 "
    "(Exim 4.96) (envelope-from <b@example.net>) id 1abc-000 for user@example.com; Mon",
    'from x (x [192.0.2.1]) by {by} (Postfix) with ESMTP id 1 for <"u v"@example.com>; Mon',
    "by {by} with SMTP id a1csp1; Mon, 1 Jan 2024 02:00:00 -0800 (PST)",
]


@pytest.mark.parametrize("template", BENIGN)
def test_ordinary_postfix_and_exim_received_lines_still_read(template: str) -> None:
    line = template.format(by=OWN)
    assert received_by(line) == OWN
    assert trust_of([("Delivered-To", "shop@example.com"), ("Received", line)]) == "trusted"


@pytest.mark.parametrize(
    "text", ["from a by b for <a;b@example.com>; x", "from a by b for <a;b@example.com>"]
)
def test_a_semicolon_inside_the_angle_path_is_unreadable(text: str) -> None:
    assert received_for(text) is None
    assert received_by(text) is None


SHAPES = [
    "from {helo} (rdns [192.0.2.1]) by relay.example.net (Postfix) with ESMTP id X "
    "for <{rcpt}>; Mon",
    "from {helo} ([192.0.2.1] helo={helo}) by relay.example.net with esmtp (Exim 4.96) "
    "(envelope-from <{mail}>) id X for {rcpt}; Mon",
]
SENDER_TEXT = st.lists(
    st.one_of(
        st.sampled_from(
            [*'()"\\;< >@.abmx', "by mx.example.com", " by mx.example.com ", ") by", "( by"]
        ),
    ),
    max_size=14,
).map("".join)


@settings(max_examples=3000, deadline=None, derandomize=True)
@given(st.sampled_from(SHAPES), SENDER_TEXT, SENDER_TEXT, SENDER_TEXT)
def test_sender_text_never_makes_a_foreign_received_read_as_own(
    shape: str, helo: str, mail: str, rcpt: str
) -> None:
    line = shape.format(helo=helo, mail=mail, rcpt=rcpt)
    by = received_by(line)
    assert by is None or by.lower() != OWN
    fields = [("Delivered-To", "shop@example.com"), ("Received", line)]
    assert trust_of(fields) == "claimed"


def test_a_well_formed_comment_between_clauses_is_skipped() -> None:
    top = f"from x (relay note) by (own) {OWN} (Postfix) with ESMTP; Mon"
    assert trust_of([("Delivered-To", "shop@example.com"), ("Received", top)]) == "trusted"


def test_a_topmost_received_cut_by_l04_is_claimed() -> None:
    top = f"from x by {OWN}.backup.example.net with ESMTP; Mon"
    cut = len(f"from x by {OWN}")
    fields = [("Delivered-To", "shop@example.com"), ("Received", top)]
    assert trust_of(fields) == "claimed"
    uncut = [("Delivered-To", "shop@example.com"), ("Received", f"from x by {OWN} with ESMTP; Mon")]
    assert trust_of(uncut) == "trusted"
    assert trust_of(uncut, limits=Limits(max_header_value_chars=cut)) == "claimed"
    short = Limits(max_header_value_chars=cut)
    assert trust_of(fields, limits=short) == "claimed"


def test_a_by_host_that_lowers_to_ascii_is_never_own() -> None:
    rules = AliasRules.create(["example.com"], None, own_mta="kmail.example.com")
    top = f"from x by {KELVIN}mail.example.com with ESMTP; Mon"
    assert trust_of([("Delivered-To", "shop@example.com"), ("Received", top)], rules) == "claimed"
    plain = "from x by kmail.example.com with ESMTP; Mon"
    assert trust_of([("Delivered-To", "shop@example.com"), ("Received", plain)], rules) == "trusted"


def test_postfix_style_forged_delivered_to_for_another_address_passes_as_claimed() -> None:
    """local(8) bounces a forged copy equal to the recipient; one for another address passes."""
    rules = AliasRules.create(["example.com"], "+", ["Delivered-To"], OWN)
    delivered = [
        ("Delivered-To", "shop@example.com"),
        ("Received", TOP),
        ("Delivered-To", "forged+x@example.com"),
        ("Received", FOREIGN),
    ]
    resolution = resolve(delivered, rules)
    assert resolution.alias is not None
    assert (resolution.alias.address, resolution.alias.trust) == ("shop@example.com", "trusted")
    no_own_copy = [("Received", FOREIGN), ("Delivered-To", "forged+x@example.com")]
    assert trust_of(no_own_copy, rules) == "claimed"
    below = [("Received", TOP), ("Delivered-To", "forged+x@example.com")]
    forged = resolve(below, rules).alias
    assert forged is not None and (forged.address, forged.trust) == (
        "forged+x@example.com",
        "claimed",
    )


def test_a_claimed_value_differing_from_a_trusted_one_is_a_conflict() -> None:
    fields = [("Delivered-To", "shop@example.com"), ("Received", TOP), ("To", "other@example.com")]
    resolution = resolve(fields)
    assert resolution.alias is not None
    assert (resolution.alias.address, resolution.alias.trust) == ("shop@example.com", "trusted")
    assert resolution.conflict and not resolution.truncated


def test_agreeing_values_are_no_conflict() -> None:
    fields = [("Delivered-To", "shop@example.com"), ("Received", TOP), ("To", "shop@example.com")]
    assert not resolve(fields).conflict


def test_no_trusted_value_means_no_conflict() -> None:
    fields = [("Received", FOREIGN), ("Delivered-To", "a@example.com"), ("To", "b@example.com")]
    assert not resolve(fields).conflict


def test_the_conflict_scan_does_not_change_truncated() -> None:
    many = ", ".join(f"u{i}@example.com" for i in range(Limits().max_header_addresses + 5))
    fields = [("Delivered-To", "shop@example.com"), ("Received", TOP), ("To", many)]
    resolution = resolve(fields)
    assert resolution.conflict
    assert not resolution.truncated


def test_list_aliases_trust_is_the_weakest_seen() -> None:
    trusted: Fields = [("Delivered-To", "shop@example.com"), ("Received", TOP)]
    claimed: Fields = [("Received", FOREIGN), ("Delivered-To", "shop@example.com")]
    for order in ([trusted, trusted], [trusted, claimed], [claimed, trusted]):
        got = aggregate_aliases(order, RULES).aliases
        assert [(a.address, a.count) for a in got] == [("shop@example.com", 2)]
    assert aggregate_aliases([trusted, trusted], RULES).aliases[0].trust == "trusted"
    assert aggregate_aliases([trusted, claimed], RULES).aliases[0].trust == "claimed"
    assert aggregate_aliases([claimed, trusted], RULES).aliases[0].trust == "claimed"


def test_received_for_is_the_last_fallback_and_claimed() -> None:
    top = f"from x by {OWN} with ESMTP id 1 for <shop+a@example.com>; Mon"
    alias = resolve([("Received", top), ("To", "nobody@elsewhere.test")]).alias
    assert alias is not None
    assert (alias.address, alias.header, alias.trust) == (
        "shop+a@example.com",
        "Received",
        "claimed",
    )


def test_a_configured_header_wins_over_received_for() -> None:
    top = f"from x by {OWN} for <shop+a@example.com>; Mon"
    alias = resolve([("Received", top), ("To", "shop+b@example.com")]).alias
    assert alias is not None and alias.header == "To"


def test_received_for_needs_exactly_one_for_clause() -> None:
    two = "from x by y for <a+x@example.com> for <b+x@example.com>; Mon"
    commented = "from x (for <a+x@example.com>) by y; Mon"
    assert resolve([("Received", two)]).alias is None
    assert resolve([("Received", commented)]).alias is None


def test_received_for_skips_a_cut_value() -> None:
    top = f"from x by {OWN} for <shop+a@example.com>; Mon"
    assert resolve([("Received", top)]).alias is not None
    assert resolve([("Received", top)], limits=Limits(max_header_value_chars=50)).alias is None


def test_received_for_address_is_cleaned_like_any_other() -> None:
    top = f"from x by y for <shop+a{ZWSP}@example.com>; Mon"
    assert resolve([("Received", top)]).alias is None


def _hops(count: int) -> Fields:
    return [("Received", f"from h{i} by h{i + 1} with SMTP; Mon") for i in range(count)]


def test_received_beyond_l90_is_dropped_by_position_and_noted_only_when_it_matters() -> None:
    late = ("Received", "from x by y for <shop+late@example.com>; Mon")
    cut = resolve([*_hops(MAX_RECEIVED + 20), late])
    assert cut.alias is None and cut.received_cut and not cut.truncated
    assert not resolve(_hops(MAX_RECEIVED)).received_cut
    early = ("Received", "from x by y for <shop+early@example.com>; Mon")
    found = resolve([early, *_hops(MAX_RECEIVED + 20), late])
    assert found.alias is not None and found.alias.address == "shop+early@example.com"
    assert not found.received_cut


def test_ordinary_relayed_mail_is_not_truncated_by_the_l30_cap() -> None:
    assert Limits().max_header_values < 40
    resolution = resolve([("To", "shop+a@example.com"), *_hops(40)])
    assert resolution.alias is not None and not resolution.truncated
    nothing = resolve([("To", "nobody@elsewhere.test"), *_hops(40)])
    assert nothing.alias is None and not nothing.truncated and not nothing.received_cut


def test_the_topmost_received_decides_trust_whatever_the_count() -> None:
    fields = [("Delivered-To", "shop@example.com"), ("Received", TOP), *_hops(200)]
    assert trust_of(fields) == "trusted"


@pytest.mark.parametrize(
    ("text", "by", "forward"),
    [
        ("from a by b.example.com with ESMTP; x", "b.example.com", None),
        ("from a (by evil) by b.example.com; x", None, None),
        ("from a (note) by b.example.com; x", "b.example.com", None),
        ("from a by b by c; x", None, None),
        ("from a by with ESMTP; x", None, None),
        ("from a by <b>; x", None, None),
        ('from a by b for <"a>b"@example.com>; x', "b", '"a>b"@example.com'),
        ('from a by b for <"a;b"@example.com>; x', None, None),
        ('from a" by b; x', None, None),
        ("from a( by b; x", None, None),
        ("from a by (note) b; x", "b", None),
        ("from a ( by x ) by b; x", None, None),
        ("from a by b.example.com for <u@example.com>; x", "b.example.com", "u@example.com"),
        ("from a by b for u@example.com; x", "b", "u@example.com"),
        ('from a by b for <"u v"@example.com>; x', "b", '"u v"@example.com'),
        ("from a by b for <u@example.com; x", None, None),
        ("from a by b for x; x", "b", None),
        ("from a\\ by b; x", "b", None),
    ],
)
def test_the_received_clauses(text: str, by: str | None, forward: str | None) -> None:
    assert received_by(text) == by
    assert received_for(text) == forward


def test_the_received_reader_is_linear_on_nested_comments_and_quotes() -> None:
    def work(n: int) -> None:
        received_by("from a " + "(" * n + ")" * n + " by b")
        received_by("from a by b for <" + '"\\' * n + '"@x>')
        received_for("from a by b for <" + "<" * n + ">")

    assert_scales_linearly(work, 2_000, 16_000)


def test_fullwidth_and_ligature_look_alikes_do_not_match_ascii() -> None:
    for look_alike, ascii_form in ((f"{FULLWIDTH_S}hop", "shop"), (f"{FI_LIGATURE}le", "file")):
        alias = resolve([("To", f"{look_alike}@example.com")], NO_OWN).alias
        assert alias is not None
        assert alias.address == f"{look_alike}@example.com"
        assert alias.address != f"{ascii_form}@example.com"


def test_sharp_s_does_not_match_ss() -> None:
    alias = resolve([("To", f"stra{SHARP_S}e@example.com")], NO_OWN).alias
    assert alias is not None and alias.address == f"stra{SHARP_S}e@example.com"


def test_a_decomposed_local_part_is_skipped_not_repaired() -> None:
    assert resolve([("To", f"cafe{ACUTE}@example.com")], NO_OWN).alias is None
    assert resolve([("To", f"caf{E_ACUTE}@example.com")], NO_OWN).alias is not None


@pytest.mark.parametrize("char", [f"{KELVIN}", f"{DOTTED_I}"])
def test_a_local_part_whose_lower_adds_ascii_is_skipped(char: str) -> None:
    assert lower_adds_ascii(char)
    assert resolve([("To", f"{char}@example.com")], NO_OWN).alias is None
    assert resolve([("To", f"shop{char}@example.com")], NO_OWN).alias is None
    assert resolve([("To", "k@example.com")], NO_OWN).alias is not None


def test_a_domain_whose_lower_adds_ascii_is_skipped_too() -> None:
    rules = AliasRules.create(["kmail.example"], None)
    assert resolve([("To", f"a@{KELVIN}mail.example")], rules).alias is None
    assert resolve([("To", "a@kmail.example")], rules).alias is not None


def test_mixed_script_aliases_carry_a_note_flag_and_keep_their_text() -> None:
    mixed = resolve([("To", f"p{CYRILLIC_A}ypal@example.com")], NO_OWN).alias
    plain = resolve([("To", "paypal@example.com")], NO_OWN).alias
    assert mixed is not None and mixed.confusable
    assert plain is not None and not plain.confusable
    assert mixed.address == f"p{CYRILLIC_A}ypal@example.com"
    assert mixed.trust == plain.trust == "claimed"


def test_a_single_script_non_ascii_alias_is_not_flagged() -> None:
    alias = resolve([("To", f"caf{E_ACUTE}@example.com")], NO_OWN).alias
    assert alias is not None and not alias.confusable


def test_an_idn_domain_alias_is_read_in_its_u_label_form() -> None:
    rules = AliasRules.create(["xn--e1afmkfd.example"], None)
    alias = resolve([("To", "a@xn--e1afmkfd.example")], rules).alias
    assert alias is not None and alias.confusable


@pytest.mark.parametrize("char", [KELVIN, DOTTED_I])
def test_a_pattern_with_a_character_that_lowers_to_ascii_is_refused(char: str) -> None:
    with pytest.raises(ValueError, match="lower-cases to ASCII"):
        compile_pattern(f"{char}@example.com")


@pytest.mark.parametrize(
    "host", ["mx.example.com", "MX.Example.COM.", " mx.example.com ", "[192.0.2.1]"]
)
def test_own_mta_accepts_plain_host_names(host: str) -> None:
    assert validate_own_mta(host) == host.strip()


@pytest.mark.parametrize(
    "host",
    ["", "mx example.com", "a@example.com", "mx<x>", "mx(c)", '"mx"', f"{KELVIN}mail.example.com"],
)
def test_own_mta_rejects_anything_but_a_plain_host_name(host: str) -> None:
    with pytest.raises(ValueError, match="own_mta"):
        validate_own_mta(host)


@pytest.mark.parametrize("host", ["mx.by.example.com", "mx-by.example.com"])
def test_an_own_mta_with_a_by_word_is_always_claimed(host: str) -> None:
    rules = AliasRules.create(["example.com"], None, own_mta=host)
    top = f"from a.example.org (a.example.org [192.0.2.1]) by {host} with ESMTP id 1; Mon"
    fields = [("Delivered-To", "shop@example.com"), ("Received", top)]
    assert received_by(top) is None
    assert trust_of(fields, rules) == "claimed"
    plain = top.replace(host, OWN)
    assert trust_of([("Delivered-To", "shop@example.com"), ("Received", plain)]) == "trusted"
