from __future__ import annotations

import unicodedata
from collections.abc import Callable

import pytest

from mailferret.content.extractors import extract_text
from mailferret.content.invisible import clean_text
from mailferret.content.mime import DecodedPart, PartInfo
from tests.fixtures import generators

CANARY = "MAILFERRET-CANARY"

# Hidden or reordering characters, and what attachment text must hold once they are gone.
HIDDEN = {
    "zero_width_space": chr(0x200B),
    "bidi_override": chr(0x202E),
    "bidi_isolate": chr(0x2066),
    "byte_order_mark": chr(0xFEFF),
    "tag_character": chr(0xE0041),
    "grapheme_joiner": chr(0x034F),
    "hangul_choseong_filler": chr(0x115F),
    "hangul_jungseong_filler": chr(0x1160),
    "hangul_filler": chr(0x3164),
    "halfwidth_hangul_filler": chr(0xFFA0),
    "khmer_inherent_aq": chr(0x17B4),
    "khmer_inherent_aa": chr(0x17B5),
    "variation_selector_1": chr(0xFE00),
    "variation_selector_15": chr(0xFE0E),
    "variation_selector_17": chr(0xE0100),
    "variation_selector_256": chr(0xE01EF),
}
CONTROLS = {
    "nul": chr(0x00),
    "bell": chr(0x07),
    "vertical_tab": chr(0x0B),
    "form_feed": chr(0x0C),
    "escape": chr(0x1B),
    "delete": chr(0x7F),
    "c1_next_line": chr(0x85),
    "c1_last": chr(0x9F),
}
KEPT = {
    "accents": "Café naïve Übergröße",
    "cjk": "日本語 中文 한국어",
    "emoji_presentation": "❤️ ☺️",
    "zwj_free_emoji": "\U0001f44d\U0001f3fd \U0001f1e9\U0001f1ea",
    "hangul_syllables": "안녕하세요",
    "khmer": "ខ្មែរ",
    "arabic": "مرحبا",
    "hebrew": "שלום",
    "layout": "a\tb\nc\r\nd",
}


def part(content_type: str) -> PartInfo:
    return PartInfo("2", content_type, "8bit", None, 1, charset="utf-8", disposition="attachment")


def plain(text: str) -> DecodedPart:
    return extract_text(part("text/plain"), text.encode("utf-8"))


def pdf(text: str) -> DecodedPart:
    return extract_text(part("application/pdf"), generators.unicode_text_pdf(text))


Extract = Callable[[str], DecodedPart]
EXTRACTORS: dict[str, Extract] = {"text/plain": plain, "application/pdf": pdf}


def kinds(result: DecodedPart) -> list[str]:
    return [n.kind for n in result.notes if n.kind != "memory_cap_unavailable"]


@pytest.fixture(params=sorted(EXTRACTORS))
def extract(request: pytest.FixtureRequest) -> Extract:
    extractor: Extract = EXTRACTORS[request.param]
    return extractor


@pytest.mark.parametrize("name", sorted(HIDDEN))
def test_hidden_characters_are_stripped_from_every_extractor(name: str, extract: Extract) -> None:
    result = extract(f"before{HIDDEN[name]}{CANARY}{HIDDEN[name]}after")
    assert result.text == f"before{CANARY}after"
    assert kinds(result) == ["format_stripped"]
    assert result.notes[-1].part == "2"


@pytest.mark.parametrize("name", sorted(CONTROLS))
def test_control_characters_become_spaces_in_every_extractor(name: str, extract: Extract) -> None:
    result = extract(f"before{CONTROLS[name]}after")
    assert result.text == "before after"
    assert kinds(result) == ["format_stripped"]


@pytest.mark.parametrize("name", sorted(KEPT))
def test_ordinary_text_is_untouched_and_not_noted(name: str, extract: Extract) -> None:
    result = extract(KEPT[name])
    assert sorted(result.text or "") == sorted(KEPT[name])  # a PDF reader may reorder RTL runs
    assert kinds(result) == []
    assert plain(KEPT[name]).text == KEPT[name]


def test_every_extractor_cleans_like_the_body_text_does() -> None:
    sample = "".join(HIDDEN.values()) + "".join(CONTROLS.values()) + "ok" + "".join(KEPT.values())
    cleaned, changed = clean_text(sample)
    assert changed
    result = plain(sample)
    assert result.text == cleaned
    assert not any(unicodedata.category(c) == "Cf" for c in cleaned)


def test_a_custom_extractor_is_cleaned_too() -> None:
    def extractor(info: PartInfo, data: bytes, limits: object) -> DecodedPart:
        return DecodedPart(info.section, "aㅤb\x07c", None, False, ())

    result = extract_text(part("x/y"), b"", extractors={"x/y": extractor})
    assert result.text == "ab c"
    assert kinds(result) == ["format_stripped"]
