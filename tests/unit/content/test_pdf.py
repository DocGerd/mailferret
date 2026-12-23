"""T-06: PDF worker caps, hardened pypdf configuration, bombs, host fail-closed behaviour."""

from __future__ import annotations

import base64
import dataclasses
import inspect
import json
import os
import stat
import sys
import threading
import time
import typing
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pypdf import Configuration, PdfReader, apply_configuration, get_configuration

from mailferret.content import pdf_host, pdf_worker
from mailferret.content.extractors import DEFAULT_EXTRACTORS, extract_text
from mailferret.content.mime import PartInfo
from mailferret.content.pdf_host import extract_pdf, parse_result, run_bounded, worker_argv
from mailferret.content.pdf_worker import (
    UnclassifiedConfigurationError,
    WorkerLimits,
    extract,
    free_threaded_build,
    hardened_overrides,
    hardening_gaps,
)
from mailferret.limits import (
    CEILINGS,
    MIB,
    PAGE_ENTRY_FACTOR,
    PAGE_TREE_DEPTH,
    PAGE_TREE_FACTOR,
    Limits,
)
from tests.fixtures import generators
from tests.support.pdf import REFUSAL, pdf_refused_here

LIMITS = Limits()
STREAM = LIMITS.pdf_stream_bytes
PY = sys.executable
FREE_THREADED = free_threaded_build()
needs_pdf_extraction = pytest.mark.usefixtures("pdf_extraction")


def kinds(result: pdf_host.PdfText) -> list[tuple[str, str | None]]:
    """Notes, without the platform-dependent memory-cap note (asserted on its own)."""
    return [(n.kind, n.limit) for n in result.notes if n.kind != "memory_cap_unavailable"]


def python(code: str) -> list[str]:
    return [PY, "-I", "-c", code]


# --- pypdf configuration ---------------------------------------------------------------------


def applied(limits: Limits = LIMITS) -> dict[str, object]:
    return hardened_overrides(Configuration(), stream_bytes=limits.pdf_stream_bytes)


def test_no_integer_field_exceeds_the_stream_cap() -> None:
    assert hardening_gaps(Configuration(), stream_bytes=STREAM), "pypdf defaults are above the cap"
    with apply_configuration(**applied()):
        config = get_configuration()
        assert hardening_gaps(config, stream_bytes=STREAM) == []
        for field in dataclasses.fields(config):
            value = getattr(config, field.name)
            if type(value) is int:
                assert value <= STREAM, field.name


def program_fields() -> list[str]:
    hints = typing.get_type_hints(Configuration)
    return [
        f.name
        for f in dataclasses.fields(Configuration)
        if str in typing.get_args(hints[f.name]) and type(None) in typing.get_args(hints[f.name])
    ]


def test_every_program_field_is_overridden_to_none() -> None:
    names = program_fields()
    assert "jbig2dec_binary" in names
    for name in names:
        configured = dataclasses.replace(Configuration(), **{name: "/x/prog"})
        overrides = hardened_overrides(configured, stream_bytes=STREAM)
        with apply_configuration(configured, **overrides):
            assert getattr(get_configuration(), name) is None, name


def test_every_installed_configuration_field_is_classified() -> None:
    kinds_by_name = dict(pdf_worker._classify(Configuration()))
    assert set(kinds_by_name) == {f.name for f in dataclasses.fields(Configuration)}
    assert kinds_by_name["page_merge_box"] == kinds_by_name["disable_legacy_handling"] == "benign"
    assert kinds_by_name["jbig2dec_binary"] == "program"
    assert set(kinds_by_name.values()) <= {"int", "program", "benign"}


def configuration_with(**types: object) -> object:
    """A ``Configuration`` look-alike where the named fields are added or retyped."""
    real = Configuration()
    hints = {**typing.get_type_hints(Configuration), **types}
    values = {name: getattr(real, name, None) for name in hints}
    fake = dataclasses.make_dataclass("Fake", list(hints.items()), kw_only=True)
    return fake(**values)


@pytest.mark.parametrize("hint", [float, int | None, list[int], bytes], ids=str)
def test_a_field_of_an_unhandled_type_fails_closed(hint: object) -> None:
    fake: Any = configuration_with(brand_new=hint)
    with pytest.raises(UnclassifiedConfigurationError, match="brand_new"):
        hardened_overrides(fake, stream_bytes=STREAM)
    with pytest.raises(UnclassifiedConfigurationError, match="brand_new"):
        hardening_gaps(fake, stream_bytes=STREAM)


def test_a_benign_name_with_another_type_is_not_benign() -> None:
    other: Any = configuration_with(page_merge_box=float)
    with pytest.raises(UnclassifiedConfigurationError, match="page_merge_box"):
        hardening_gaps(other, stream_bytes=STREAM)


def test_the_worker_reports_a_failure_note_for_an_unclassified_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pypdf

    monkeypatch.setattr(
        pypdf, "Configuration", lambda: configuration_with(brand_new=float), raising=True
    )
    body = json.loads(extract(generators.plain_pdf(), worker_limits()))
    assert body["text"] == ""
    assert body["notes"] == [["part_failed", None]]


def test_the_hardening_check_runs_before_the_reader_is_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pypdf

    built: list[int] = []

    class Spy(PdfReader):
        def __init__(self, *args: object, **kwargs: object) -> None:
            built.append(1)
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(pypdf, "PdfReader", Spy)
    monkeypatch.setattr(pdf_worker, "hardening_gaps", lambda *a, **k: ["x"])
    body = json.loads(extract(generators.plain_pdf(), worker_limits()))
    assert built == []
    assert body["notes"] == [["part_failed", None]]


