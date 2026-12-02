"""
Exact money helpers.

Authoritative ledger amounts are integer paise. The commerce tables keep their existing
``Decimal(12, 2)`` rupee columns; conversion between the two happens only here.
"""

from __future__ import annotations

from decimal import Decimal

BPS_DENOMINATOR = 10_000


# Upper bounds for values typed into forms, far above real use and safely inside the database.
MONEY_DIGITS = 14  # rupees with two decimals, up to 999,999,999,999.99
MAX_UNITS = 1_000_000_000  # points and tokens


def to_paise(rupees: Decimal) -> int:
    """Convert a rupee amount to paise, refusing sub-paisa precision instead of rounding it."""
    if isinstance(rupees, float):
        raise TypeError("Money must never be a float.")
    scaled = Decimal(rupees) * 100
    if scaled != scaled.to_integral_value():
        raise ValueError(f"Amount {rupees} has sub-paisa precision.")
    return int(scaled)


def from_paise(paise: int) -> Decimal:
    return (Decimal(int(paise)) / 100).quantize(Decimal("0.01"))


def apply_bps(amount_paise: int, rate_bps: int) -> int:
    """``rate_bps`` of an amount, rounded down so payouts never exceed the configured share."""
    if amount_paise < 0 or rate_bps < 0:
        raise ValueError("Amount and rate must not be negative.")
    return amount_paise * rate_bps // BPS_DENOMINATOR


def prorate(total: int, part: int, whole: int) -> int:
    """``total * part / whole`` in integer units, rounded down and capped at ``total``."""
    if whole <= 0 or part <= 0 or total <= 0:
        return 0
    if part >= whole:
        return total
    return total * part // whole


def format_inr(paise: int) -> str:
    """Format paise with Indian digit grouping, e.g. ``₹1,23,456.78``."""
    sign = "-" if paise < 0 else ""
    rupees, remainder = divmod(abs(int(paise)), 100)
    digits = str(rupees)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            groups.append(head[-2:])
            head = head[:-2]
        if head:
            groups.append(head)
        digits = ",".join(reversed(groups)) + "," + tail
    return f"{sign}₹{digits}.{remainder:02d}"
