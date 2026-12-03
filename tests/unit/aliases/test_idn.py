from __future__ import annotations

import unicodedata

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mailferret.aliases import (
    Alias,
    AliasRules,
    compile_pattern,
    matches,
    prefilter_fragment,
)
from mailferret.aliases import resolve_alias as _resolve
from mailferret.aliases.idn import to_ascii, to_unicode

FUZZ = settings(max_examples=300, deadline=None)
U = "bücher.example"
A = "xn--bcher-kva.example"
ZWSP = chr(0x200B)
IDEOGRAPHIC_STOP = chr(0x3002)


def resolve(address: str, domains: list[str]) -> Alias | None:
    return _resolve({"To": [address]}, AliasRules.create(domains)).alias


def test_conversion_pair() -> None:
    assert to_ascii(U) == A
    assert to_unicode(A) == U


@pytest.mark.parametrize(
    ("config", "header"),
    [
        (U, f"x@{A}"),
        (A, f"x@{U}"),
        (U, f"x@{U}"),
        (A, f"x@{A}"),
        (U.upper(), f"X@{A.upper()}"),
        (f"{A}.", f"x@{U}"),
        (f"{U}.", f"x@{A}"),
        ("shop.bücher.example", "x@shop.xn--bcher-kva.example"),
        ("shop.xn--bcher-kva.example", "x@shop.bücher.example"),
    ],
)
def test_resolve_matches_both_spellings(config: str, header: str) -> None:
    alias = resolve(header, [config])
    assert alias is not None
    assert alias.address == header.lower()


@pytest.mark.parametrize(
    ("config", "header"),
    [
        (U, "x@xn--bcher-kvb.example"),
        (U, "x@büchen.example"),
        ("straße.example", "x@strasse.example"),
        ("strasse.example", "x@straße.example"),
        ("ﬁle.example", "x@file.example"),
        ("file.example", "x@ﬁle.example"),
        (unicodedata.normalize("NFD", U), f"x@{A}"),
        (U, f"x@{unicodedata.normalize('NFD', U)}"),
        (f"bücher{IDEOGRAPHIC_STOP}example", "x@bücher.example"),
        ("bücher.example", f"x@bücher{IDEOGRAPHIC_STOP}example"),
    ],
)
def test_resolve_does_not_widen(config: str, header: str) -> None:
    rules = AliasRules.create([config])
    assert _resolve({"To": [header]}, rules).alias is None


def test_invisible_config_domain_is_refused() -> None:
    with pytest.raises(ValueError, match="plain domain"):
        AliasRules.create([f"b{ZWSP}ücher.example"])


def test_rules_precompute_canonical_domains() -> None:
    rules = AliasRules.create([U, "example.com"])
    assert rules.canonical_domains == frozenset({A, "example.com"})
    assert rules.domains == frozenset({U, "example.com"})


@pytest.mark.parametrize(
    "label",
    [
        "xn--",
        "xn--a-",
        "xn--" + "a" * 64,
        "xn--bcher-kv",
        "xn--ab-ab",
        "xn---tda",
        "xn---pfwb4b",
    ],
)
def test_invalid_or_non_round_trip_a_label_stays(label: str) -> None:
    domain = f"{label}.example"
    assert to_unicode(domain) == domain
    assert to_ascii(domain) == domain
    assert matches(compile_pattern(f"x@{domain}"), f"x@{domain}")
    assert not matches(compile_pattern(f"x@{domain}"), f"x@{A}")
    assert resolve(f"x@{domain}", [domain]) is not None
    assert resolve(f"x@{A}", [domain]) is None


@pytest.mark.parametrize(
    ("canonical", "non_canonical", "decoded"),
    [("xn--tda", "xn---tda", "ü"), ("xn--pfwb4b", "xn---pfwb4b", None)],
)
def test_non_canonical_a_label_does_not_alias_the_canonical_one(
    canonical: str, non_canonical: str, decoded: str | None
) -> None:
    u_label = to_unicode(f"{canonical}.example")
    assert u_label != f"{canonical}.example"
    assert decoded is None or u_label == f"{decoded}.example"
    assert to_unicode(f"{non_canonical}.example") == f"{non_canonical}.example"
    assert not matches(compile_pattern(f"*@{u_label}"), f"x@{non_canonical}.example")
    assert matches(compile_pattern(f"*@{u_label}"), f"x@{canonical}.example")