def test_a_configured_program_is_reported_as_a_gap() -> None:
    for name in program_fields():
        configured = dataclasses.replace(Configuration(), **{name: "/usr/bin/prog"})
        assert name in hardening_gaps(configured, stream_bytes=STREAM)
        cleared = dataclasses.replace(Configuration(), **{name: None})
        assert name not in hardening_gaps(cleared, stream_bytes=STREAM)


def test_page_tree_fields_derive_from_the_l09_ceiling_and_a_fixed_depth() -> None:
    overrides = applied(Limits(max_pdf_pages=1))
    tree = PAGE_TREE_FACTOR * CEILINGS["max_pdf_pages"]
    assert overrides["page_tree_maximum_entries"] == tree
    assert overrides["page_tree_maximum_page_entries"] == tree * PAGE_ENTRY_FACTOR
    assert overrides["page_tree_maximum_depth"] == PAGE_TREE_DEPTH


@needs_pdf_extraction
@pytest.mark.parametrize("pages", [1, 2])
def test_a_lowered_page_limit_still_reads_ordinary_documents(pages: int) -> None:
    small = Limits(max_pdf_pages=pages)
    flat = extract_pdf(generators.plain_pdf(pages=25), small)
    assert flat.text is not None and flat.text.count("Hello PDF") == pages
    assert kinds(flat) == [("limit_exceeded", "L-09")]
    nested = extract_pdf(generators.nested_page_tree_pdf(pages=5, depth=3), small)
    assert nested.text is not None and nested.text.count("Hello PDF") == pages
    assert kinds(nested) == [("limit_exceeded", "L-09")]


def test_reader_constructor_limits_stay_at_pypdf_defaults() -> None:
    params = inspect.signature(PdfReader.__init__).parameters
    assert params["root_object_recovery_limit"].default == 10_000
    assert params["xref_stream_maximum_entries"].default == 2_000_000
    assert params["xref_rebuild_maximum_entries"].default == 2_000_000
    seen: list[dict[str, object]] = []

    class Spy(PdfReader):
        def __init__(self, *args: object, **kwargs: object) -> None:
            seen.append(dict(kwargs))
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]

    import pypdf

    original = pypdf.PdfReader
    pypdf.PdfReader = Spy  # type: ignore[misc]
    try:
        extract(generators.plain_pdf(), worker_limits())
    finally:
        pypdf.PdfReader = original  # type: ignore[misc]
    assert seen == [{}]


def worker_limits(**changes: int) -> WorkerLimits:
    base = WorkerLimits(
        pages=LIMITS.max_pdf_pages,
        chars=LIMITS.max_body_chars,
        stream_bytes=STREAM,
        memory=LIMITS.pdf_worker_memory_bytes,
        input_bytes=LIMITS.max_attachment_bytes,
    )
    return dataclasses.replace(base, **changes)


def test_configuration_is_applied_in_the_parsing_thread() -> None:
    import pypdf

    seen: list[list[str]] = []

    class Spy(PdfReader):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, **kwargs)  # type: ignore[arg-type]
            seen.append(hardening_gaps(get_configuration(), stream_bytes=STREAM))

    original = pypdf.PdfReader
    pypdf.PdfReader = Spy  # type: ignore[misc]
    out: list[bytes] = []
    try:
        thread = threading.Thread(
            target=lambda: out.append(extract(generators.plain_pdf(), worker_limits()))
        )
        thread.start()
        thread.join()
    finally:
        pypdf.PdfReader = original  # type: ignore[misc]
    assert seen == [[]]
    assert json.loads(out[0])["text"] == "Hello PDF"


# --- the worker end to end -------------------------------------------------------------------


@needs_pdf_extraction
def test_plain_pdf_text() -> None:
    result = extract_pdf(generators.plain_pdf())
    assert result.text == "Hello PDF"
    assert kinds(result) == []
    assert not result.truncated


@needs_pdf_extraction
def test_injection_text_is_returned_as_data() -> None:
    result = extract_pdf(generators.injection_pdf())
    assert result.text is not None and "CANARY" in result.text


@needs_pdf_extraction
def test_deflate_bomb_between_the_cap_and_the_pypdf_default_is_limited() -> None:
    inflated = STREAM + 8 * MIB  # below pypdf's own 75 MB default
    started = time.monotonic()
    result = extract_pdf(generators.deflate_bomb_pdf(inflated))
    assert result.text is None
    assert ("limit_exceeded", "L-10") in kinds(result)
    assert time.monotonic() - started < LIMITS.pdf_worker_seconds


@needs_pdf_extraction
def test_page_bomb_of_100000_pages_is_limited() -> None:
    started = time.monotonic()
    result = extract_pdf(generators.page_bomb_pdf(100_000))
    assert result.text is None
    assert ("limit_exceeded", "L-09") in kinds(result)
    assert time.monotonic() - started < LIMITS.pdf_worker_seconds


@needs_pdf_extraction
def test_cyclic_page_tree_ends_without_text_inside_the_timeout() -> None:
    started = time.monotonic()
    result = extract_pdf(generators.cyclic_page_tree_pdf())
    assert result.text is None
    assert kinds(result) == [("malformed", None)]
    assert time.monotonic() - started < LIMITS.pdf_worker_seconds


@needs_pdf_extraction
def test_more_pages_than_the_limit_keeps_the_first_pages_and_says_so() -> None:
    result = extract_pdf(generators.plain_pdf(pages=LIMITS.max_pdf_pages + 1))
    assert result.text is not None
    assert result.text.count("Hello PDF") == LIMITS.max_pdf_pages
    assert result.truncated
    assert kinds(result) == [("limit_exceeded", "L-09")]


