#!/usr/bin/env python3
"""Generate ``src/mailferret/aliases/uts39_data.py`` from the Unicode data files (stdlib only).

    python3 scripts/gen_confusables.py [--cache DIR] [--output PATH] [--check]

Downloads the four files of ONE pinned Unicode version, refuses any whose sha256 differs from the
pin or whose header names another version, and writes the data module: script ranges, script
extensions and the confusables whose prototype is ASCII. ``--check`` compares instead of writing.
To refresh, change ``VERSION`` and ``PINS`` together, run the script, and review the diff.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
import urllib.request
from pathlib import Path
from typing import Final

VERSION: Final = "16.0.0"
_UCD: Final = f"https://www.unicode.org/Public/{VERSION}/ucd/"
_SECURITY: Final = f"https://www.unicode.org/Public/security/{VERSION}/"
PINS: Final[dict[str, tuple[str, str]]] = {
    "Scripts.txt": (
        _UCD + "Scripts.txt",
        "9e88f0a677df47311106340be8ede2ecdacd9c1c931831218d2be6d5508e0039",
    ),
    "ScriptExtensions.txt": (
        _UCD + "ScriptExtensions.txt",
        "049117ce26b9769fe2749b06eef51a50a89faef4a97764dd2d81daa715980700",
    ),
    "PropertyValueAliases.txt": (
        _UCD + "PropertyValueAliases.txt",
        "440fd3e5460b9bfe31da67b6f923992e1989d31fe2ed91e091c4b8f8e2620bf9",
    ),
    "confusables.txt": (
        _SECURITY + "confusables.txt",
        "95bd0aad6dced5ebc63436f459c06ab21a8d107cd842fb57f5c3a1e91bca8611",
    ),
}
OUTPUT: Final = Path(__file__).resolve().parents[1] / "src/mailferret/aliases/uts39_data.py"
TIMEOUT_SECONDS: Final = 60
MAX_BYTES: Final = 8 * 1024 * 1024

_VERSION_LINE: Final = {
    "Scripts.txt": re.compile(rf"# Scripts-{re.escape(VERSION)}\.txt"),
    "ScriptExtensions.txt": re.compile(rf"# ScriptExtensions-{re.escape(VERSION)}\.txt"),
    "PropertyValueAliases.txt": re.compile(rf"# PropertyValueAliases-{re.escape(VERSION)}\.txt"),
    "confusables.txt": re.compile(rf"# Version: {re.escape(VERSION)}"),
}

LICENSE: Final = """\
Unicode data files, Copyright (c) 1991-2024 Unicode, Inc. Distributed under the Unicode License
v3 (https://www.unicode.org/license.txt):

COPYRIGHT AND PERMISSION NOTICE

Copyright (c) 1991-2024 Unicode, Inc.

NOTICE TO USER: Carefully read the following legal agreement. BY DOWNLOADING, INSTALLING,
COPYING OR OTHERWISE USING DATA FILES, AND/OR SOFTWARE, YOU UNEQUIVOCALLY ACCEPT, AND AGREE TO
BE BOUND BY, ALL OF THE TERMS AND CONDITIONS OF THIS AGREEMENT. IF YOU DO NOT AGREE, DO NOT
DOWNLOAD, INSTALL, COPY, DISTRIBUTE OR USE THE DATA FILES OR SOFTWARE.

Permission is hereby granted, free of charge, to any person obtaining a copy of data files and
any associated documentation (the "Data Files") or software and any associated documentation
(the "Software") to deal in the Data Files or Software without restriction, including without
limitation the rights to use, copy, modify, merge, publish, distribute, and/or sell copies of
the Data Files or Software, and to permit persons to whom the Data Files or Software are
furnished to do so, provided that either (a) this copyright and permission notice appear with
all copies of the Data Files or Software, or (b) this copyright and permission notice appear in
associated Documentation.

THE DATA FILES AND SOFTWARE ARE PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A
PARTICULAR PURPOSE AND NONINFRINGEMENT OF THIRD PARTY RIGHTS. IN NO EVENT SHALL THE COPYRIGHT
HOLDER OR HOLDERS INCLUDED IN THIS NOTICE BE LIABLE FOR ANY CLAIM, OR ANY SPECIAL INDIRECT OR
CONSEQUENTIAL DAMAGES, OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS OF USE, DATA OR PROFITS,
WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING OUT OF OR IN
CONNECTION WITH THE USE OR PERFORMANCE OF THE DATA FILES OR SOFTWARE.

Except as contained in this notice, the name of a copyright holder shall not be used in
advertising or otherwise to promote the sale, use or other dealings in these Data Files or
Software without prior written authorization of the copyright holder.\
"""

BOM: Final = chr(0xFEFF)
Range = tuple[int, int, int]


def fetch(name: str, cache: Path | None) -> str:
    """The pinned file as text; every source is checked against its sha256 and version header."""
    url, digest = PINS[name]
    if cache is not None and (cache / name).is_file():
        raw = (cache / name).read_bytes()
    else:
        if not url.startswith("https://"):
            raise SystemExit(f"{name}: refusing a non-https source")
        with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310
            raw = response.read(MAX_BYTES + 1)
        if cache is not None:
            cache.mkdir(parents=True, exist_ok=True)
            (cache / name).write_bytes(raw)
    if len(raw) > MAX_BYTES:
        raise SystemExit(f"{name}: larger than {MAX_BYTES} bytes")
    if hashlib.sha256(raw).hexdigest() != digest:
        raise SystemExit(f"{name}: sha256 differs from the pin")
    text = raw.decode("utf-8").lstrip(BOM)
    if not any(_VERSION_LINE[name].fullmatch(line) for line in text.splitlines()[:12]):
        raise SystemExit(f"{name}: header does not name Unicode {VERSION}")
    return text


def _data_lines(text: str) -> list[str]:
    return [line.split("#", 1)[0].strip() for line in text.splitlines() if line[:1] not in "#\n "]


def _span(field: str) -> tuple[int, int]:
    low, _, high = field.strip().partition("..")
    return int(low, 16), int(high or low, 16)


def parse_aliases(text: str) -> dict[str, str]:
    """Long script name to its four-letter code, from the ``sc`` lines."""
    out: dict[str, str] = {}
    for line in _data_lines(text):
        parts = [part.strip() for part in line.split(";")]
        if len(parts) >= 3 and parts[0] == "sc":
            out[parts[2]] = parts[1]
    return out


def parse_scripts(text: str, codes: dict[str, str]) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    for line in _data_lines(text):
        if not line:
            continue
        span, _, name = line.partition(";")
        low, high = _span(span)
        out.append((low, high, codes[name.strip()]))
    return sorted(out)


def parse_extensions(text: str) -> list[tuple[int, int, tuple[str, ...]]]:
    out: list[tuple[int, int, tuple[str, ...]]] = []
    for line in _data_lines(text):
        if not line:
            continue
        span, _, names = line.partition(";")
        low, high = _span(span)
        out.append((low, high, tuple(sorted(names.split()))))
    return sorted(out)


def parse_confusables(text: str) -> list[tuple[int, str]]:
    """Single code points that are not ASCII and whose prototype is ASCII only."""
    out: dict[int, str] = {}
    for line in _data_lines(text.lstrip(BOM)):
        if not line:
            continue
        source, target, kind = (part.strip() for part in line.split(";")[:3])
        if kind != "MA" or len(source.split()) != 1:
            continue
        code = int(source, 16)
        proto = "".join(chr(int(part, 16)) for part in target.split())
        if code >= 0x80 and proto.isascii() and proto.isprintable() and proto.strip():
            out[code] = proto
    return sorted(out.items())


def _merge(ranges: list[Range]) -> list[Range]:
    merged: list[Range] = []
    for low, high, index in ranges:
        if merged and merged[-1][2] == index and merged[-1][1] + 1 == low:
            merged[-1] = (merged[-1][0], high, index)
        else:
            merged.append((low, high, index))
    return merged


def _ascii_literal(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _tuple_lines(items: tuple[int, ...]) -> list[str]:
    """One tuple row as the formatter writes it: inline, else one element per line."""
    inline = "    (" + ", ".join(map(str, items)) + ("," if len(items) == 1 else "") + "),"
    if len(inline) <= 100:
        return [inline]
    return ["    ("] + [f"        {item}," for item in items] + ["    ),"]


def render(
    scripts: list[tuple[int, int, str]],
    extensions: list[tuple[int, int, tuple[str, ...]]],
    confusables: list[tuple[int, str]],
    digests: dict[str, str],
) -> str:
    names = sorted({name for _, _, name in scripts} | {n for _, _, ns in extensions for n in ns})
    index = {name: i for i, name in enumerate(names)}
    script_rows = _merge([(lo, hi, index[name]) for lo, hi, name in scripts])
    out = ['"""Script and confusable data from the Unicode Character Database and UTS #39.', ""]
    out += [
        "Generated by scripts/gen_confusables.py; do not edit.",
        "Read by aliases/confusables.py only.",
        "``CONFUSABLES`` holds the code points outside ASCII whose UTS #39 prototype is ASCII.",
        "",
    ]
    out += LICENSE.splitlines()
    out += ['"""', "", "from __future__ import annotations", "", "from typing import Final", ""]
    out += [f'UNICODE_VERSION: Final = "{VERSION}"', "", "SOURCES: Final = {"]
    out += [f'    "{name}": "{digests[name]}",' for name in sorted(digests)]
    out += ["}", "", "# Script codes; the tables below hold indexes into this tuple.", ""]
    out += ["SCRIPTS: Final = ("] + [f'    "{name}",' for name in names] + [")", ""]
    out += ["# (first code point, last code point, script index), sorted, disjoint.", ""]
    out += ["SCRIPT_RANGES: Final = ("]
    out += [f"    (0x{lo:04X}, 0x{hi:04X}, {i})," for lo, hi, i in script_rows] + [")", ""]
    sets = sorted({tuple(sorted(index[n] for n in ns)) for _, _, ns in extensions})
    out += [
        "# Distinct Script_Extensions sets, as script indexes.",
        "",
        "EXTENSION_SETS: Final = (",
    ]
    for group in sets:
        out += _tuple_lines(group)
    out += [
        ")",
        "",
        "# (first, last, index into EXTENSION_SETS) where Script_Extensions differs.",
        "",
    ]
    out += ["EXTENSION_RANGES: Final = ("]
    for lo, hi, ns in extensions:
        key = tuple(sorted(index[n] for n in ns))
        out.append(f"    (0x{lo:04X}, 0x{hi:04X}, {sets.index(key)}),")
    out += [")", "", "# (code point, ASCII prototype), sorted.", "", "CONFUSABLES: Final = ("]
    out += [f"    (0x{code:04X}, {_ascii_literal(proto)})," for code, proto in confusables]
    out += [")", ""]
    return "\n".join(out)


def build(cache: Path | None) -> str:
    texts = {name: fetch(name, cache) for name in PINS}
    codes = parse_aliases(texts["PropertyValueAliases.txt"])
    return render(
        parse_scripts(texts["Scripts.txt"], codes),
        parse_extensions(texts["ScriptExtensions.txt"]),
        parse_confusables(texts["confusables.txt"]),
        {name: digest for name, (_, digest) in PINS.items()},
    )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, help="directory holding or receiving the files")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    parser.add_argument("--check", action="store_true", help="fail if the output file differs")
    args = parser.parse_args(argv)
    text = build(args.cache)
    if args.check:
        if args.output.read_text(encoding="utf-8") != text:
            print(f"{args.output} is out of date; rerun without --check", file=sys.stderr)
            return 1
        return 0
    args.output.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