def test_upper_case_payload_reaches_the_round_trip_check() -> None:
    assert to_unicode("xn--bcher-KVA.example") == "xn--bcher-KVA.example"


def test_overlong_label_stays() -> None:
    label = "ü" * 64
    assert to_ascii(label) == label
    assert to_ascii("ü" * 62) == "ü" * 62


@pytest.mark.parametrize("filler", [58, 59, 60, 61, 62])
def test_a_label_over_the_dns_limit_stays(filler: int) -> None:
    u_label = "a" * filler + "ü"
    a_label = "xn--" + u_label.encode("punycode").decode("ascii")
    assert a_label.isascii() and len(a_label) == filler + 8
    if len(a_label) <= 63:
        assert to_ascii(u_label) == a_label
        assert to_unicode(a_label) == u_label
        return
    assert to_ascii(u_label) == u_label
    assert to_unicode(a_label) == a_label
    assert not matches(compile_pattern(f"*@{u_label}.example"), f"x@{a_label}.example")
    assert not matches(compile_pattern(f"*@{a_label}.example"), f"x@{u_label}.example")


@pytest.mark.parametrize(
    "label",
    [
        "ß" + ZWSP + "ü",
        "bü" + chr(0x00A0),
        "bü cher",
        "bü" + chr(0x2028),
        "Bücher",
        "bü" + chr(0xFF0E) + "cher",
        "bü" + chr(0xFF61) + "cher",
        "bü" + IDEOGRAPHIC_STOP + "cher",
        unicodedata.normalize("NFD", "bücher"),
    ],
)
def test_unsafe_label_never_converted(label: str) -> None:
    domain = f"{label}.example"
    assert to_ascii(domain) == domain


def test_different_idn_domains_do_not_match() -> None:
    other = to_ascii("bücker.example")
    assert other != A and other.startswith("xn--")
    assert resolve(f"x@{other}", [U]) is None
    assert not matches(compile_pattern("x@bücher.example"), f"x@{other}")
    assert not matches(compile_pattern(f"x@{A}"), "x@bücker.example")


@pytest.mark.parametrize(
    ("pattern", "address", "expected"),
    [
        (f"x@{U}", f"x@{A}", True),
        (f"x@{A}", f"x@{U}", True),
        (f"X@{U}", f"x@{A}", True),
        (f"x@{U}", f"y@{A}", False),
        (f"*@{U}", f"x@{A}", True),
        (f"*@{A}", f"x@{U}", True),
        (f"shop-*@{U}", f"shop-1@{A}", True),
        (f"shop-?@{A}", f"shop-1@{U}", True),
        (f"x@*.{A}", f"x@a.{U}", True),
        (f"x@*.{U}", f"x@a.{A}", True),
        ("x@*", f"x@{A}", True),
        ("x@b*.example", f"x@{A}", True),
        ("x@bü*.example", f"x@{A}", True),
        ("x@bc*.example", f"x@{A}", False),
        ("*@b?cher.example", f"x@{A}", True),
        ("*@bu?cher.example", f"x@{A}", False),
        ("*@straße.example", "x@strasse.example", False),
        ("*@xn--*.example", f"x@{U}", True),
        ("*@xn--*.example", "x@plain.example", False),
    ],
)
def test_matches_idn(pattern: str, address: str, expected: bool) -> None:
    assert matches(compile_pattern(pattern), address) is expected


@pytest.mark.parametrize(
    ("pattern", "fragment"),
    [
        (f"x@{U}", "x@"),
        (f"shop@{A}", "shop@"),
        (f"shop-*@{U}", "shop-"),
        (f"*@{A}", None),
        ("shop@example.com", "shop@example.com"),
        ("shop-*@example.com", "@example.com"),
        ("shop-*@ex*.com", "shop-"),
        ("*abc*", None),
        ("abc*", "abc"),
        ("ab?c*", None),
        ("bü@example.com", "bü@"),
        ("*bücher*", None),
        ("*xn--bcher*", None),
    ],
)
def test_prefilter_restricted_for_idn(pattern: str, fragment: str | None) -> None:
    assert prefilter_fragment(compile_pattern(pattern)) == fragment


_LABEL = st.text(alphabet=list("abcxyz019-ßüéøñ中ﬁ"), min_size=1, max_size=20)
_CLEAN = _LABEL.filter(lambda s: not s.isascii() and s.lower() == s and not s.startswith("-"))
_DOMAIN = st.lists(_LABEL, min_size=1, max_size=4).map(".".join)


