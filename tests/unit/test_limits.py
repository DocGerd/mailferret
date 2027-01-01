import ast
import inspect
from pathlib import Path

import pytest
from pydantic import ValidationError

from mailferret import limits
from mailferret.config import Limits as ConfigLimits
from mailferret.config import parse
from mailferret.limits import CEILINGS, FLOOR_BOUND, FLOORS, Limits, merge

MIB = 1024**2
SECURITY_TABLE = {
    "L-01": {"max_message_bytes": 25 * MIB},
    "L-02": {"max_part_bytes": 2 * MIB},
    "L-03": {"max_body_chars": 100_000},
    "L-04": {"max_header_value_chars": 8_192},
    "L-05": {"max_header_bytes": 256 * 1024},
    "L-06": {"max_mime_depth": 16},
    "L-07": {"max_mime_parts": 256},
    "L-08": {"max_attachment_bytes": 10 * MIB},
    "L-09": {"max_pdf_pages": 50},
    "L-10": {
        "pdf_worker_seconds": 20,
        "pdf_worker_memory_bytes": 512 * MIB,
        "pdf_stream_bytes": 32 * MIB,
    },
    "L-11": {"imap_connect_seconds": 15},
    "L-12": {"imap_read_seconds": 30},
    "L-13": {"tool_deadline_seconds": 90},
    "L-14": {"credential_command_seconds": 10},
    "L-15": {"max_page_size": 200, "max_candidates": 10_000},
    "L-16": {"max_thread_messages": 100},
    "L-17": {"max_alias_period_days": 365, "max_alias_scan": 5_000},
    "L-18": {"max_attachments_listed": 100},
    "L-19": {"max_response_bytes": MIB},
    "L-20": {"max_line_bytes": MIB},
    "L-21": {"max_folders": 1_000},
    "L-22": {"credential_command_output_bytes": 4096},
    "L-23": {"max_query_chars": 256},
    "L-24": {"max_criteria": 16},
    "L-25": {"fetch_batch_size": 200},
    "L-26": {"max_command_response_bytes": 27 * MIB},
    "L-27": {"keyring_probe_seconds": 10},
    "L-28": {"credential_stderr_bytes": 16 * 1024},
    "L-29": {"credential_status_bytes": 16 * 1024},
    "L-30": {"max_header_values": 16},
    "L-31": {"max_header_addresses": 64},
    "L-32": {"max_response_line_bytes": 5 * MIB // 2},
    "L-37": {"max_thread_ids": 64},
    "L-44": {"idle_timeout_seconds": 900},
}
FLOOR_TABLE = {"L-33": {"auth_pause_seconds": 300}}
EXPECTED = {k: v for row in SECURITY_TABLE.values() for k, v in row.items()}


@pytest.mark.parametrize("lid", sorted(SECURITY_TABLE))
def test_every_l_row_has_its_ceiling_as_default(lid: str) -> None:
    defaults = Limits()
    for key, ceiling in SECURITY_TABLE[lid].items():
        assert CEILINGS[key] == ceiling
        assert getattr(defaults, key) == ceiling


def test_ceilings_are_read_only() -> None:
    with pytest.raises(TypeError):
        CEILINGS["max_folders"] = 10**9  # type: ignore[index]


def test_table_and_models_cover_the_same_keys() -> None:
    floors = {k: v for row in FLOOR_TABLE.values() for k, v in row.items()}
    assert dict(CEILINGS) == EXPECTED
    assert dict(FLOORS) == floors
    assert set(Limits.model_fields) == set(CEILINGS) | set(FLOORS)
    assert set(ConfigLimits.model_fields) == set(CEILINGS) | set(FLOORS)


def test_the_auth_pause_is_a_floor_that_config_may_only_raise() -> None:
    floor = FLOORS["auth_pause_seconds"]
    assert Limits().auth_pause_seconds == floor
    assert merge({"auth_pause_seconds": floor + 1}).auth_pause_seconds == floor + 1
    assert merge({"auth_pause_seconds": FLOOR_BOUND}).auth_pause_seconds == FLOOR_BOUND
    for bad in (floor - 1, 1, 0, -1, FLOOR_BOUND + 1):
        with pytest.raises(ValidationError, match="auth_pause_seconds"):
            merge({"auth_pause_seconds": bad})
        with pytest.raises(ValidationError, match="auth_pause_seconds"):
            Limits(auth_pause_seconds=bad)
    config = parse(
        '[accounts.a]\nhost = "imap.example.com"\ntls = "implicit"\n'
        'login = "user@example.com"\n[limits]\nauth_pause_seconds = 600\n'
    )
    assert config.limits.resolve().auth_pause_seconds == 600
    with pytest.raises(Exception, match="auth_pause_seconds"):
        parse(
            '[accounts.a]\nhost = "imap.example.com"\ntls = "implicit"\n'
            'login = "user@example.com"\n[limits]\nauth_pause_seconds = 60\n'
        )


def test_response_ceiling_covers_a_full_fallback_fetch() -> None:
    assert CEILINGS["max_command_response_bytes"] == (
        CEILINGS["max_message_bytes"] + 2 * CEILINGS["max_line_bytes"]
    )


def test_line_ceiling_exceeds_one_line_and_stays_under_the_response_total() -> None:
    assert CEILINGS["max_line_bytes"] < CEILINGS["max_response_line_bytes"]
    assert CEILINGS["max_response_line_bytes"] < CEILINGS["max_command_response_bytes"]


def test_model_is_frozen() -> None:
    value = Limits()
    with pytest.raises(ValidationError):
        value.max_page_size = 1  # type: ignore[misc]


@pytest.mark.parametrize(("key", "ceiling"), sorted(CEILINGS.items()))
def test_merge_lowers_but_never_raises(key: str, ceiling: int) -> None:
    floor = limits.FETCH_LINE_ALLOWANCE_BYTES + Limits().max_line_bytes
    lowest = floor if key == "max_response_line_bytes" else 1
    assert getattr(merge({key: lowest}), key) == lowest
    assert getattr(merge({key: ceiling}), key) == ceiling
    for bad in (ceiling + 1, 0, -1):
        with pytest.raises(ValidationError):
            merge({key: bad})
        with pytest.raises(ValidationError):
            Limits(**{key: bad})


def test_a_line_total_that_cannot_hold_one_fetched_message_is_rejected() -> None:
    line = Limits().max_line_bytes
    floor = line + limits.FETCH_LINE_ALLOWANCE_BYTES
    assert merge({"max_response_line_bytes": floor}).max_response_line_bytes == floor
    with pytest.raises(ValidationError, match="max_response_line_bytes"):
        merge({"max_response_line_bytes": floor - 1})
    with pytest.raises(ValidationError, match="max_response_line_bytes"):
        merge({"max_response_line_bytes": line + 1000})
    with pytest.raises(ValidationError, match="max_response_line_bytes"):
        merge({"max_line_bytes": 1024, "max_response_line_bytes": 2048})
    smaller = limits.FETCH_LINE_ALLOWANCE_BYTES + 1024
    assert merge({"max_line_bytes": 1024, "max_response_line_bytes": smaller})


def test_merge_ignores_none_and_rejects_unknown_and_non_int() -> None:
    assert merge({"max_page_size": None}) == Limits()
    with pytest.raises(ValidationError):
        merge({"max_everything": 1})
    for bad in (True, 1.0, "5"):
        with pytest.raises(ValidationError):
            merge({"max_page_size": bad})  # type: ignore[dict-item]


def test_config_limits_resolve() -> None:
    config = parse(
        '[accounts.a]\nhost = "imap.example.com"\ntls = "implicit"\n'
        'login = "user@example.com"\n[limits]\nmax_page_size = 10\n'
    )
    effective = config.limits.resolve()
    assert effective.max_page_size == 10
    assert effective.max_folders == CEILINGS["max_folders"]


def test_tool_argument_defaults_stay_under_lowered_ceilings() -> None:
    assert Limits().default_page_size == limits.DEFAULT_PAGE_SIZE == 25
    assert merge({"max_page_size": 5}).default_page_size == 5
    assert Limits().default_alias_period_days == 30
    assert merge({"max_alias_period_days": 7}).default_alias_period_days == 7


def test_limits_imports_no_mailferret_module() -> None:
    tree = ast.parse(inspect.getsource(limits))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.module is None or not node.module.startswith("mailferret")
        elif isinstance(node, ast.Import):
            assert all(not a.name.startswith("mailferret") for a in node.names)


def test_the_documented_values_of_l33_and_l34_to_l36_are_pinned() -> None:
    assert FLOORS["auth_pause_seconds"] == 300
    assert FLOOR_BOUND == 24 * 60 * 60
    assert limits.MAX_VAR_VALUE_CHARS == 256
    assert limits.MAX_VAR_SCAN_CHARS == MIB
    assert limits.MAX_VAR_CUSTOM_PROPERTIES == 4096


def test_the_documented_values_of_l41_are_pinned() -> None:
    assert limits.MAX_FOLDER_NAME_BYTES == 1024
    assert limits.MAX_REF_CHARS == 2048
    assert "max_folder_name_bytes" not in CEILINGS


def test_the_idle_timeout_is_a_ceiling_that_config_may_lower() -> None:
    assert Limits().idle_timeout_seconds == CEILINGS["idle_timeout_seconds"] == 900
    base = '[accounts.a]\nhost = "imap.example.com"\ntls = "implicit"\nlogin = "user@example.com"\n'
    lowered = parse(base + "[limits]\nidle_timeout_seconds = 1\n")
    assert lowered.limits.resolve().idle_timeout_seconds == 1
    for bad in (0, 901):
        with pytest.raises(Exception, match="idle_timeout_seconds"):
            parse(base + f"[limits]\nidle_timeout_seconds = {bad}\n")


MOVED_CAPS = {
    "REGISTER_STDOUT_BYTES": 4 * MIB,
    "REGISTER_STDERR_BYTES": 64 * 1024,
    "WSL_CONF_BYTES": 64 * 1024,
    "REGISTER_KILL_WAIT_SECONDS": 5.0,
    "AUTH_STDIN_SECONDS": 60.0,
    "BINDING_MAX_BYTES": 4096,
    "BACKEND_NAME_CHARS": 200,
    "CHARSET_LABEL_CHARS": 64,
    "MIME_BOUNDARY_CHARS": 128,
    "MIME_ENCODING_CHARS": 32,
    "PDF_RESULT_OVERHEAD_BYTES": 16 * 1024,
    "PDF_MAX_NOTES": 16,
    "CHECK_INTERVAL": 256,
    "MAX_MATH_DEPTH": 24,
    "COLOUR_TEXT_CHARS": 128,
    "HTML_URL_CHARS": 1024,
    "HTML_ALT_CHARS": 200,
    "HTML_STYLE_CHARS": 8192,
    "HTML_BUDGET_FACTOR": 3,
    "MAX_PARAMETER_PAIRS": 64,
    "PARAM_INDEX_DIGITS": 6,
    "PAGE_TREE_FACTOR": 20,
    "PAGE_ENTRY_FACTOR": 16,
    "PAGE_TREE_DEPTH": 32,
    "CLAIM_ROUNDS": 16,
    "MAX_GENERATION": 10**12,
    "MAX_LINK_HOPS": 16,
    "BUSY_SLICE_SECONDS": 0.25,
    "IDS_PER_SEARCH": 3,
    "BACKUP_ATTEMPTS": 1000,
    "BACKUPS_KEPT": 3,
    "MAX_BACKOFF": 32,
    "MIN_PREFILTER_CHARS": 3,
    "MIME_TOKEN_CHARS": 64,
    "MAX_ANNOUNCED_DIGITS": 10,
    "MAX_STAMP": 32_503_680_000.0,
    "PDF_ARG_DIGITS": 12,
    "MAX_REOPENED": 4,
    "MAX_REOPEN_RUN": 16,
    "REOPEN_WORK": 6,
    "REOPEN_BASE": 1000,
    "ENVELOPE_CLASS_ENTRIES": 131_072,
}


@pytest.mark.parametrize(("name", "value"), MOVED_CAPS.items())
def test_the_moved_caps_keep_their_values_and_are_not_config_keys(name: str, value: float) -> None:
    assert getattr(limits, name) == value
    assert name.lower() not in CEILINGS
    assert name.lower() not in Limits.model_fields


def test_the_binding_cap_is_its_own_constant_not_an_alias_of_the_marker_cap() -> None:
    values = {
        target.id: node.value
        for node in ast.parse(inspect.getsource(limits)).body
        if isinstance(node, ast.AnnAssign) and isinstance(target := node.target, ast.Name)
        if node.value is not None
    }
    assert isinstance(values["BINDING_MAX_BYTES"], ast.Constant)


MOVED_FROM = [
    ("registration/runtime.py", "_STDOUT_CAP", "REGISTER_STDOUT_BYTES"),
    ("registration/runtime.py", "_STDERR_CAP", "REGISTER_STDERR_BYTES"),
    ("registration/runtime.py", "_WSL_CONF_BYTES", "WSL_CONF_BYTES"),
    ("registration/runtime.py", "_KILL_WAIT_SECONDS", "REGISTER_KILL_WAIT_SECONDS"),
    ("cli/auth.py", "STDIN_SECONDS", "AUTH_STDIN_SECONDS"),
    ("credentials/bindings.py", "_MAX_BYTES", "BINDING_MAX_BYTES"),
    ("credentials/probe.py", None, "BACKEND_NAME_CHARS"),
    ("content/charset.py", "_MAX_LABEL_CHARS", "CHARSET_LABEL_CHARS"),
    ("content/mime.py", "_MAX_BOUNDARY", "MIME_BOUNDARY_CHARS"),
    ("content/mime.py", "_MAX_ENCODING_CHARS", "MIME_ENCODING_CHARS"),
    ("content/pdf_host.py", "_OVERHEAD", "PDF_RESULT_OVERHEAD_BYTES"),
    ("content/pdf_host.py", "_MAX_NOTES", "PDF_MAX_NOTES"),
    ("content/css.py", "CHECK_INTERVAL", "CHECK_INTERVAL"),
    ("content/css.py", "_MAX_MATH_DEPTH", "MAX_MATH_DEPTH"),
    ("content/css.py", None, "COLOUR_TEXT_CHARS"),
    ("content/html.py", "_MAX_URL_CHARS", "HTML_URL_CHARS"),
    ("content/html.py", "_MAX_ALT_CHARS", "HTML_ALT_CHARS"),
    ("content/html.py", "_MAX_STYLE_CHARS", "HTML_STYLE_CHARS"),
    ("content/html.py", "_BUDGET_FACTOR", "HTML_BUDGET_FACTOR"),
    ("content/html.py", None, "CHECK_INTERVAL"),
    ("content/headers.py", "MAX_PARAMETER_PAIRS", "MAX_PARAMETER_PAIRS"),
    ("content/mime.py", "MAX_PARAMETER_PAIRS", "MAX_PARAMETER_PAIRS"),
    ("content/headers.py", "_MAX_INDEX_DIGITS", "PARAM_INDEX_DIGITS"),
    ("content/pdf_worker.py", "PAGE_TREE_FACTOR", "PAGE_TREE_FACTOR"),
    ("content/pdf_worker.py", "PAGE_ENTRY_FACTOR", "PAGE_ENTRY_FACTOR"),
    ("content/pdf_worker.py", "PAGE_TREE_DEPTH", "PAGE_TREE_DEPTH"),
    ("auth/markers.py", "_CLAIM_ROUNDS", "CLAIM_ROUNDS"),
    ("auth/markers.py", "_MAX_GENERATION", "MAX_GENERATION"),
    ("cli/doctor_report.py", "_MAX_LINK_HOPS", "MAX_LINK_HOPS"),
    ("imap/lifecycle.py", "_BUSY_SLICE_SECONDS", "BUSY_SLICE_SECONDS"),
    ("query/thread.py", "_IDS_PER_SEARCH", "IDS_PER_SEARCH"),
    ("registration/files.py", "_BACKUP_ATTEMPTS", "BACKUP_ATTEMPTS"),
    ("server/result.py", "_MAX_BACKOFF", "MAX_BACKOFF"),
    ("aliases/match.py", "MIN_PREFILTER_CHARS", "MIN_PREFILTER_CHARS"),
    ("content/mime.py", None, "MIME_TOKEN_CHARS"),
    ("imap/grammar.py", "_MAX_ANNOUNCED_DIGITS", "MAX_ANNOUNCED_DIGITS"),
    ("auth/markers.py", "_MAX_STAMP", "MAX_STAMP"),
    ("content/pdf_worker.py", None, "PDF_ARG_DIGITS"),
    ("content/html.py", None, "MAX_REOPENED"),
    ("content/html.py", None, "MAX_REOPEN_RUN"),
    ("content/html.py", None, "REOPEN_WORK"),
    ("content/html.py", None, "REOPEN_BASE"),
    ("server/envelope.py", None, "ENVELOPE_CLASS_ENTRIES"),
    ("registration/files.py", None, "BACKUPS_KEPT"),
]


@pytest.mark.parametrize(("path", "old", "new"), MOVED_FROM)
def test_a_moved_cap_is_imported_from_limits_and_not_redefined(
    path: str, old: str | None, new: str
) -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "mailferret"
    tree = ast.parse((root / path).read_text(encoding="utf-8"))
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "mailferret.limits"
        for alias in node.names
    }
    assigned = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign | ast.AnnAssign)
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
    }
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    assert new in imported
    assert new in used
    assert new not in assigned
    assert old not in assigned


def test_the_documented_values_of_l94_to_l104_are_pinned() -> None:
    assert limits.WRITE_MAX_MESSAGES_DEFAULT == 25
    assert limits.WRITE_MAX_MESSAGES_CEILING == 100
    assert limits.PROPOSAL_LIFETIME_SECONDS == 300
    assert limits.MAX_PROPOSALS_PER_MINUTE == 10
    assert limits.MAX_OPEN_PROPOSALS == 20
    assert limits.MAX_PROPOSAL_FILE_BYTES == 512 * 1024
    assert limits.MAX_PREVIEW_FIELD_CHARS == 120
    assert limits.MAX_CREATE_FOLDER_LEVELS == 10
    assert limits.MAX_AUDIT_FILE_BYTES == MIB
    assert limits.MAX_AUDIT_KIND_BYTES == 16 * MIB
    assert limits.APPROVE_QUIET_SECONDS == 0.5
    assert limits.WRITE_MAX_RENAME_FOLDERS_DEFAULT == 25
    assert limits.WRITE_MAX_RENAME_FOLDERS_CEILING == 100
    assert not {"max_messages", "max_rename_folders", "max_proposals", "write"} & set(CEILINGS)
