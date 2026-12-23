"""PDF text extraction worker: ``python -I -m mailferret.content.pdf_worker`` (T-06, A§10 item 10).

Reads one PDF from stdin and writes one JSON result to stdout. It runs under the host's wall
time and, per OS, a memory limit; on POSIX it applies ``RLIMIT_AS`` to itself before ``pypdf``
is imported. Where that limit is not enforced (macOS, free-threaded builds) every result carries
a ``memory_cap_unavailable`` note. Where the limit leaves no room to load ``pypdf``, the PDF is
refused: no text, with ``unsupported`` and ``memory_cap_unavailable`` notes, and the limit is
neither raised nor skipped. Notes carry fixed kinds and L-table IDs only, never pypdf or PDF text.
"""

from __future__ import annotations

import dataclasses
import io
import json
import sys
import sysconfig
import typing
from collections.abc import Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Final, Literal

from mailferret.content.truncate import truncate_chars
from mailferret.limits import (
    CEILINGS,
    PAGE_ENTRY_FACTOR,
    PAGE_TREE_DEPTH,
    PAGE_TREE_FACTOR,
    PDF_ARG_DIGITS,
)

if TYPE_CHECKING:
    from pypdf import Configuration

RESULT_VERSION: Final = 1
_OPTIONS: Final = ("pages", "chars", "stream-bytes", "memory", "input-bytes")


def free_threaded_build() -> bool:
    """Whether this is a free-threaded build, whatever the runtime GIL state."""
    return bool(sysconfig.get_config_var("Py_GIL_DISABLED"))


def cap_unenforced_here() -> bool:
    """Whether this platform and build cannot enforce the worker's own memory cap."""
    return sys.platform == "darwin" or (sys.platform != "win32" and free_threaded_build())


def apply_memory_limit(memory_bytes: int) -> bool:
    """Cap the address space of this process; whether the cap is enforced.

    ``False`` if the OS did not take the limit, and on free-threaded builds: their allocator
    reserves address space at start-up and serves allocations from it without creating a new
    mapping, so the limit is not reached. It is still set, as it bounds what exceeds that
    reservation. Windows is capped by the host's job object.
    """
    if sys.platform == "win32":
        return False
    import resource

    try:
        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        soft = memory_bytes if hard == resource.RLIM_INFINITY else min(memory_bytes, hard)
        resource.setrlimit(resource.RLIMIT_AS, (soft, hard))
    except (ValueError, OSError):
        return False
    return not free_threaded_build()


# Fields that are neither an integer bound nor a program path, by name and exact type.
_BENIGN: Final[Mapping[str, Any]] = {
    "page_merge_box": Literal["cropbox", "trimbox"],
    "disable_legacy_handling": bool,
}


class UnclassifiedConfigurationError(Exception):
    """A ``Configuration`` field this worker does not know how to bound; the worker fails closed."""


def _is_program(hint: Any) -> bool:
    args = typing.get_args(hint)
    return str in args and type(None) in args


def _classify(configuration: Any) -> Iterator[tuple[str, str]]:
    """Each field with its kind (``int``, ``program`` or ``benign``); any other one raises."""
    hints = typing.get_type_hints(type(configuration))
    for field in dataclasses.fields(configuration):
        hint = hints[field.name]
        if hint is int:
            yield field.name, "int"
        elif _is_program(hint):
            yield field.name, "program"
        elif field.name in _BENIGN and hint == _BENIGN[field.name]:
            yield field.name, "benign"
        else:
            raise UnclassifiedConfigurationError(field.name)


def hardened_overrides(configuration: Configuration, *, stream_bytes: int) -> dict[str, Any]:
    """The ``Configuration`` fields to change, found at runtime so a new field is covered.

    The page-tree bounds derive from the L-09 ceiling, not the user's lowered value, so a lowered
    ``max_pdf_pages`` still reads an ordinary document's first pages. A field of an unknown kind
    raises :class:`UnclassifiedConfigurationError`.
    """
    out: dict[str, Any] = {}
    for name, kind in _classify(configuration):
        if kind == "int" and getattr(configuration, name) > stream_bytes:
            out[name] = stream_bytes
        elif kind == "program":
            out[name] = None
    tree = PAGE_TREE_FACTOR * CEILINGS["max_pdf_pages"]
    out["page_tree_maximum_entries"] = min(configuration.page_tree_maximum_entries, tree)
    out["page_tree_maximum_page_entries"] = min(
        configuration.page_tree_maximum_page_entries, tree * PAGE_ENTRY_FACTOR
    )
    out["page_tree_maximum_depth"] = min(configuration.page_tree_maximum_depth, PAGE_TREE_DEPTH)
    return out


def hardening_gaps(configuration: Configuration, *, stream_bytes: int) -> list[str]:
    """Names of fields still above ``stream_bytes`` (integers) or naming a program.

    A field of an unknown kind raises :class:`UnclassifiedConfigurationError`.
    """
    gaps: list[str] = []
    for name, kind in _classify(configuration):
        value = getattr(configuration, name)
        if (kind == "int" and value > stream_bytes) or (kind == "program" and value is not None):
            gaps.append(name)
    return gaps


@dataclasses.dataclass(frozen=True, slots=True)
class WorkerLimits:
    pages: int
    chars: int
    stream_bytes: int
    memory: int
    input_bytes: int