@needs_pdf_extraction
def test_page_tree_beyond_the_derived_bound_is_limited() -> None:
    pages = PAGE_TREE_FACTOR * LIMITS.max_pdf_pages  # the root node counts as an entry
    within = extract_pdf(generators.plain_pdf(pages=pages - 1))
    assert within.text is not None and within.truncated
    beyond = extract_pdf(generators.plain_pdf(pages=pages + 1))
    assert beyond.text is None
    assert ("limit_exceeded", "L-09") in kinds(beyond)


@needs_pdf_extraction
def test_text_is_capped_at_the_char_limit() -> None:
    small = Limits(max_body_chars=50)
    result = extract_pdf(generators.plain_pdf(text="x" * 200), small)
    assert result.text == "x" * 50
    assert result.truncated
    assert ("limit_exceeded", "L-03") in kinds(result)


OWNER = "owner-pw"
USER = "user-pw"


def encrypted(user_password: str, algorithm: str, text: str) -> bytes:
    from io import BytesIO

    from pypdf import PdfWriter

    writer = PdfWriter(clone_from=PdfReader(BytesIO(generators.plain_pdf(text=text))))
    writer.encrypt(user_password, owner_password=OWNER, algorithm=algorithm)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


@needs_pdf_extraction
@pytest.mark.parametrize("algorithm", ["RC4-128", "AES-128"])
def test_a_password_protected_pdf_yields_no_text_and_an_unsupported_note(algorithm: str) -> None:
    data = encrypted(USER, algorithm, "PROTECTED-CANARY")
    assert b"PROTECTED-CANARY" not in data
    result = extract_pdf(data)
    assert result.text is None
    assert kinds(result) == [("unsupported", None)]
    assert "PROTECTED-CANARY" not in repr(result)


@needs_pdf_extraction
def test_an_empty_user_password_pdf_is_decrypted_and_read() -> None:
    result = extract_pdf(encrypted("", "RC4-128", "OPEN-CANARY"))
    assert result.text == "OPEN-CANARY"
    assert kinds(result) == []


def worker_result(data: bytes, **changes: int) -> dict[str, typing.Any]:
    """The worker's JSON as ``extract`` returns it, before the host recaps anything."""
    body = json.loads(pdf_worker.extract(data, worker_limits(**changes)))
    assert isinstance(body, dict)
    return body


def test_the_worker_caps_its_own_text_at_the_char_limit() -> None:
    body = worker_result(generators.plain_pdf(text="x" * 200), chars=50)
    assert body["text"] == "x" * 50
    assert body["truncated"] is True
    assert ["limit_exceeded", "L-03"] in body["notes"]
    within = worker_result(generators.plain_pdf(text="x" * 50), chars=50)
    assert within["text"] == "x" * 50
    assert within["truncated"] is False
    assert ["limit_exceeded", "L-03"] not in within["notes"]


def test_the_worker_stops_reading_pages_once_the_char_limit_is_passed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    read: list[int] = []

    def pages(*_args: object) -> typing.Iterator[str]:
        for index in range(100):
            read.append(index)
            yield "x" * 30

    monkeypatch.setattr(pdf_worker, "_pages", pages)
    body = worker_result(generators.plain_pdf(), chars=50)
    assert read == [0, 1]
    assert body["text"] == "\n\n".join(["x" * 30, "x" * 30])[:50]
    assert body["truncated"] is True


@needs_pdf_extraction
def test_malformed_and_truncated_inputs_cost_a_note_only() -> None:
    for data in (b"", b"not a pdf", generators.truncated_pdf(), b"%PDF-1.4\n" + b"\0" * 1000):
        result = extract_pdf(data)
        assert result.text is None
        assert kinds(result)


