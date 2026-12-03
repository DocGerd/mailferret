from __future__ import annotations

import ast
import codecs
import contextlib
import inspect
import zlib
from email import message_from_bytes

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from mailferret.content import charset
from mailferret.content.charset import decode_text, resolve_charset
from mailferret.limits import Limits
from tests.fixtures import corpus
from tests.strategies import (
    NON_TEXT_CODECS,
    NON_TEXT_LABELS,
    UNLISTED_TEXT_LABELS,
    accepted_codecs,
    arbitrary_bytes,
    charset_labels,
    hostile_labels,
    mime_bytes,
)

UMLAUTS = "Grüße aus München"
CJK = "日本語のテキスト"
FFFD = "�"
INTERNAL_ERROR_BYTES = b"\x1b.J\x1bN\x88"
CASES = {f.name: f for f in corpus.charset_cases()}

# Independent oracle for LABELS: the codecs a label may resolve to (IANA-registered charsets that
# mail really uses). The tests check LABELS' targets against it, never the reverse.
ALLOWED_CODECS = frozenset(
    {
        "utf-8",
        "utf-16",
        "utf-16-be",
        "utf-16-le",
        "utf-32",
        "utf-32-be",
        "utf-32-le",
        *(f"iso8859-{n}" for n in (*range(1, 12), *range(13, 17))),
        *(f"cp125{n}" for n in range(9)),
        "koi8-r",
        "koi8-u",
        "tis-620",
        "cp874",
        "mac-roman",
        "cp437",
        "cp775",
        "cp850",
        "cp852",
        "cp855",
        "cp857",
        "cp858",
        *(f"cp86{n}" for n in range(7)),
        "cp869",
        "gbk",
        "gb18030",
        "big5",
        "big5hkscs",
        "euc_jp",
        "cp932",
        "iso2022_jp",
        "iso2022_jp_2",
        "cp949",
        "iso2022_kr",
    }
)

EXPECTED = {
    "utf8_umlauts": UMLAUTS,
    "utf8_cjk": CJK,
    "latin1": UMLAUTS,
    "latin9": "Preis 5 €",
    "utf8_labelled_latin1": UMLAUTS,
    "latin9_labelled_latin1": "Preis 5 ¤",
    "cp1252_labelled_latin1": "“quoted” — dash",
    "shift_jis": CJK,
    "unknown_label": "plain ascii",
    "no_charset": UMLAUTS,
    "no_content_type": "bare body",
}


def _label_and_body(name: str) -> tuple[str | None, bytes]:
    raw = CASES[name].raw
    return message_from_bytes(raw).get_content_charset(), raw.split(b"\r\n\r\n", 1)[1]


@pytest.mark.parametrize("name", list(EXPECTED))
def test_corpus_decodes_to_the_intended_text(name: str) -> None:
    label, body = _label_and_body(name)
    result = decode_text(body, label)
    assert result.text == EXPECTED[name]
    assert FFFD not in result.text


def test_utf8_labelled_latin1_is_flagged_as_fallback() -> None:
    label, body = _label_and_body("utf8_labelled_latin1")
    result = decode_text(body, label)
    assert result.fallback
    assert result.charset == "utf-8"


def test_latin1_label_is_read_as_cp1252() -> None:
    label, body = _label_and_body("cp1252_labelled_latin1")
    assert decode_text(body, label).charset == "cp1252"


@pytest.mark.parametrize("name", ["utf8_umlauts", "latin1", "shift_jis"])
def test_correct_labels_are_not_fallbacks(name: str) -> None:
    label, body = _label_and_body(name)
    assert not decode_text(body, label).fallback


def test_latin1_text_labelled_utf8_falls_back_to_replace() -> None:
    label, body = _label_and_body("latin1_labelled_utf8")
    result = decode_text(body, label)
    assert result.fallback
    assert FFFD in result.text
    assert result.text.startswith("Gr")


@pytest.mark.parametrize("name", ["invalid_utf8", "overlong_utf8", "surrogate_utf8"])
def test_invalid_utf8_is_replaced_not_raised(name: str) -> None:
    label, body = _label_and_body(name)
    result = decode_text(body, label)
    assert FFFD in result.text
    assert result.fallback
    result.text.encode("utf-8")


