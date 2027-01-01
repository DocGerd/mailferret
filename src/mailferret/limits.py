"""The L-table of SECURITY §5: ceilings, defaults and the merge with ``[limits]`` (A§1)."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Self

from pydantic import BaseModel, ConfigDict, model_validator

KIB: Final = 1024
MIB: Final = 1024 * KIB

# Bytes charged per response line on top of its length (L-26): what imaplib keeps for one untagged
# line of a new type. Not a [limits] key: lowering it would weaken the bound. The measurement and
# its margin are in tests/unit/imap/test_overhead.py.
LINE_OVERHEAD_BYTES: Final = 424

# Line bytes allowed per folder-list line beyond its overhead in a non-FETCH response (L-32).
# Not a [limits] key.
LIST_LINE_ALLOWANCE_BYTES: Final = 512

# Line bytes (with their overhead) one fetched message is allowed in a FETCH response (L-32).
# Measured in tests/integration/test_fetch_allowance.py (the corpus, a 256-part BODYSTRUCTURE)
# and tests/unit/query/test_allowance.py (an ENVELOPE of literals). Not a [limits] key.
FETCH_LINE_ALLOWANCE_BYTES: Final = 96 * KIB

# Bytes read from one auth marker file (T-16). Not a [limits] key: it only bounds a local read.
MARKER_MAX_BYTES: Final = 4 * KIB

# Seconds one `register` helper process (claude, wslpath) or the PyPI release check may take, and
# characters of a helper's error text shown to the user, and of the duplicate key echoed by the
# registration config duplicate-key error (A§9.5). Not [limits] keys.
REGISTER_HELPER_SECONDS: Final = 20
REGISTER_ERROR_CHARS: Final = 300

# Characters accepted in a paging cursor from a caller (T-14); longer is refused unread.
# Not a [limits] key.
MAX_CURSOR_CHARS: Final = 256

# Multiple of L-01 up to which a MIME walk scans a message's bytes. Not a [limits] key.
SCAN_FACTOR: Final = 4

# The most a scan stops short of the L-13 deadline, in seconds. Not a [limits] key.
DEADLINE_MARGIN_MAX_SECONDS: Final = 5.0

# How long past L-13 the server still waits for a worker before answering `timeout`. Not a
# [limits] key.
DEADLINE_GRACE_SECONDS: Final = 2.0

# L-34 to L-36. Not [limits] keys: they only bound the resolution of CSS var() in one HTML part
# (T-04, L-13). Past one, a declaration reads as unresolvable and its text is hidden.
# L-34: characters of a custom property's value, a fallback or a resolved value.
MAX_VAR_VALUE_CHARS: Final = 256
# L-35: characters of declaration values scanned for var() in one part.
MAX_VAR_SCAN_CHARS: Final = MIB
# L-36: custom properties tracked in one part (those of inline styles); past it no var() resolves.
MAX_VAR_CUSTOM_PROPERTIES: Final = 4096
# L-46: colours in one backdrop (opaque and translucent together) and blends one layer or element
# computes; past either the backdrop is unknown, so its text is hidden (T-04, L-13). Not a
# [limits] key.
MAX_BACKDROP_COLOURS: Final = 128

# L-41. Not [limits] keys. A folder name longer than the cap, in UTF-8 bytes, is listed cut and
# cannot be opened; the ref ceiling is the encoded `message_ref`, sized so that the longest
# account id, a capped name and two maximum UIDs encode to fewer characters (T-14).
MAX_FOLDER_NAME_BYTES: Final = 1024
MAX_REF_CHARS: Final = 2048
# L-42: bytes `doctor` reads of one client config (a Claude Code or Desktop registration
# file). Not a [limits] key: it only bounds a local read.
DOCTOR_FILE_MAX_BYTES: Final = 32 * MIB
# L-43: bytes `doctor` reads of the Linux-side launcher script of a `wsl.exe` Desktop entry.
# Not a [limits] key.
DOCTOR_SCRIPT_MAX_BYTES: Final = 64 * KIB
# L-45: bytes of the config file `load` and `write` read. Not a [limits] key.
MAX_CONFIG_BYTES: Final = MIB
# L-47: bytes of a `register` helper's stdout; more fails the helper. Not a [limits] key.
REGISTER_STDOUT_BYTES: Final = 4 * MIB
# L-48: bytes of a `register` helper's stderr kept; the rest is dropped. Not a [limits] key.
REGISTER_STDERR_BYTES: Final = 64 * KIB
# L-49: bytes read of `/etc/wsl.conf`. Not a [limits] key.
WSL_CONF_BYTES: Final = 64 * KIB
# L-50: seconds to wait for a timed-out `register` helper to die after the kill. Not a [limits] key.
REGISTER_KILL_WAIT_SECONDS: Final = 5.0
# L-51: seconds `auth set --stdin` waits for the secret to arrive. Not a [limits] key.
AUTH_STDIN_SECONDS: Final = 60.0
# L-52: bytes read of a command-binding file (T-11). Not a [limits] key.
BINDING_MAX_BYTES: Final = 4096
# L-53: characters of the backend class name a probe worker reports. Not a [limits] key.
BACKEND_NAME_CHARS: Final = 200
# L-54: characters of a charset label looked up. Not a [limits] key.
CHARSET_LABEL_CHARS: Final = 64
# L-55: characters of a multipart boundary parsed. Not a [limits] key.
MIME_BOUNDARY_CHARS: Final = 128
# L-56: characters of a Content-Transfer-Encoding value kept. Not a [limits] key.
MIME_ENCODING_CHARS: Final = 32
# L-57: bytes added to the PDF worker's stdout bound for its non-text fields. Not a [limits] key.
PDF_RESULT_OVERHEAD_BYTES: Final = 16 * KIB
# L-58: notes accepted from the PDF worker. Not a [limits] key.
PDF_MAX_NOTES: Final = 16
# L-59: characters of a file-derived value `doctor` echoes before cutting it. Not a [limits] key.
DOCTOR_VALUE_CHARS: Final = 120
# L-60: characters of one `doctor` finding line before it is cut. Not a [limits] key.
DOCTOR_LINE_CHARS: Final = 600

# L-61 to L-92. Not [limits] keys: fixed bounds on one hostile-input walk or a local file walk.
# L-61: loop turns between two looks at the caller's L-13 deadline in the CSS and HTML walks.
CHECK_INTERVAL: Final = 256
# L-62: nesting depth of a CSS math expression; past it the value fails closed.
MAX_MATH_DEPTH: Final = 24
# L-63: characters of an HTML legacy colour attribute (bgcolor, color, text) read; the rest is
# dropped.
COLOUR_TEXT_CHARS: Final = 128
# L-64: characters of a link URL kept; a longer one is dropped.
HTML_URL_CHARS: Final = 1024
# L-65: characters of an image's alt text kept.
HTML_ALT_CHARS: Final = 200
# L-66: characters of an inline style (or SVG presentation value) read; a longer one hides its text.
HTML_STYLE_CHARS: Final = 8192
# L-67: multiple of the body cap that HTML extraction may emit before it stops (blank runs shrink
# later, so a worst case keeps one character in this many).
HTML_BUDGET_FACTOR: Final = 3
# L-68: parameters of one header value kept; the rest are dropped.
MAX_PARAMETER_PAIRS: Final = 64
# L-69: digits of an RFC 2231 parameter continuation index.
PARAM_INDEX_DIGITS: Final = 6
# L-70, L-71, L-72: page-tree bounds given to the PDF reader: nodes as a multiple of the page
# ceiling, page-dictionary entries copied in all while flattening the tree (a multiple of the L-70
# bound, one shared counter), and nesting depth.
PAGE_TREE_FACTOR: Final = 20
PAGE_ENTRY_FACTOR: Final = 16
PAGE_TREE_DEPTH: Final = 32
# L-73: attempts to claim an auth marker generation.
CLAIM_ROUNDS: Final = 16
# L-74: auth marker generations read stay below this (the highest valid one is 10^12 - 1). A
# marker at or above it makes the account's markers untrusted, so the attempt is refused (blocked)
# and no login is sent. A claim that reaches it is paused (fails closed) (T-16).
MAX_GENERATION: Final = 10**12
# L-75: symlink hops `doctor` follows when resolving a path.
MAX_LINK_HOPS: Final = 16
# L-76: seconds between looks at the deadline while waiting for the per-account lock.
BUSY_SLICE_SECONDS: Final = 0.25
# L-77: message ids per search when walking a thread.
IDS_PER_SEARCH: Final = 3
# L-78: numbered backup names tried before `register` gives up.
BACKUP_ATTEMPTS: Final = 1000
# L-79: codepoints a text cut is backed off to keep a combining sequence whole.
MAX_BACKOFF: Final = 32
# L-80: characters the longest literal run of a wildcard alias pattern needs to serve as a
# prefilter; a shorter one is not used.
MIN_PREFILTER_CHARS: Final = 3
# L-81: characters of a MIME type or subtype token parsed.
MIME_TOKEN_CHARS: Final = 64
# L-82: digits accepted in an announced literal length.
MAX_ANNOUNCED_DIGITS: Final = 10
# L-83: latest timestamp, in seconds since the epoch, accepted in an auth marker (the year 3000).
MAX_STAMP: Final = 32_503_680_000.0
# L-84: digits accepted in a PDF worker numeric argument.
PDF_ARG_DIGITS: Final = 12
# L-85: distinct runs of reopened formatting elements an HTML walk follows; past it all that follows
# is hidden.
MAX_REOPENED: Final = 4
# L-86: formatting elements in one run of reopened ones; a longer run is read as one that hides.
MAX_REOPEN_RUN: Final = 16
# L-87: classifications of reopened elements allowed per element of the page; past the allowance
# all that follows is hidden.
REOPEN_WORK: Final = 6
# L-88: classifications of reopened elements allowed on top of L-87, for a page of few elements.
REOPEN_BASE: Final = 1000
# L-89: entries in the per-process code-point class table of the envelope escape; past it the table
# is emptied and refilled on demand.
ENVELOPE_CLASS_ENTRIES: Final = 131_072
# L-90: `Received` fields the alias resolver reads, newest first; older ones are dropped. The
# topmost one is always read, so the trust decision never depends on the rest.
MAX_RECEIVED: Final = 64
# L-91: backups of one client config `register` keeps; the oldest beyond it are removed.
BACKUPS_KEPT: Final = 3
# L-92: distinct size conditions of one colour scheme read in `@media` blocks, which are
# read as one reading per viewport region; a block past it hides what its selector matches.
MAX_SIZED_CONDITIONS: Final = 4
# L-93: selectors one colour-scheme reading keeps resolved at once; the cache is emptied when it
# reaches this, so a selector is resolved again, never read wrongly.
MAX_RESOLVED_SELECTORS: Final = 1024
# L-105: blocks and pieces one style sheet or style attribute may have for the judge of cleaned
# characters; past it the whole part is withheld.
MAX_JUDGED_PIECES: Final = 65_536

# L-94 to L-103: the write tools. Not [limits] keys; L-94's config key is
# `accounts.<id>.write.max_messages`, lowered or kept, never raised past the ceiling.
WRITE_MAX_MESSAGES_DEFAULT: Final = 25
WRITE_MAX_MESSAGES_CEILING: Final = 100
# L-95: lifetime of a proposal, in seconds.
PROPOSAL_LIFETIME_SECONDS: Final = 300
# L-95 too: a wall clock set back further than this ends a proposal.
PROPOSAL_SET_BACK_SECONDS: Final = 60
# L-96: proposals per minute, per server process.
MAX_PROPOSALS_PER_MINUTE: Final = 10
# L-97: open proposals per server process.
MAX_OPEN_PROPOSALS: Final = 20
# L-98: bytes of one proposal or decision file.
MAX_PROPOSAL_FILE_BYTES: Final = 512 * 1024
# L-99: characters of a subject or sender in a preview.
MAX_PREVIEW_FIELD_CHARS: Final = 120
# L-100: levels of one `create_folder` path.
MAX_CREATE_FOLDER_LEVELS: Final = 10
# L-101: bytes of one audit file.
MAX_AUDIT_FILE_BYTES: Final = 1024 * 1024
# L-102: bytes of the audit files of one kind.
MAX_AUDIT_KIND_BYTES: Final = 16 * 1024 * 1024
# L-103: quiet time of the terminal before the question of `approve`, in seconds.
APPROVE_QUIET_SECONDS: Final = 0.5
# L-104: folders one approved rename may affect. Config key
# `accounts.<id>.write.max_rename_folders`, lowered or kept, never raised past the ceiling.
WRITE_MAX_RENAME_FOLDERS_DEFAULT: Final = 25
WRITE_MAX_RENAME_FOLDERS_CEILING: Final = 100

# L-33 is the one row that is a floor: config may raise it, never lower it (lowering it would
# weaken T-16). ``FLOOR_BOUND`` only keeps a stamp comparison sane.
FLOORS: Final[Mapping[str, int]] = MappingProxyType({"auth_pause_seconds": 300})
FLOOR_BOUND: Final = 86_400

CEILINGS: Final[Mapping[str, int]] = MappingProxyType(
    {
        "max_message_bytes": 25 * MIB,
        "max_part_bytes": 2 * MIB,
        "max_body_chars": 100_000,
        "max_header_value_chars": 8_192,
        "max_header_bytes": 256 * KIB,
        "max_mime_depth": 16,
        "max_mime_parts": 256,
        "max_attachment_bytes": 10 * MIB,
        "max_pdf_pages": 50,
        "pdf_worker_seconds": 20,
        "pdf_worker_memory_bytes": 512 * MIB,
        "pdf_stream_bytes": 32 * MIB,
        "imap_connect_seconds": 15,
        "imap_read_seconds": 30,
        "tool_deadline_seconds": 90,
        "credential_command_seconds": 10,
        "max_page_size": 200,
        "max_candidates": 10_000,
        "max_thread_messages": 100,
        "max_alias_period_days": 365,
        "max_alias_scan": 5_000,
        "max_attachments_listed": 100,
        "max_response_bytes": MIB,
        "max_line_bytes": MIB,
        "max_folders": 1_000,
        "credential_command_output_bytes": 4 * KIB,
        "max_query_chars": 256,
        "max_criteria": 16,
        "fetch_batch_size": 200,
        "max_command_response_bytes": 27 * MIB,
        "max_response_line_bytes": 5 * MIB // 2,
        "keyring_probe_seconds": 10,
        "credential_stderr_bytes": 16 * KIB,
        "credential_status_bytes": 16 * KIB,
        "max_header_values": 16,
        "max_header_addresses": 64,
        "max_thread_ids": 64,
        "idle_timeout_seconds": 900,
    }
)

DEFAULT_PAGE_SIZE: Final = 25
DEFAULT_ALIAS_PERIOD_DAYS: Final = 30


def violation(key: str, value: int) -> str | None:
    """Return why ``value`` is not allowed for ``key``, or ``None``."""
    ceiling = CEILINGS[key]
    if not 1 <= value <= ceiling:
        return f"{key} must be between 1 and {ceiling}"
    return None


def floor_violation(key: str, value: int) -> str | None:
    """Return why ``value`` is not allowed for the floor row ``key``, or ``None``."""
    floor = FLOORS[key]
    if not floor <= value <= FLOOR_BOUND:
        return f"{key} must be between {floor} and {FLOOR_BOUND} (it may only be raised)"
    return None


class Limits(BaseModel):
    """Effective limits: a field defaults to its ceiling and may only be lowered, except floors."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    max_message_bytes: int = CEILINGS["max_message_bytes"]
    max_part_bytes: int = CEILINGS["max_part_bytes"]
    max_body_chars: int = CEILINGS["max_body_chars"]
    max_header_value_chars: int = CEILINGS["max_header_value_chars"]
    max_header_bytes: int = CEILINGS["max_header_bytes"]
    max_mime_depth: int = CEILINGS["max_mime_depth"]
    max_mime_parts: int = CEILINGS["max_mime_parts"]
    max_attachment_bytes: int = CEILINGS["max_attachment_bytes"]
    max_pdf_pages: int = CEILINGS["max_pdf_pages"]
    pdf_worker_seconds: int = CEILINGS["pdf_worker_seconds"]
    pdf_worker_memory_bytes: int = CEILINGS["pdf_worker_memory_bytes"]
    pdf_stream_bytes: int = CEILINGS["pdf_stream_bytes"]
    imap_connect_seconds: int = CEILINGS["imap_connect_seconds"]
    imap_read_seconds: int = CEILINGS["imap_read_seconds"]
    tool_deadline_seconds: int = CEILINGS["tool_deadline_seconds"]
    credential_command_seconds: int = CEILINGS["credential_command_seconds"]
    max_page_size: int = CEILINGS["max_page_size"]
    max_candidates: int = CEILINGS["max_candidates"]
    max_thread_messages: int = CEILINGS["max_thread_messages"]
    max_alias_period_days: int = CEILINGS["max_alias_period_days"]
    max_alias_scan: int = CEILINGS["max_alias_scan"]
    max_attachments_listed: int = CEILINGS["max_attachments_listed"]
    max_response_bytes: int = CEILINGS["max_response_bytes"]
    max_line_bytes: int = CEILINGS["max_line_bytes"]
    max_folders: int = CEILINGS["max_folders"]
    credential_command_output_bytes: int = CEILINGS["credential_command_output_bytes"]
    max_query_chars: int = CEILINGS["max_query_chars"]
    max_criteria: int = CEILINGS["max_criteria"]
    fetch_batch_size: int = CEILINGS["fetch_batch_size"]
    max_command_response_bytes: int = CEILINGS["max_command_response_bytes"]
    max_response_line_bytes: int = CEILINGS["max_response_line_bytes"]
    keyring_probe_seconds: int = CEILINGS["keyring_probe_seconds"]
    credential_stderr_bytes: int = CEILINGS["credential_stderr_bytes"]
    credential_status_bytes: int = CEILINGS["credential_status_bytes"]
    max_header_values: int = CEILINGS["max_header_values"]
    max_header_addresses: int = CEILINGS["max_header_addresses"]
    max_thread_ids: int = CEILINGS["max_thread_ids"]
    idle_timeout_seconds: int = CEILINGS["idle_timeout_seconds"]
    auth_pause_seconds: int = FLOORS["auth_pause_seconds"]

    @model_validator(mode="after")
    def _within_ceilings(self) -> Self:
        for key in CEILINGS:
            problem = violation(key, getattr(self, key))
            if problem:
                raise ValueError(problem)
        for key in FLOORS:
            problem = floor_violation(key, getattr(self, key))
            if problem:
                raise ValueError(problem)
        if self.max_response_line_bytes < self.max_line_bytes + FETCH_LINE_ALLOWANCE_BYTES:
            raise ValueError(
                "max_response_line_bytes must hold one line and one fetched message's lines "
                "(max_line_bytes plus the per-message allowance)"
            )
        return self

    @property
    def default_page_size(self) -> int:
        return min(DEFAULT_PAGE_SIZE, self.max_page_size)

    @property
    def default_alias_period_days(self) -> int:
        return min(DEFAULT_ALIAS_PERIOD_DAYS, self.max_alias_period_days)


def merge(overrides: Mapping[str, int | None]) -> Limits:
    """Apply ``[limits]`` overrides (``None`` is unset); a value above its ceiling is an error."""
    return Limits.model_validate({k: v for k, v in overrides.items() if v is not None})