def test_input_over_the_attachment_limit_never_spawns(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("worker spawned")

    monkeypatch.setattr(pdf_host, "run_bounded", boom)
    result = extract_pdf(b"%PDF-" + b"0" * LIMITS.max_attachment_bytes)
    assert kinds(result) == [("limit_exceeded", "L-08")]


@needs_pdf_extraction
def test_worker_itself_refuses_input_over_its_cap() -> None:
    argv = [PY, "-I", "-m", pdf_host.WORKER_MODULE]
    for name, value in (
        ("pages", 5),
        ("chars", 100),
        ("stream-bytes", STREAM),
        ("memory", 512 * MIB),
        ("input-bytes", 10),
    ):
        argv += [f"--{name}", str(value)]
    result = run_bounded(argv, b"x" * 11, deadline=20, memory_bytes=512 * MIB, stdout_cap=65536)
    assert result.returncode == 0
    assert json.loads(result.stdout)["notes"] == [["limit_exceeded", "L-08"]]


@pytest.mark.parametrize("args", [[], ["--pages", "0"], ["--pages", "x"] * 5, ["a"] * 10])
def test_worker_rejects_bad_arguments(args: list[str]) -> None:
    result = run_bounded(
        [PY, "-I", "-m", pdf_host.WORKER_MODULE, *args],
        b"",
        deadline=20,
        memory_bytes=512 * MIB,
        stdout_cap=1024,
    )
    assert result.returncode == 2
    assert result.stdout == b""


# --- jbig2dec -------------------------------------------------------------------------------


def fake_jbig2dec(directory: Path) -> Path:
    log = directory / "runs.log"
    if sys.platform == "win32":
        script = directory / "jbig2dec.bat"
        script.write_text(f'@echo run>>"{log}"\r\n@exit /b 1\r\n')
    else:
        script = directory / "jbig2dec"
        script.write_text(f'#!/bin/sh\necho run >> "{log}"\nexit 1\n')
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return log


def pass_path_to_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo the empty host environment so the override, not a missing ``PATH``, is under test."""
    monkeypatch.setattr(pdf_host, "_POSIX_ENV", ("PATH",))
    monkeypatch.setattr(pdf_host, "_WINDOWS_ENV", (*pdf_host._WINDOWS_ENV, "PATH"))


@needs_pdf_extraction
def test_jbig2_stream_spawns_no_process_and_yields_a_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = fake_jbig2dec(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    pass_path_to_worker(monkeypatch)
    result = extract_pdf(generators.jbig2_content_pdf())
    assert not log.exists(), "jbig2dec was run"
    assert result.text is None or result.text == ""
    assert kinds(result)


def test_the_fake_jbig2dec_is_run_when_the_override_is_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: without the ``None`` override pypdf finds and runs the program on ``PATH``."""
    log = fake_jbig2dec(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    pass_path_to_worker(monkeypatch)
    pdf = tmp_path / "in.pdf"
    pdf.write_bytes(generators.jbig2_content_pdf())
    script = tmp_path / "control.py"
    script.write_text(
        "import sys\n"
        "from mailferret.content import pdf_worker as w\n"
        "w.hardened_overrides = lambda *a, **k: {}\n"
        "w.hardening_gaps = lambda *a, **k: []\n"
        "limits = w.WorkerLimits(50, 100000, 1 << 25, 1 << 29, 1 << 24)\n"
        "w.extract(open(sys.argv[1], 'rb').read(), limits)\n"
    )
    run_bounded(
        [PY, "-I", str(script), str(pdf)],
        b"",
        deadline=30,
        memory_bytes=LIMITS.pdf_worker_memory_bytes,
        stdout_cap=65536,
    )
    assert log.exists()


# --- the host --------------------------------------------------------------------------------


def test_timeout_returns_within_the_deadline_and_kills_the_worker() -> None:
    started = time.monotonic()
    result = run_bounded(
        python("import time; time.sleep(60)"),
        b"",
        deadline=1,
        memory_bytes=LIMITS.pdf_worker_memory_bytes,
        stdout_cap=1024,
    )
    assert result.status == "timeout"
    assert result.returncode is not None
    assert time.monotonic() - started < 10


def test_hanging_worker_maps_to_limit_exceeded(monkeypatch: pytest.MonkeyPatch) -> None:
    started = time.monotonic()
    result = extract_pdf(
        generators.plain_pdf(),
        Limits(pdf_worker_seconds=1),
        argv=python("import time; time.sleep(60)"),
    )
    assert kinds(result) == [("limit_exceeded", "L-10")]
    assert time.monotonic() - started < 10


def test_output_flood_is_cut_and_limited() -> None:
    started = time.monotonic()
    result = extract_pdf(
        generators.plain_pdf(),
        argv=python("import sys; sys.stdout.buffer.write(b'a' * (64 * 1024 * 1024))"),
    )
    assert result.text is None
    assert kinds(result) == [("limit_exceeded", "L-03")]
    assert time.monotonic() - started < 20


def test_stderr_flood_does_not_block_the_worker() -> None:
    result = extract_pdf(
        generators.plain_pdf(),
        argv=python(
            "import sys; sys.stderr.write('e' * (4 * 1024 * 1024)); "
            'sys.stdout.write(\'{"v":1,"text":"ok","truncated":false,"notes":[]}\')'
        ),
    )
    assert result.text == "ok"


def test_failed_worker_and_garbage_output_fail_closed() -> None:
    for code in ("import sys; sys.exit(3)", "print('not json')", "print('[1]')", "print('')"):
        assert kinds(extract_pdf(b"%PDF-", argv=python(code))) == [("part_failed", None)]


def test_missing_interpreter_fails_closed() -> None:
    result = extract_pdf(b"%PDF-", argv=["/nonexistent/python-for-mailferret"])
    assert kinds(result) == [("part_failed", None)]


@pytest.mark.parametrize(
    "body",
    [
        {"v": 2, "text": "", "truncated": False, "notes": []},
        {"v": 1, "text": 1, "truncated": False, "notes": []},
        {"v": 1, "text": "", "truncated": "no", "notes": []},
        {"v": 1, "text": "", "truncated": False, "notes": [["nope", None]]},
        {"v": 1, "text": "", "truncated": False, "notes": [["malformed", "evil text"]]},
        {"v": 1, "text": "", "truncated": False, "notes": [["malformed", None, 1]]},
        {"v": 1, "text": "", "truncated": False, "notes": [["malformed", None]] * 17},
        {"v": 1, "text": "", "truncated": False, "notes": "x"},
    ],
)
def test_result_validation(body: object) -> None:
    result = parse_result(json.dumps(body).encode(), LIMITS)
    assert kinds(result) == [("part_failed", None)]


def test_result_text_is_recapped_and_scrubbed() -> None:
    small = Limits(max_body_chars=10)
    raw = json.dumps({"v": 1, "text": "a" * 50, "truncated": False, "notes": []}).encode()
    result = parse_result(raw, small)
    assert result.text == "a" * 10 and result.truncated
    assert ("limit_exceeded", "L-03") in kinds(result)
    lone = b'{"v":1,"text":"a\\ud800b","truncated":false,"notes":[]}'
    kept = parse_result(lone, LIMITS).text
    assert kept is not None
    kept.encode("utf-8")


def test_worker_environment_is_minimal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAILFERRET_TEST_CANARY", "secret")
    result = run_bounded(
        python("import os; print(os.environ.get('MAILFERRET_TEST_CANARY', 'absent'))"),
        b"",
        deadline=20,
        memory_bytes=LIMITS.pdf_worker_memory_bytes,
        stdout_cap=1024,
    )
    assert result.stdout.strip() == b"absent"


def test_the_worker_gets_no_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", os.environ.get("PATH", "/usr/bin"))
    result = run_bounded(
        python("import json, os; print(json.dumps(sorted(os.environ)))"),
        b"",
        deadline=20,
        memory_bytes=LIMITS.pdf_worker_memory_bytes,
        stdout_cap=1024,
    )
    names = json.loads(result.stdout)
    assert "PATH" not in names
    if sys.platform != "win32":
        assert set(names) <= {"LC_CTYPE"}  # set by the interpreter's own locale coercion


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_the_environment_allowlist_has_no_path(
    monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    for name in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "HOME"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setattr(sys, "platform", platform)
    env = pdf_host._env()
    assert "PATH" not in env and "HOME" not in env
    assert set(env) == ({"SYSTEMROOT", "TEMP", "TMP"} if platform == "win32" else set())


def test_argv_carries_the_limits_and_isolated_mode() -> None:
    small = Limits(max_pdf_pages=7, max_body_chars=99)
    argv = worker_argv(small)
    assert argv[1:4] == ["-I", "-m", pdf_host.WORKER_MODULE]
    assert argv[argv.index("--pages") + 1] == "7"
    assert argv[argv.index("--chars") + 1] == "99"
    assert argv[argv.index("--memory") + 1] == str(small.pdf_worker_memory_bytes)
    assert argv[argv.index("--stream-bytes") + 1] == str(small.pdf_stream_bytes)


# --- memory cap ------------------------------------------------------------------------------

CAP = 256 * MIB
HOG = 768 * MIB


def hog(cap_for_worker: int, job_cap: int) -> pdf_host.RunResult:
    """The production cap function and spawn function around an allocation over the cap."""
    code = (
        "from mailferret.content.pdf_worker import apply_memory_limit; "
        f"apply_memory_limit({cap_for_worker}); "
        f"data = bytearray({HOG}); data[::4096] = b'x' * len(data[::4096]); print('survived')"
    )
    return run_bounded(python(code), b"", deadline=60, memory_bytes=job_cap, stdout_cap=1024)


def test_memory_hog_survives_without_a_cap() -> None:
    result = hog(4096 * MIB, 4096 * MIB)
    assert result.stdout.strip() == b"survived", "control: the hog must fit without a cap"


@pytest.mark.skipif(
    sys.platform == "darwin" or (FREE_THREADED and sys.platform != "win32"),
    reason="not enforced there, pinned below",
)
def test_memory_cap_stops_the_hog() -> None:
    result = hog(CAP, CAP)
    assert result.status == "exited"
    assert result.stdout.strip() != b"survived"
    assert result.returncode != 0


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS behaviour")
def test_macos_rlimit_as_is_not_enforced_so_the_fallback_bound_applies() -> None:
    """Observed on the macOS runners: ``setrlimit`` is refused and the allocation succeeds."""
    result = hog(CAP, CAP)
    assert result.stdout.strip() == b"survived", f"enforced now? rc={result.returncode}"


@pytest.mark.skipif(
    not (FREE_THREADED and sys.platform.startswith("linux")), reason="free-threaded Linux"
)
def test_free_threaded_allocator_arena_is_outside_rlimit_as() -> None:
    """The allocator reserves address space at start-up, so an over-cap allocation succeeds."""
    result = hog(CAP, CAP)
    assert result.stdout.strip() == b"survived", f"enforced now? rc={result.returncode}"


@pytest.fixture
def restore_rlimit_as() -> typing.Iterator[None]:
    import resource

    saved = resource.getrlimit(resource.RLIMIT_AS)
    yield
    resource.setrlimit(resource.RLIMIT_AS, saved)


@pytest.mark.skipif(sys.platform == "win32", reason="the host's job object caps there")
@pytest.mark.usefixtures("restore_rlimit_as")
def test_a_free_threaded_build_reports_the_cap_as_not_enforced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pdf_worker, "free_threaded_build", lambda: True)
    assert pdf_worker.apply_memory_limit(8192 * MIB) is False
    monkeypatch.setattr(pdf_worker, "free_threaded_build", lambda: False)
    assert pdf_worker.apply_memory_limit(8192 * MIB) is (sys.platform != "darwin")


@pytest.mark.skipif(sys.platform == "win32", reason="the host's job object caps there")
@pytest.mark.usefixtures("restore_rlimit_as")
def test_a_free_threaded_build_puts_the_note_in_the_worker_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    argv = worker_argv(LIMITS)[4:]
    stdout = io.TextIOWrapper(io.BytesIO())
    monkeypatch.setattr(
        pdf_worker.sys, "stdin", io.TextIOWrapper(io.BytesIO(generators.plain_pdf()))
    )
    monkeypatch.setattr(pdf_worker.sys, "stdout", stdout)
    monkeypatch.setattr(pdf_worker, "free_threaded_build", lambda: True)
    assert pdf_worker.main(argv) == 0
    body = json.loads(stdout.buffer.getvalue())
    assert body["notes"] == [["memory_cap_unavailable", None]]
    assert body["text"] == "Hello PDF"


def test_apply_memory_limit_reports_what_the_os_did() -> None:
    code = (
        "from mailferret.content.pdf_worker import apply_memory_limit; "
        f"print(apply_memory_limit({4096 * MIB}))"
    )
    result = run_bounded(python(code), b"", deadline=20, memory_bytes=4096 * MIB, stdout_cap=1024)
    assert result.stdout.strip() in (b"True", b"False")
    if sys.platform.startswith("linux"):
        assert result.stdout.strip() == str(not FREE_THREADED).encode()
    if sys.platform == "win32":
        assert result.stdout.strip() == b"False"
    if sys.platform == "darwin":
        assert result.stdout.strip() == b"False"


# --- the registry ----------------------------------------------------------------------------


def part(content_type: str, encoding: str = "7bit", section: str = "2") -> PartInfo:
    return PartInfo(
        section=section,
        content_type=content_type,
        encoding=encoding,
        size=None,
        depth=1,
        disposition="attachment",
    )


@needs_pdf_extraction
def test_registry_extracts_a_base64_pdf() -> None:
    data = base64.encodebytes(generators.plain_pdf())
    result = extract_text(part("application/pdf", "base64"), data)
    assert result.text == "Hello PDF"
    assert result.section == "2"


@needs_pdf_extraction
def test_registry_notes_carry_the_section() -> None:
    result = extract_text(part("application/pdf"), generators.cyclic_page_tree_pdf())
    assert result.text is None
    assert [(n.kind, n.part) for n in result.notes if n.kind != "memory_cap_unavailable"] == [
        ("malformed", "2")
    ]


def test_registry_plain_text_and_unsupported_types() -> None:
    assert extract_text(part("text/plain"), b"hello").text == "hello"
    html = extract_text(part("text/html"), b"<p>x</p>")
    assert (html.text, html.notes) == ("x", ())
    assert extract_text(part("image/png"), b"\x89PNG").notes[0].kind == "unsupported"
    assert extract_text(part("application/pdf", "uuencode"), b"x").notes[0].kind == "unsupported"
    assert set(DEFAULT_EXTRACTORS) == {"application/pdf", "text/plain", "text/html"}


def test_registry_isolates_a_failing_extractor() -> None:
    def broken(*args: object) -> None:
        raise ValueError("secret mail text")

    result = extract_text(part("text/plain"), b"x", extractors={"text/plain": broken})  # type: ignore[dict-item]
    assert result.text is None
    assert [n.kind for n in result.notes] == ["part_failed"]
    assert "secret" not in repr(result)


def test_registry_refuses_oversized_input() -> None:
    small = Limits(max_attachment_bytes=1024)
    result = extract_text(part("text/plain"), b"a" * 2000, small)
    assert [(n.kind, n.limit) for n in result.notes] == [("limit_exceeded", "L-08")]


# --- fuzz ------------------------------------------------------------------------------------

BASE = generators.plain_pdf(pages=2)


@settings(
    max_examples=60,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)
@given(
    st.lists(st.tuples(st.integers(0, len(BASE) - 1), st.integers(0, 255)), max_size=12),
    st.integers(0, len(BASE)),
)
def test_mutated_pdfs_never_raise_in_the_worker(edits: list[tuple[int, int]], cut: int) -> None:
    data = bytearray(BASE)
    for pos, value in edits:
        data[pos] = value
    body = json.loads(extract(bytes(data[: cut or len(data)]), worker_limits()))
    assert body["v"] == 1 and isinstance(body["text"], str)


@settings(max_examples=100, deadline=None)
@given(st.binary(max_size=2048))
def test_arbitrary_worker_output_never_raises_in_the_host(raw: bytes) -> None:
    result = parse_result(raw, LIMITS)
    assert isinstance(result, pdf_host.PdfText)


# --- review follow-ups -----------------------------------------------------------------------


def test_memory_error_in_a_page_maps_to_the_l10_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from pypdf import PageObject

    def hog_page(self: object, *args: object, **kwargs: object) -> str:
        raise MemoryError

    monkeypatch.setattr(PageObject, "extract_text", hog_page)
    body = json.loads(extract(generators.plain_pdf(pages=3), worker_limits()))
    assert body["notes"] == [["limit_exceeded", "L-10"]]
    assert body["text"] == ""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads RLIMIT_AS back")
def test_the_real_worker_applies_the_memory_limit_to_itself() -> None:
    memory = 400 * MIB
    argv = worker_argv(Limits(pdf_worker_memory_bytes=memory))[4:]
    code = (
        "import resource, sys\n"
        "from mailferret.content import pdf_worker\n"
        f"pdf_worker.main({argv!r})\n"
        "sys.stdout.write('\\n%d' % resource.getrlimit(resource.RLIMIT_AS)[0])\n"
    )
    result = run_bounded(
        python(code),
        generators.plain_pdf(),
        deadline=30,
        memory_bytes=4096 * MIB,
        stdout_cap=65536,
    )
    payload, _, limit = result.stdout.rpartition(b"\n")
    assert int(limit) == memory
    expected = [["memory_cap_unavailable", None]] * FREE_THREADED
    if pdf_refused_here():
        expected = [["unsupported", None], ["memory_cap_unavailable", None]]
    assert json.loads(payload)["notes"] == expected


# --- no room under the cap --------------------------------------------------------------------

LINUX = sys.platform.startswith("linux")


def all_notes(result: pdf_host.PdfText) -> list[tuple[str, str | None]]:
    return sorted((n.kind, n.limit) for n in result.notes)


def refusing_limits() -> Limits:
    """Limits under which the real worker of this build has no room for ``pypdf``."""
    if pdf_refused_here():
        return LIMITS
    if LINUX and not FREE_THREADED:
        return Limits(pdf_worker_memory_bytes=16 * MIB)  # below any interpreter's own size
    pytest.skip("this build reads PDFs under any cap")


ANY_PDF = {
    "plain": generators.plain_pdf,
    "encrypted": lambda: encrypted(USER, "AES-128", "PROTECTED-CANARY"),
    "truncated": generators.truncated_pdf,
    "not_a_pdf": lambda: b"not a PDF",
    "deflate_bomb": lambda: generators.deflate_bomb_pdf(STREAM + 8 * MIB),
    "page_bomb": lambda: generators.page_bomb_pdf(100_000),
    "cyclic_page_tree": generators.cyclic_page_tree_pdf,
}


@pytest.mark.parametrize("name", ANY_PDF)
def test_with_no_room_under_the_cap_every_pdf_gets_the_same_refusal(name: str) -> None:
    limits = refusing_limits()
    result = extract_pdf(ANY_PDF[name](), limits)
    assert result.text is None and not result.truncated
    assert all_notes(result) == REFUSAL


def test_a_refusing_worker_does_not_get_as_far_as_the_input_limit() -> None:
    lowered = refusing_limits().model_copy(update={"max_attachment_bytes": 10})
    result = run_bounded(
        worker_argv(lowered),
        b"x" * MIB,
        deadline=20,
        memory_bytes=lowered.pdf_worker_memory_bytes,
        stdout_cap=65536,
    )
    assert result.returncode == 0
    assert all_notes(parse_result(result.stdout, LIMITS)) == REFUSAL


@pytest.mark.skipif(FREE_THREADED, reason="regular builds only")
def test_a_regular_build_is_never_refused() -> None:
    assert extract_pdf(generators.plain_pdf()).text == "Hello PDF"


def test_a_build_is_refused_exactly_when_pypdf_cannot_be_imported_under_the_cap() -> None:
    memory = LIMITS.pdf_worker_memory_bytes
    code = (
        "from mailferret.content import pdf_worker\n"
        f"pdf_worker.apply_memory_limit({memory})\n"
        "import pypdf\n"
    )
    imported = run_bounded(python(code), b"", deadline=30, memory_bytes=memory, stdout_cap=1024)
    result = extract_pdf(generators.plain_pdf())
    if imported.returncode == 0:
        assert result.text == "Hello PDF"
    else:
        assert result.text is None
        assert all_notes(result) == REFUSAL


def test_the_probe_module_is_not_loaded_when_the_worker_starts() -> None:
    """Were it loaded already, importing it would succeed with no room left."""
    code = (
        "import sys\n"
        "import mailferret.content.pdf_worker\n"
        "print('lxml.etree' in sys.modules, 'lxml.etree' in sys.builtin_module_names)\n"
    )
    result = run_bounded(python(code), b"", deadline=20, memory_bytes=512 * MIB, stdout_cap=1024)
    assert result.stdout.split() == [b"False", b"False"]


@pytest.mark.skipif(FREE_THREADED, reason="a free-threaded worker may have no room at all")
def test_a_broken_pypdf_with_room_under_the_cap_is_not_called_a_refusal() -> None:
    argv = worker_argv(LIMITS)[4:]
    code = (
        "import builtins, sys\n"
        "from mailferret.content import pdf_worker\n"
        "real = builtins.__import__\n"
        "def broken(name, *args, **kwargs):\n"
        "    if name == 'pypdf':\n"
        "        raise ImportError('broken')\n"
        "    return real(name, *args, **kwargs)\n"
        "builtins.__import__ = broken\n"
        f"sys.exit(pdf_worker.main({argv!r}))\n"
    )
    result = extract_pdf(generators.plain_pdf(), argv=python(code))
    assert result.text is None
    host = [("memory_cap_unavailable", None)] * pdf_worker.cap_unenforced_here()  # macOS
    assert all_notes(result) == [*host, ("part_failed", None)]


@pytest.mark.parametrize(
    ("probe", "refused"),
    [
        (None, False),
        (ImportError, True),
        (MemoryError, True),
        (OSError, True),
        (ModuleNotFoundError, False),
    ],
)
def test_a_failed_pypdf_import_is_judged_by_the_probe_and_reads_no_input(
    monkeypatch: pytest.MonkeyPatch, probe: type[Exception] | None, refused: bool
) -> None:
    import builtins
    import io

    real_import = builtins.__import__
    seen: list[str] = []

    def stub(name: str, *args: Any, **kwargs: Any) -> Any:
        if name in ("pypdf", "lxml.etree"):
            seen.append(name)
            error = ImportError if name == "pypdf" else probe
            if error is not None:
                raise error("failed to map segment from shared object")
        return real_import(name, *args, **kwargs)

    def cap(memory_bytes: int) -> bool:
        seen.append("cap")
        return True

    class Unread:
        @property
        def buffer(self) -> typing.NoReturn:
            raise AssertionError("the input was read")

    stdout = io.TextIOWrapper(io.BytesIO())
    monkeypatch.setattr(pdf_worker.sys, "stdin", Unread())
    monkeypatch.setattr(pdf_worker.sys, "stdout", stdout)
    monkeypatch.setattr(pdf_worker, "apply_memory_limit", cap)
    monkeypatch.setattr(builtins, "__import__", stub)
    assert pdf_worker.main(worker_argv(LIMITS)[4:]) == 0
    body = json.loads(stdout.buffer.getvalue())
    assert body["text"] == ""
    if refused and sys.platform != "win32":  # Windows: the host's job object caps
        assert body["notes"] == [["unsupported", None], ["memory_cap_unavailable", None]]
    else:
        assert body["notes"] == [["part_failed", None]]
    on_windows = sys.platform == "win32"
    assert seen == ["cap", "pypdf"] + ([] if on_windows else ["lxml.etree"])


def test_missing_memory_cap_is_visible_as_a_note() -> None:
    body = json.loads(extract(generators.plain_pdf(), worker_limits(), memory_capped=False))
    assert body["notes"] == [["memory_cap_unavailable", None]]
    assert body["text"] == "Hello PDF"
    result = extract_pdf(generators.plain_pdf())
    present = any(n.kind == "memory_cap_unavailable" for n in result.notes)
    assert present == pdf_worker.cap_unenforced_here()


def test_a_failed_job_object_is_noted_by_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b'{"v":1,"text":"ok","truncated":false,"notes":[]}'
    fake = pdf_host.RunResult("exited", 0, body, job_failed=True)
    monkeypatch.setattr(pdf_host, "run_bounded", lambda *a, **k: fake)
    result = extract_pdf(b"%PDF-")
    assert result.text == "ok"
    assert [n.kind for n in result.notes] == ["memory_cap_unavailable"]


@pytest.mark.skipif(sys.platform == "win32", reason="the host's job object caps there")
@pytest.mark.parametrize(
    "fake",
    [
        pdf_host.RunResult("timeout", None),
        pdf_host.RunResult("output_exceeded", None),
        pdf_host.RunResult("exited", 137),
        pdf_host.RunResult("exited", 0, b"not json"),
        pdf_host.RunResult("exited", 0, b'{"v":1,"text":"ok","truncated":false,"notes":[]}'),
        pdf_host.RunResult(
            "exited",
            0,
            b'{"v":1,"text":"ok","truncated":false,"notes":[["memory_cap_unavailable",null]]}',
        ),
    ],
    ids=["deadline", "overflow", "crash", "invalid-json", "ok", "worker-noted"],
)
def test_the_host_notes_an_unenforced_cap_on_every_path_that_ran_the_worker(
    monkeypatch: pytest.MonkeyPatch, fake: pdf_host.RunResult
) -> None:
    monkeypatch.setattr(pdf_worker, "free_threaded_build", lambda: True)
    monkeypatch.setattr(pdf_host, "run_bounded", lambda *a, **k: fake)
    seen = [n.kind for n in extract_pdf(b"%PDF-").notes]
    assert seen.count("memory_cap_unavailable") == 1


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="GIL Linux build")
def test_the_host_adds_no_cap_note_where_the_cap_is_enforced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pdf_worker, "free_threaded_build", lambda: False)
    monkeypatch.setattr(pdf_host, "run_bounded", lambda *a, **k: pdf_host.RunResult("exited", 137))
    assert [n.kind for n in extract_pdf(b"%PDF-").notes] == ["part_failed"]