def test_surrogate_and_overlong_never_decode_to_their_codepoints() -> None:
    result = decode_text(b"\xed\xa0\x80 \xc0\xaf", "utf-8")
    assert not any(0xD800 <= ord(c) <= 0xDFFF or c == "/" for c in result.text)


def test_truncated_tail_is_replaced_when_the_part_is_complete() -> None:
    label, body = _label_and_body("truncated_tail_utf8")
    assert decode_text(body, label).text.endswith(FFFD)


def test_truncated_tail_is_dropped_when_the_fetch_was_partial() -> None:
    label, body = _label_and_body("truncated_tail_utf8")
    result = decode_text(body, label, partial=True)
    assert result.text == CJK[:-1]
    assert not result.fallback


@pytest.mark.parametrize("charset", ["utf-8", "shift_jis", "utf-16-le", "euc-jp", "gb18030"])
def test_every_cut_of_a_partial_fetch_has_no_replacement_char(charset: str) -> None:
    text = CJK + "é😀"
    data = text.encode(charset, errors="ignore")
    for cut in range(len(data) + 1):
        decoded = decode_text(data[:cut], charset, partial=True).text
        assert FFFD not in decoded
        assert data.decode(charset).startswith(decoded)


@pytest.mark.parametrize(
    "label",
    [
        "zlib",
        "hex",
        "base64",
        "bz2",
        "rot13",
        "uu",
        "utf-7",
        "UTF7",
        "idna",
        "punycode",
        "undefined",
        "unicode_escape",
        "raw-unicode-escape",
        "mbcs",
        "",
        " ",
        '"utf-8',
        "utf-8\x00",
        "ü",
        "a" * 200,
        "x-no-such-charset",
    ],
)
def test_pseudo_codecs_and_garbage_labels_never_decode_anything_special(label: str) -> None:
    payload = zlib.compress(b"hidden") + b"+ADw-script+AD4- abc"
    result = decode_text(payload, label)
    assert result.charset in {"utf-8", "cp1252", "iso8859-1"}
    assert "hidden" not in result.text
    assert "<script>" not in result.text
    assert resolve_charset(label) in (None, "utf-8", "ascii", "iso8859-1", "cp1252")


def test_utf7_payload_stays_literal() -> None:
    assert decode_text(b"+ADw-script+AD4-", "utf-7").text == "+ADw-script+AD4-"


def test_decompression_bomb_label_cannot_inflate() -> None:
    bomb = zlib.compress(b"a" * (8 * 1024 * 1024))
    assert len(decode_text(bomb, "zlib").text) <= len(bomb)


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("UTF8", "utf-8"),
        ("latin1", "cp1252"),
        ("ISO_8859-15", "iso8859-15"),
        (b"Shift_JIS", "cp932"),
        ('"utf-8"', "utf-8"),
        (None, None),
    ],
)
def test_label_resolution(label: str | bytes | None, expected: str | None) -> None:
    assert resolve_charset(label) == expected


def test_input_over_l02_is_cut_and_reported() -> None:
    limits = Limits(max_part_bytes=16)
    data = "é".encode() * 20
    result = decode_text(data, "utf-8", limits=limits)
    assert result.truncated
    assert result.text == "é" * 8
    assert not decode_text(data[:16], "utf-8", limits=limits).truncated


def test_input_over_l02_cut_mid_sequence_drops_the_tail() -> None:
    limits = Limits(max_part_bytes=15)
    result = decode_text("é".encode() * 20, "utf-8", limits=limits)
    assert result.truncated
    assert result.text == "é" * 7


def test_default_limit_is_l02() -> None:
    size = Limits().max_part_bytes
    assert not decode_text(b"a" * size).truncated
    over = decode_text(b"a" * (size + 1))
    assert over.truncated
    assert len(over.text) == size


FUZZ = settings(max_examples=200, deadline=None)


@FUZZ
@given(st.one_of(arbitrary_bytes, mime_bytes), charset_labels, st.booleans())
def test_arbitrary_bytes_and_labels_give_valid_bounded_text(
    data: bytes, label: str, partial: bool
) -> None:
    limits = Limits(max_part_bytes=1024)
    result = decode_text(data, label, partial=partial, limits=limits)
    assert isinstance(result.text, str)
    result.text.encode("utf-8")
    assert len(result.text) <= limits.max_part_bytes
    assert result.truncated == (len(data) > limits.max_part_bytes)


