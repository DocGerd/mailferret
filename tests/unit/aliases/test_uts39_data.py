"""The generated UTS #39 tables match the generator's pin; its parsers run offline."""

from __future__ import annotations

import importlib.util
import sys
from itertools import pairwise
from pathlib import Path
from types import ModuleType

import pytest

from mailferret.aliases import confusables, uts39_data

E_ACUTE = chr(0x00E9)
CYRILLIC_A = chr(0x0430)
HIRAGANA_A = chr(0x3042)
KATAKANA_A = chr(0x30A2)
HAN = chr(0x6F22)
ACUTE = chr(0x0301)
BOM = chr(0xFEFF)
SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "gen_confusables.py"


@pytest.fixture(scope="module")
def generator() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gen_confusables", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_the_data_module_records_the_generators_pin(generator: ModuleType) -> None:
    assert generator.VERSION == uts39_data.UNICODE_VERSION
    assert {name: digest for name, (_, digest) in generator.PINS.items()} == uts39_data.SOURCES
    assert all(url.startswith("https://") for url, _ in generator.PINS.values())


def test_the_data_module_carries_the_unicode_license() -> None:
    text = Path(uts39_data.__file__).read_text(encoding="utf-8")
    assert "Unicode License" in text and "COPYRIGHT AND PERMISSION NOTICE" in text


def test_the_tables_are_sorted_and_disjoint() -> None:
    for rows in (uts39_data.SCRIPT_RANGES, uts39_data.EXTENSION_RANGES):
        for (_, high, _), (low, _, _) in pairwise(rows):
            assert high < low
        assert all(lo <= hi for lo, hi, _ in rows)
    codes = [code for code, _ in uts39_data.CONFUSABLES]
    assert codes == sorted(set(codes))
    assert all(code >= 0x80 and proto.isascii() for code, proto in uts39_data.CONFUSABLES)


def test_known_scripts_resolve() -> None:
    assert confusables.mixed_script(f"p{CYRILLIC_A}ypal")
    assert not confusables.mixed_script("paypal")
    assert not confusables.mixed_script(f"{HIRAGANA_A}{KATAKANA_A}{HAN}")
    assert not confusables.mixed_script(f"a-1_{ACUTE}")
    assert confusables.ascii_lookalike(f"{CYRILLIC_A}")
    assert not confusables.ascii_lookalike(f"{E_ACUTE}")


def test_the_parsers_read_the_file_formats(generator: ModuleType) -> None:
    aliases = generator.parse_aliases("sc ; Latn ; Latin\nsc ; Zyyy ; Common\ngc ; Lu ; X\n")
    assert aliases == {"Latin": "Latn", "Common": "Zyyy"}
    scripts = generator.parse_scripts("0041..005A ; Latin # L&\n0020 ; Common # Zs\n", aliases)
    assert scripts == [(0x20, 0x20, "Zyyy"), (0x41, 0x5A, "Latn")]
    ext = generator.parse_extensions("0951..0952 ; Deva Latn # Mn\n")
    assert ext == [(0x951, 0x952, ("Deva", "Latn"))]
    table = (
        f"{BOM}# c\n0430 ;\t0061 ;\tMA\t# x\n0041 0042 ;\t0043 ;\tMA\t# y\n"
        "212A ;\t004B ;\tMA\t# k\n"
    )
    assert generator.parse_confusables(table) == [(0x430, "a"), (0x212A, "K")]


def test_a_changed_file_or_version_is_refused(generator: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "Scripts.txt").write_bytes(b"# Scripts-0.0.0.txt\n")
    with pytest.raises(SystemExit, match="sha256"):
        generator.fetch("Scripts.txt", tmp_path)


def test_render_is_deterministic_and_importable(generator: ModuleType) -> None:
    out = generator.render(
        [(0x20, 0x20, "Zyyy"), (0x41, 0x5A, "Latn"), (0x5B, 0x5B, "Latn")],
        [(0x951, 0x952, ("Deva", "Latn"))],
        [(0x430, "a")],
        {name: digest for name, (_, digest) in generator.PINS.items()},
    )
    assert out == generator.render(
        [(0x20, 0x20, "Zyyy"), (0x41, 0x5A, "Latn"), (0x5B, 0x5B, "Latn")],
        [(0x951, 0x952, ("Deva", "Latn"))],
        [(0x430, "a")],
        {name: digest for name, (_, digest) in generator.PINS.items()},
    )
    namespace: dict[str, object] = {}
    exec(compile(out, "<generated>", "exec"), namespace)  # noqa: S102
    assert namespace["SCRIPT_RANGES"] == ((0x20, 0x20, 2), (0x41, 0x5B, 1))
    assert namespace["CONFUSABLES"] == ((0x430, "a"),)