def _alive(pid: int) -> bool:
    import subprocess

    if sys.platform == "win32":
        out = subprocess.run(  # noqa: S603
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        return str(pid) in out
    out = subprocess.run(  # noqa: S603
        ["ps", "-o", "stat=", "-p", str(pid)],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    return bool(out) and not out.startswith("Z")


def _wait_dead(pid: int) -> bool:
    end = time.monotonic() + 10
    while time.monotonic() < end:
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return False


@pytest.mark.parametrize(
    "worker_exits",
    [
        False,
        pytest.param(
            True,
            marks=pytest.mark.skipif(
                sys.platform != "win32" and not hasattr(os, "waitid"),
                reason="a reaped leader's group is never killed (no waitid)",
            ),
        ),
    ],
    ids=["hangs", "exits_leaving_child"],
)
def test_descendants_of_the_worker_are_killed(tmp_path: Path, worker_exits: bool) -> None:
    pidfile = tmp_path / "child.pid"
    code = (
        "import subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(120)'],"
        " stdout=sys.stdout)\n"
        f"open({str(pidfile)!r}, 'w').write(str(child.pid))\n"
        + ("" if worker_exits else "time.sleep(120)\n")
    )
    started = time.monotonic()
    result = run_bounded(python(code), b"", deadline=4, memory_bytes=4096 * MIB, stdout_cap=1024)
    assert time.monotonic() - started < 15
    assert pidfile.exists(), "the worker never started its child"
    pid = int(pidfile.read_text())
    try:
        assert result.status == "timeout"
        assert _wait_dead(pid), "grandchild survived the deadline"
    finally:
        if _alive(pid) and sys.platform != "win32":
            os.kill(pid, 9)


@needs_pdf_extraction
def test_cf_controls_are_stripped_from_every_extractor_and_noted() -> None:
    raw = generators.format_control_pdf()
    assert "‮" in (extract_pdf(raw).text or ""), "control: the PDF yields Cf characters"
    result = extract_text(part("application/pdf"), raw)
    assert result.text == "x"
    assert [(n.kind, n.part) for n in result.notes if n.kind != "memory_cap_unavailable"] == [
        ("format_stripped", "2")
    ]
    plain = extract_text(part("text/plain"), "a‮b​c".encode())
    assert plain.text == "abc"
    assert [n.kind for n in plain.notes] == ["format_stripped"]
    clean = extract_text(part("text/plain"), b"abc")
    assert clean.notes == ()


def _result_with_notes(count: int) -> bytes:
    notes = [["limit_exceeded", "L-08"]] * count
    body = {"v": pdf_worker.RESULT_VERSION, "text": "hi", "truncated": False, "notes": notes}
    return json.dumps(body).encode()


def test_a_worker_result_with_more_notes_than_the_cap_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert parse_result(_result_with_notes(2), LIMITS).text == "hi"
    monkeypatch.setattr(pdf_host, "PDF_MAX_NOTES", 1)
    assert parse_result(_result_with_notes(2), LIMITS).text is None
    assert parse_result(_result_with_notes(1), LIMITS).text == "hi"


def test_the_worker_stdout_bound_adds_the_result_overhead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[int] = []

    def capture(*_args: object, stdout_cap: int, **_kwargs: object) -> object:
        seen.append(stdout_cap)
        raise RuntimeError

    monkeypatch.setattr(pdf_host, "run_bounded", capture)
    monkeypatch.setattr(pdf_host, "PDF_RESULT_OVERHEAD_BYTES", 7)
    extract_pdf(b"%PDF-", LIMITS)
    assert seen == [6 * LIMITS.max_body_chars + 7]