ACCEPTED = accepted_codecs()
CODEC_SAMPLES = [
    b"",
    b"\x1b.J\x1bN\x88",
    b"\xff" * 7,
    b"\x1b$B0!\x1b(B",
    b"\x1b$)C\x0e!!",
    "日本語é😀".encode(),
    b"\x00\xd8\x00\xdc\x00\xd8",
    bytes(range(256)),
]


# The latin1 fallback codec is allowed although no label resolves to it.
FALLBACK_ONLY = {"iso8859-1"}


def test_sweep_reaches_exactly_the_codecs_the_label_table_targets() -> None:
    assert set(ACCEPTED) == set(charset.LABELS.values())
    assert set(ACCEPTED) | FALLBACK_ONLY == set(ALLOWED_CODECS)
    assert not set(ACCEPTED) & FALLBACK_ONLY
    assert "iso2022_jp_2" in ACCEPTED


@pytest.mark.parametrize("codec", ACCEPTED)
def test_every_accepted_codec_decodes_to_valid_bounded_text(codec: str) -> None:
    limits = Limits(max_part_bytes=256)
    for data in CODEC_SAMPLES:
        for partial in (False, True):
            result = decode_text(data, codec, partial=partial, limits=limits)
            result.text.encode("utf-8")
            assert len(result.text) <= limits.max_part_bytes


def test_codec_internal_error_falls_back_instead_of_raising() -> None:
    result = decode_text(INTERNAL_ERROR_BYTES, "iso-2022-jp-2")
    assert result.fallback
    result.text.encode("utf-8")


@FUZZ
@given(st.binary(max_size=64), st.sampled_from(ACCEPTED), st.booleans())
def test_arbitrary_bytes_with_every_accepted_codec(data: bytes, codec: str, partial: bool) -> None:
    result = decode_text(data, codec, partial=partial)
    result.text.encode("utf-8")
    assert len(result.text) <= len(data)