@FUZZ
@given(st.text(max_size=80))
def test_never_raise(text: str) -> None:
    for candidate in (text, f"xn--{text}", f"{text}.xn--{text}"):
        to_ascii(candidate)
        to_unicode(candidate)


@FUZZ
@given(_DOMAIN)
def test_to_ascii_is_ascii_when_every_label_is_clean(domain: str) -> None:
    clean = all(
        label.isascii() or (unicodedata.is_normalized("NFC", label) and len(label) <= 40)
        for label in domain.split(".")
    )
    if clean:
        assert to_ascii(domain).isascii()


@FUZZ
@given(_CLEAN)
def test_clean_label_round_trips(label: str) -> None:
    converted = to_ascii(label)
    if not unicodedata.is_normalized("NFC", label):
        assert converted == label
        return
    assert converted.isascii() and converted.startswith("xn--") and len(converted) <= 63
    assert to_unicode(converted) == label


@FUZZ
@given(_DOMAIN)
def test_idempotent(domain: str) -> None:
    assert to_ascii(to_ascii(domain)) == to_ascii(domain)
    assert to_unicode(to_unicode(domain)) == to_unicode(domain)
    assert to_ascii(to_unicode(to_ascii(domain))) == to_ascii(domain)


def _spellings(local: str, domain: str) -> set[str]:
    return {f"{local}@{form}" for form in (domain, to_ascii(domain), to_unicode(domain))}


@FUZZ
@given(_DOMAIN, st.sampled_from(["a", "shop-", "x"]), st.integers(0, 6), st.integers(0, 6))
def test_match_implies_fragment_in_every_spelling(
    domain: str, local: str, start: int, stop: int
) -> None:
    spellings = _spellings(local, domain)
    for text in spellings:
        candidates = (text, f"*{text[start:]}", f"{text[: len(text) - stop]}*", f"{text}?")
        for raw in candidates:
            try:
                pattern = compile_pattern(raw)
            except ValueError:
                continue
            if any(matches(pattern, target) for target in spellings):
                fragment = prefilter_fragment(pattern)
                assert fragment is None or all(fragment in target for target in spellings)


def test_fragment_property_covers_converting_domains() -> None:
    spellings = _spellings("shop", U)
    assert len(spellings) == 2
    pattern = compile_pattern(f"shop@{U}")
    assert all(matches(pattern, target) for target in spellings)
    fragment = prefilter_fragment(pattern)
    assert fragment is not None and all(fragment in target for target in spellings)


@pytest.mark.parametrize(
    ("pattern", "address"),
    [
        ("*mple.example", "user@xn--example-m2a.example"),
        ("*kva.example", f"x@{U}"),
    ],
)
def test_wildcard_without_at_prefilter_covers_both_spellings(pattern: str, address: str) -> None:
    compiled = compile_pattern(pattern)
    other = {to_ascii, to_unicode}
    local, _, domain = address.rpartition("@")
    spellings = {f"{local}@{f(domain)}" for f in other}
    assert any(matches(compiled, s) for s in spellings)
    fragment = prefilter_fragment(compiled)
    assert fragment is None or fragment in address


@pytest.mark.parametrize("codepoint", [0xD800, 0xDFFF, 0xE000, 0xF8FF, 0xFDD0, 0x10FFFF])
def test_surrogate_private_use_and_unassigned_codepoints_stay_unconverted(codepoint: int) -> None:
    domain = f"b{chr(codepoint)}cher.example"
    assert unicodedata.category(chr(codepoint)) in {"Cs", "Co", "Cn"}
    assert to_ascii(domain) == domain


@pytest.mark.parametrize("codepoint", [0xD800, 0xE000, 0xFDD0])
def test_pattern_and_domain_refuse_surrogate_private_use_and_unassigned(codepoint: int) -> None:
    text = f"b{chr(codepoint)}x@example.com"
    with pytest.raises(ValueError) as pattern_error:
        compile_pattern(text)
    with pytest.raises(ValueError) as domain_error:
        AliasRules.create([f"b{chr(codepoint)}x.example"])
    for error in (pattern_error, domain_error):
        assert chr(codepoint) not in str(error.value)


def test_an_ace_label_decoding_to_private_use_is_left_as_written() -> None:
    label = "xn--" + (chr(0xE000)).encode("punycode").decode("ascii")
    assert to_unicode(f"{label}.example") == f"{label}.example"
