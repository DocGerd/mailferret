"""Whether this build's PDF worker refuses every PDF for lack of room under its cap (T-06)."""

from __future__ import annotations

import functools

from mailferret.content.pdf_host import PdfText, extract_pdf
from tests.fixtures import generators

REFUSAL: list[tuple[str, str | None]] = [("memory_cap_unavailable", None), ("unsupported", None)]


def is_refusal(result: PdfText) -> bool:
    return result.text is None and sorted((n.kind, n.limit or "") for n in result.notes) == [
        (kind, limit or "") for kind, limit in REFUSAL
    ]


@functools.cache
def pdf_refused_here() -> bool:
    """Measured by one run of the real worker; any other failure is not a refusal."""
    return is_refusal(extract_pdf(generators.plain_pdf()))