def test_a_label_past_its_cap_is_unusable(monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_charset("utf-8") == "utf-8"
    monkeypatch.setattr(charset, "CHARSET_LABEL_CHARS", 4)
    assert resolve_charset("utf-8") is None


FALLBACK_CODECS = {"utf-8", "cp1252", "iso8859-1"}
PAYLOAD = zlib.compress(b"hidden") + b"+ADw-script+AD4- abc \xe9"


def _canonical(label: str) -> str | None:
    try:
        return codecs.lookup(label).name
    except LookupError:
        return None


@pytest.mark.parametrize("label", NON_TEXT_LABELS)
def test_every_non_text_codec_and_alias_is_unusable(label: str) -> None:
    assert resolve_charset(label) is None
    assert resolve_charset(label.upper()) is None
    assert resolve_charset(f' "{label}" ') is None
    result = decode_text(PAYLOAD, label)
    assert result.charset in FALLBACK_CODECS
    assert "hidden" not in result.text
    assert "<script>" not in result.text


@pytest.mark.parametrize("label", UNLISTED_TEXT_LABELS)
def test_a_text_codec_off_the_allowlist_falls_back(label: str) -> None:
    assert resolve_charset(label) is None
    result = decode_text("Grüße".encode("latin-1"), label)
    assert result.charset in FALLBACK_CODECS
    assert result.text == "Grüße"
    assert result.fallback


def test_the_non_text_set_names_what_the_labels_resolve_to() -> None:
    resolved = {name for label in NON_TEXT_LABELS if (name := _canonical(label))}
    assert resolved <= NON_TEXT_CODECS
    assert not ALLOWED_CODECS & NON_TEXT_CODECS


@pytest.mark.parametrize("codec", sorted(ALLOWED_CODECS))
def test_an_allowed_entry_is_a_canonical_text_codec_that_round_trips(codec: str) -> None:
    info = codecs.lookup(codec)
    assert info.name == codec
    assert getattr(info, "_is_text_encoding", False)
    sample = "Mail, 123 <b>x</b> & more."
    assert sample.encode(codec).decode(codec) == sample
    with contextlib.suppress(UnicodeDecodeError):  # BOM-less UTF-16/32 refuse even with replace
        codecs.getincrementaldecoder(codec)("replace").decode(bytes(range(256)), final=True)


@pytest.mark.parametrize(
    ("label", "codec"),
    [
        ("US-ASCII", "cp1252"),
        ("ANSI_X3.4-1968", "cp1252"),
        ("ISO_8859-1:1987", "cp1252"),
        ("ISO-8859-9", "iso8859-9"),
        ("windows-1254", "cp1254"),
        ("ISO-8859-2", "iso8859-2"),
        ("windows-1251", "cp1251"),
        ("KOI8-R", "koi8-r"),
        ("GB2312", "gbk"),
        ("GBK", "gbk"),
        ("GB18030", "gb18030"),
        ("Big5", "big5"),
        ("Big5-HKSCS", "big5hkscs"),
        ("EUC-JP", "euc_jp"),
        ("Shift_JIS", "cp932"),
        ("Windows-31J", "cp932"),
        ("ISO-2022-JP", "iso2022_jp"),
        ("ISO-2022-JP-2", "iso2022_jp_2"),
        ("EUC-KR", "cp949"),
        ("ms949", "cp949"),
        ("TIS-620", "tis-620"),
        ("ISO-8859-11", "iso8859-11"),
        ("ISO-2022-KR", "iso2022_kr"),
        ("cp874", "cp874"),
        ("macintosh", "mac-roman"),
        ("IBM437", "cp437"),
        ("IBM850", "cp850"),
        ("IBM852", "cp852"),
        ("IBM866", "cp866"),
        ("UTF-16", "utf-16"),
        ("UTF-16LE", "utf-16-le"),
        ("UTF-32BE", "utf-32-be"),
    ],
)
def test_iana_names_resolve_to_their_allowed_codec(label: str, codec: str) -> None:
    assert resolve_charset(label) == codec


@FUZZ
@given(hostile_labels, st.binary(max_size=64) | st.just(PAYLOAD), st.booleans())
def test_no_hostile_label_picks_an_unlisted_codec_or_raises(
    label: str | bytes, data: bytes, partial: bool
) -> None:
    name = resolve_charset(label)
    assert name is None or name in ALLOWED_CODECS
    assert name not in NON_TEXT_CODECS
    result = decode_text(data, label, partial=partial)
    assert result.charset in ALLOWED_CODECS
    assert result.charset not in NON_TEXT_CODECS
    result.text.encode("utf-8")


@pytest.mark.parametrize("label", ["latin1", "iso-8859-1", "windows-1252", "us-ascii"])
def test_a_partial_single_byte_charset_keeps_its_last_byte(label: str) -> None:
    for tail in (b"\xe9", b"\xc3", b"\xf4"):
        result = decode_text(b"caf" + tail, label, partial=True)
        assert result.text == "caf" + tail.decode("cp1252")


def test_a_partial_latin1_label_still_drops_a_cut_utf8_tail_after_multibyte_text() -> None:
    result = decode_text("Grü".encode() + b"\xc3", "latin1", partial=True)
    assert result.text == "Grü"
    assert result.fallback


def test_an_unlabelled_partial_ascii_prefix_with_a_lone_lead_byte_is_flagged() -> None:
    cut = decode_text(b"abc\xe9", None, partial=True)
    assert cut.text == "abc"
    assert cut.fallback
    assert not decode_text(b"abc", None, partial=True).fallback
    assert not decode_text("Grü".encode() + b"\xc3", None, partial=True).fallback


@pytest.mark.parametrize(
    ("data", "text"), [(b"abc\xc3", "abc"), (b"\xc3", ""), (b"abc\xe3\x81", "abc")]
)
def test_a_utf8_label_vouches_for_a_cut_tail(data: bytes, text: str) -> None:
    result = decode_text(data, "utf-8", partial=True)
    assert result.text == text
    assert not result.fallback


@pytest.mark.parametrize(("label", "codec"), sorted(charset.LABELS.items()))
def test_every_table_target_is_allowed_and_canonical_on_this_python(label: str, codec: str) -> None:
    assert codec in ALLOWED_CODECS
    assert codecs.lookup(codec).name == codec
    assert charset.normalise_label(label) == label
    assert resolve_charset(label) == codec


def test_no_label_is_listed_twice() -> None:
    tree = ast.parse(inspect.getsource(charset))
    tables = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "LABELS"
        and isinstance(node.value, ast.Dict)
    ]
    assert len(tables) == 1
    keys = [k.value for k in tables[0].keys if isinstance(k, ast.Constant)]
    assert len(keys) == len(tables[0].keys) == len(charset.LABELS)


