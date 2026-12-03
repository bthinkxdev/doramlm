"""
Pair counting rules, free of any database access so they can be tested alone and reused by the
data migration that counts members who were activated before pairs existed.

A member's *row n* is the placement positions exactly n levels below them. Someone activated in a
row counts on the side of the member that they sit under. In one row, one person on the left and one
on the right make a pair, so the pairs of a row are the smaller of the two counts.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from typing import Iterable, Mapping


def week_start(day: date) -> date:
    """The Monday of ``day``'s week."""
    return day - timedelta(days=day.weekday())


def next_monday(day: date) -> date:
    """The first Monday after ``day``."""
    return day + timedelta(days=7 - day.weekday())


def row_counts(active_paths: Iterable[str], owner_by_path: Mapping[str, int]) -> dict[tuple[int, int], list[int]]:
    """
    ``{(member id, row): [left, right]}`` for every ancestor of every activated position.

    ``active_paths`` are placement paths ("" for the root, then one L or R per level) of activated
    members; ``owner_by_path`` maps each path to the member standing there.
    """
    counts: dict[tuple[int, int], list[int]] = defaultdict(lambda: [0, 0])
    for path in active_paths:
        depth = len(path)
        for ancestor_depth in range(depth):
            owner = owner_by_path[path[:ancestor_depth]]
            counts[(owner, depth - ancestor_depth)][0 if path[ancestor_depth] == "L" else 1] += 1
    return dict(counts)


def total_pairs(counts: Iterable[list[int]]) -> int:
    return sum(min(left, right) for left, right in counts)
