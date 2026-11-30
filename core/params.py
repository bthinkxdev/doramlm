"""Parse untrusted request parameters without raising."""

from __future__ import annotations


def to_int(value, default: int = 0) -> int:
    """A positive 32-bit integer, or ``default``."""
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return number if 0 <= number <= 2_147_483_647 else default