@pytest.mark.parametrize(
    ("raw", "normalised"),
    [
        ("UTF_8", "utf-8"),
        ("ISO__8859 - 1", "iso-8859-1"),
        ("Windows_1252", "windows-1252"),
        ("ks_c_5601-1987", "ks-c-5601-1987"),
        ("x-user  defined", "x-user-defined"),
        ("-", "-"),
        ("a.b", "a.b"),
    ],
)
def test_label_normalisation_is_lowercase_and_collapses_separator_runs(
    raw: str, normalised: str
) -> None:
    assert charset.normalise_label(raw) == normalised


# The labels whose codec Python's own alias tables answer differently by version.
DRIFTING = [
    ("windows-874", "cp874"),
    ("windows_874", "cp874"),
    ("ms874", "cp874"),
    ("cp874", "cp874"),
    ("tis-620", "tis-620"),
    ("iso-8859-11", "iso8859-11"),
    ("cseuckr", "cp949"),
    ("euc-kr", "cp949"),
    ("ks_c_5601", "cp949"),
    ("ks_c_5601-1987", "cp949"),
    ("ks_c_5601_1987", "cp949"),
    ("ksc5601", "cp949"),
    ("korean", "cp949"),
    ("iso_8859_8_e", "iso8859-8"),
    ("iso-8859-8-e", "iso8859-8"),
    ("iso_8859_8_i", "iso8859-8"),
    ("iso-8859-8-i", "iso8859-8"),
    ("iso-8859-8", "iso8859-8"),
]


@pytest.mark.parametrize(("label", "codec"), DRIFTING)
def test_drifting_labels_resolve_the_same_on_every_python(label: str, codec: str) -> None:
    assert resolve_charset(label) == codec
    assert resolve_charset(label.upper()) == codec


@pytest.mark.parametrize(
    ("label", "codec"),
    [
        ("utf-16", "utf-16"),
        ("utf-32", "utf-32"),
        ("utf-16le", "utf-16-le"),
        ("utf8", "utf-8"),
        ("utf_8", "utf-8"),
        ("iso88591", "cp1252"),
        ("windows1252", "cp1252"),
        ("latin-1", "cp1252"),
        ("ascii", "cp1252"),
        ("iso-2022-kr", "iso2022_kr"),
        ("iso_2022_jp_2", "iso2022_jp_2"),
        ("ibm850", "cp850"),
        ("437", "cp437"),
        ("x-sjis", "cp932"),
        ("big5", "big5"),
        ("big5-hkscs", "big5hkscs"),
        ("latin5", "iso8859-9"),
        ("gb2312", "gbk"),
        ("macintosh", "mac-roman"),
    ],
)
def test_spellings_real_mail_uses_resolve_to_their_reading(label: str, codec: str) -> None:
    assert resolve_charset(label) == codec


@pytest.mark.parametrize(
    "label",
    ["replacement", "hz-gb-2312", "iso-2022-cn", "x-user-defined", "x-mac-cyrillic", "utf-7"],
)
def test_whatwg_labels_without_an_allowed_codec_stay_unusable(label: str) -> None:
    assert resolve_charset(label) is None


def test_the_codec_registry_never_sees_the_untrusted_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []
    real = codecs.lookup

    def spy(name: str) -> codecs.CodecInfo:
        seen.append(name)
        return real(name)

    monkeypatch.setattr(charset.codecs, "lookup", spy)
    for label, codec in charset.LABELS.items():
        assert resolve_charset(label) == codec
    for label in [*NON_TEXT_LABELS, *UNLISTED_TEXT_LABELS, "zlib", " 'UTF_8' "]:
        resolve_charset(label)
    assert seen == []


@FUZZ
@given(hostile_labels)
def test_resolution_depends_on_the_table_alone(label: str | bytes) -> None:
    resolved = resolve_charset(label)
    if resolved is not None:
        assert resolved == charset.LABELS[charset.normalise_label(_text(label))]


def _text(label: str | bytes) -> str:
    text = label.decode("ascii") if isinstance(label, bytes) else label
    return text.strip().strip("\"'").strip()


