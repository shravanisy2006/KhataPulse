"""Safe CSV export (neutralises spreadsheet formula injection)."""

from __future__ import annotations

import pandas as pd

_DANGEROUS_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def neutralise_cell(value: object) -> object:
    """Prefix text that a spreadsheet would run as a formula with an apostrophe."""
    if isinstance(value, str) and value.startswith(_DANGEROUS_PREFIXES):
        return "'" + value
    return value


def to_safe_csv(frame: pd.DataFrame) -> bytes:
    """CSV bytes (UTF-8 with BOM so Excel shows ₹ and Devanagari correctly)."""
    safe = frame.copy()
    for column in safe.columns:
        if not pd.api.types.is_numeric_dtype(safe[column]):
            safe[column] = safe[column].map(neutralise_cell)
    return safe.to_csv(index=False).encode("utf-8-sig")


def try_safe_csv(frame: pd.DataFrame) -> bytes | None:
    """`to_safe_csv`, or None if the table cannot be exported (caller shows a message)."""
    try:
        return to_safe_csv(frame)
    except (ValueError, TypeError, UnicodeEncodeError):
        return None
