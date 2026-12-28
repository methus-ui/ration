"""Ration-card number extraction from pasted text / uploaded files."""

from __future__ import annotations

import re


def parse_rc_numbers(raw: str) -> list[str]:
    """Extract RC numbers (digit runs) from any pasted text.

    Keeps leading zeros, de-duplicates, preserves order. Accepts one
    number per line, comma/space separated values, or a whole CSV dump.
    """
    if not raw:
        return []
    tokens = re.findall(r"\d{8,}", raw)
    seen: dict[str, None] = {}
    for tok in tokens:
        seen.setdefault(tok, None)
    return list(seen)
