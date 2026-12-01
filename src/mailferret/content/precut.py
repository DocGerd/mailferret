"""The cut and transfer decoding every text part goes through before its text is read (L-02)."""

from __future__ import annotations

from dataclasses import dataclass

from mailferret.content.mime import PartInfo, decode_transfer
from mailferret.limits import Limits


@dataclass(frozen=True, slots=True)
class PreCut:
    """``raw`` is the transfer-decoded part, or the cut input if its encoding is unknown.

    ``cut``: the input exceeded ``max_part_bytes`` (L-02). ``incomplete``: ``cut`` or a partial
    fetch. ``undecodable``: the transfer encoding is not one this package decodes.
    """

    raw: bytes
    cut: bool
    incomplete: bool
    undecodable: bool


def precut(part: PartInfo, data: bytes, limits: Limits, *, partial: bool = False) -> PreCut:
    cut = len(data) > limits.max_part_bytes
    incomplete = partial or cut
    data = data[: limits.max_part_bytes]
    raw = decode_transfer(data, part.encoding, partial=incomplete)
    if raw is None:
        return PreCut(data, cut, incomplete, True)
    return PreCut(raw, cut, incomplete, False)
