"""Reading `icacls <path> /save`: a name line, then the SDDL line (A§2.5.4, T-31)."""

from __future__ import annotations

import codecs
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

ALIASES = {
    "S-1-5-32-544": "BA",
    "S-1-5-32-545": "BU",
    "S-1-5-18": "SY",
    "S-1-3-0": "CO",
    "S-1-3-4": "OW",
}
_ACE = re.compile(r"\(([^()]*)\)")


def decode_save(raw: bytes) -> str:
    """`icacls /save` writes UTF-16LE, with or without a BOM."""
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16")
    return raw.decode("utf-16-le" if b"\0" in raw else "utf-8")


def sddl_in(text: str) -> str:
    """The second of exactly two non-empty lines; anything else raises."""
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) != 2:
        raise ValueError(f"expected a name line and an SDDL line, got {len(lines)} lines")
    if not lines[1].startswith("D:"):
        raise ValueError("the second line is not an SDDL line with a DACL")
    return lines[1]


def trustees_of(sddl: str) -> set[str]:
    """Trustees of the DACL entries in an SDDL string, well-known SIDs as their aliases."""
    start = sddl.find("D:")
    if start < 0:
        raise ValueError(f"no DACL in {sddl!r}")
    end = sddl.find("S:", start)
    dacl = sddl[start : end if end >= 0 else len(sddl)]
    found: set[str] = set()
    for ace in _ACE.findall(dacl):
        fields = ace.split(";")
        if len(fields) < 6:
            raise ValueError(f"unreadable entry {ace!r} in {sddl!r}")
        found.add(ALIASES.get(fields[5], fields[5]))
    return found


def foreign_trustees(sddl: str, own_sid: str) -> set[str]:
    allowed = {"BA", "SY", "CO", "OW", own_sid}
    if own_sid.endswith("-500"):
        allowed.add("LA")
    return trustees_of(sddl) - allowed


@dataclass(frozen=True)
class SavedAcl:
    """What one `icacls /save` gave; `problem` is set when no access list could be read."""

    trustees: frozenset[str]
    foreign: frozenset[str]
    problem: str | None
    report: str


def save_acl(path: Path, out: Path, own_sid: str) -> SavedAcl:
    """Does not raise for a failed or unreadable save, so every target can be reported."""
    args = ["icacls", str(path), "/save", str(out)]
    try:
        done = subprocess.run(  # noqa: S603
            args,
            check=False,
            capture_output=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        stdout = getattr(error, "stdout", None)
        stderr = getattr(error, "stderr", None)
        problem_run = f"icacls did not run: {type(error).__name__}: {error}"
        partial = out.read_bytes() if out.is_file() else b""
        report = (
            f"{path.name}: problem={problem_run!r} exit=None\n"
            f"  stdout={stdout!r}\n  stderr={stderr!r}\n  len={len(partial)} raw={partial!r}"
        )
        return SavedAcl(frozenset(), frozenset(), problem_run, report)
    raw = b""
    text = ""
    trustees: set[str] = set()
    foreign: set[str] = set()
    problem: str | None = None
    try:
        raw = out.read_bytes()
        text = decode_save(raw)
        sddl = sddl_in(text)
        trustees = trustees_of(sddl)
        foreign = foreign_trustees(sddl, own_sid)
        if not trustees:
            problem = "empty access list"
    except (OSError, ValueError) as error:
        problem = f"{type(error).__name__}: {error}"
    if done.returncode != 0:
        problem = f"icacls failed; {problem}"
    report = (
        f"{path.name}: problem={problem!r} foreign={sorted(foreign)} exit={done.returncode}\n"
        f"  stdout={done.stdout!r}\n  stderr={done.stderr!r}\n"
        f"  len={len(raw)} raw={raw!r}\n  text={text!r}"
    )
    return SavedAcl(frozenset(trustees), frozenset(foreign), problem, report)