class _Result:
    def __init__(self) -> None:
        self.text = ""
        self.truncated = False
        self.notes: list[tuple[str, str | None]] = []

    def note(self, kind: str, limit: str | None = None) -> None:
        if (kind, limit) not in self.notes:
            self.notes.append((kind, limit))

    def failed(self, kind: str, limit: str | None = None) -> None:
        self.text = ""
        self.truncated = False
        self.note(kind, limit)

    def encode(self) -> bytes:
        text = self.text.encode("utf-8", "replace").decode("utf-8")
        body = {
            "v": RESULT_VERSION,
            "text": text,
            "truncated": self.truncated,
            "notes": [list(n) for n in self.notes],
        }
        return json.dumps(body, ensure_ascii=False).encode("utf-8", "replace")


def _pages(reader: Any, limits: WorkerLimits, out: _Result) -> Iterator[str]:
    from pypdf.errors import LimitReachedError

    pages = reader.pages
    try:
        count = len(pages)
    except MemoryError:
        raise
    except LimitReachedError:
        out.note("limit_exceeded", "L-09")
        return
    except Exception:  # structural fault
        out.note("malformed")
        return
    for index in range(min(count, limits.pages)):
        try:
            page = pages[index]
        except MemoryError:
            raise
        except LimitReachedError:
            out.note("limit_exceeded", "L-09")
            return
        except Exception:  # structural fault: the rest of the tree is not trustworthy
            out.note("malformed")
            return
        try:
            yield page.extract_text()
        except MemoryError:
            raise
        except LimitReachedError:
            out.note("limit_exceeded", "L-10")
        except Exception:  # per-page fault isolation
            out.note("part_failed")
    if count > limits.pages:
        out.truncated = True
        out.note("limit_exceeded", "L-09")


def _collect(data: bytes, limits: WorkerLimits, out: _Result) -> None:
    from pypdf import PdfReader, get_configuration

    if hardening_gaps(get_configuration(), stream_bytes=limits.stream_bytes):
        raise RuntimeError("configuration not applied")
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        out.failed("unsupported")
        return
    chunks: list[str] = []
    size = 0
    for text in _pages(reader, limits, out):
        chunks.append(text)
        size += len(text)
        if size > limits.chars:
            break
    capped = truncate_chars("\n\n".join(chunks), limits.chars)
    out.text = capped.text
    if capped.truncated:
        out.truncated = True
        out.note("limit_exceeded", "L-03")


def extract(data: bytes, limits: WorkerLimits, *, memory_capped: bool = True) -> bytes:
    """Parse ``data`` with the hardened configuration applied in this thread; return the JSON."""
    from pypdf import Configuration, apply_configuration
    from pypdf.errors import LimitReachedError, PyPdfError

    out = _Result()
    if not memory_capped:
        out.note("memory_cap_unavailable")
    try:
        overrides = hardened_overrides(Configuration(), stream_bytes=limits.stream_bytes)
        with apply_configuration(**overrides):
            _collect(data, limits, out)
    except (MemoryError, LimitReachedError):
        out.failed("limit_exceeded", "L-10")
    except (RecursionError, PyPdfError):
        out.failed("malformed")
    except Exception:  # anything else costs this attachment a note
        out.failed("part_failed")
    return out.encode()


def parse_arguments(argv: Sequence[str]) -> WorkerLimits | None:
    if len(argv) != 2 * len(_OPTIONS):
        return None
    values: dict[str, int] = {}
    for name, flag, raw in zip(_OPTIONS, argv[0::2], argv[1::2], strict=True):
        if flag != f"--{name}" or not raw.isdecimal() or len(raw) > PDF_ARG_DIGITS or int(raw) < 1:
            return None
        values[name] = int(raw)
    return WorkerLimits(
        values["pages"],
        values["chars"],
        values["stream-bytes"],
        values["memory"],
        values["input-bytes"],
    )


def _pypdf_imports() -> bool:
    try:
        import pypdf  # noqa: F401
    except Exception:  # why is measured, never read from the error
        return False
    return True


def room_under_cap_missing() -> bool:
    """Whether the address space limit leaves no room to map a compiled module.

    Probed by loading ``lxml.etree``: always a shared object, not loaded at start-up. A bare
    ``mmap`` is not among the modules ``content/`` may import (A§1).
    """
    if sys.platform == "win32":
        return False
    try:
        import lxml.etree  # noqa: F401
    except ModuleNotFoundError:
        return False
    except (ImportError, MemoryError, OSError):
        return True
    return False


def _import_failure() -> bytes:
    result = _Result()
    if room_under_cap_missing():
        result.failed("unsupported")
        result.note("memory_cap_unavailable")
    else:
        result.failed("part_failed")
    return result.encode()


def _reply(payload: bytes) -> int:
    sys.stdout.buffer.write(payload)
    sys.stdout.buffer.flush()
    return 0


def main(argv: Sequence[str]) -> int:
    limits = parse_arguments(argv)
    if limits is None:
        return 2
    capped = apply_memory_limit(limits.memory) or sys.platform == "win32"  # Windows: host job
    if not _pypdf_imports():
        return _reply(_import_failure())  # before stdin: no PDF is read, whatever it is
    try:
        data = sys.stdin.buffer.read(limits.input_bytes + 1)
    except OSError:
        return 3
    if len(data) > limits.input_bytes:
        result = _Result()
        result.failed("limit_exceeded", "L-08")
        payload = result.encode()
    else:
        payload = extract(data, limits, memory_capped=capped)
    return _reply(payload)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