UCS2_STYLE = [
    "ucs-2",
    "ucs_2",
    "unicode",
    "iso-10646-ucs-2",
    "csunicode",
    "unicodefeff",
    "unicodefffe",
    "iso10646ucs2",
]


@pytest.mark.parametrize("label", UCS2_STYLE)
def test_ucs2_style_labels_fail_closed_instead_of_guessing_a_byte_order(label: str) -> None:
    assert resolve_charset(label) is None
    for order in ("utf-16-be", "utf-16-le", "utf-16"):
        result = decode_text("Héllo wörld".encode(order), label)
        assert result.fallback
        result.text.encode("utf-8")


@pytest.mark.parametrize(("label", "codec"), [("iso-8859-9", "iso8859-9"), ("tis-620", "tis-620")])
def test_a_hole_byte_of_the_labelled_codec_still_decodes_strictly(label: str, codec: str) -> None:
    for byte in (b"\x81", b"\x9d"):
        data = b"ab" + byte
        result = decode_text(data, label)
        assert result.charset == codec
        assert not result.fallback
        assert result.text == data.decode(codec)


# Remaps whose target does not decode what the labelled codec decoded: latin1 labels go through
# the fallback chain (utf-8, cp1252, then iso8859-1) as before, so no byte is lost there.
NOT_STRICT_SUPERSETS = {("iso8859-1", "cp1252")}
# Remaps that decode every sequence, a handful of them to different (WHATWG) characters.
SOME_TEXT_DIFFERS = {("shift_jis", "cp932"), ("gb2312", "gbk")}


# Codecs labels read as before the remap; no longer allowed, still the reference for the audit.
REMAPPED_FROM = {"ascii", "euc_kr", "gb2312", "shift_jis"}


def _remaps() -> list[tuple[str, str]]:
    pairs = set()
    for label, new in charset.LABELS.items():
        old = _canonical(label)
        if old in ALLOWED_CODECS | REMAPPED_FROM and old != new:
            pairs.add((old, new))
    return sorted((o, n) for o, n in pairs if o is not None)


def _sequences() -> list[bytes]:
    singles = [bytes([a]) for a in range(256)]
    return singles + [bytes([a, b]) for a in range(0x80, 256) for b in range(256)]


@pytest.mark.parametrize(("old", "new"), _remaps())
def test_a_remapped_label_still_decodes_every_sequence_its_own_codec_decoded(
    old: str, new: str
) -> None:
    lost = 0
    changed = 0
    for seq in _sequences():
        try:
            expected = seq.decode(old)
        except UnicodeDecodeError:
            continue
        try:
            actual = seq.decode(new)
        except UnicodeDecodeError:
            lost += 1
            continue
        changed += actual != expected
    pair = (old, new)
    if pair not in NOT_STRICT_SUPERSETS:
        assert lost == 0
    if pair in SOME_TEXT_DIFFERS:
        assert changed <= 16
    elif pair not in NOT_STRICT_SUPERSETS:
        assert changed == 0


@pytest.mark.parametrize(
    ("label", "codec"),
    [
        ("cp65001", "utf-8"),
        ("u8", "utf-8"),
        ("utf", "utf-8"),
        ("macroman", "mac-roman"),
        ("x-mac-roman", "mac-roman"),
        ("ujis", "euc_jp"),
        ("u_jis", "euc_jp"),
        ("eucjp", "euc_jp"),
        *((str(n), f"cp{n}") for n in range(1250, 1259)),
        ("932", "cp932"),
        ("936", "gbk"),
        ("949", "cp949"),
        ("874", "cp874"),
        ("ks_x_1001", "cp949"),
        ("s_jis", "cp932"),
        ("ibm858", "cp858"),
        ("cp858", "cp858"),
        ("ccsid00858", "cp858"),
    ],
)
def test_labels_seen_in_real_mail_resolve(label: str, codec: str) -> None:
    assert resolve_charset(label) == codec


def test_a_pruned_codec_is_unreachable_and_its_labels_read_as_their_superset() -> None:
    for codec in REMAPPED_FROM:
        assert codec not in ALLOWED_CODECS
    for label, codec in [
        ("ascii", "cp1252"),
        ("shift_jis", "cp932"),
        ("euc_kr", "cp949"),
        ("gb2312", "gbk"),
    ]:
        assert resolve_charset(label) == codec
        assert not decode_text(b"abc", label).fallback
