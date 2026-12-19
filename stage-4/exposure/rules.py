"""The arithmetic of spec §3 (ranges), §9 (fix-by days) and §11 (weights), shared by the fleet
as it is now and as it was."""
from __future__ import annotations

# Spec §9: (severity floor, days to fix).
FIX_DAYS = ((90, 7), (70, 30), (40, 90), (0, 180))
EXPLOITED_FACTOR = 10  # spec §11
OVERDUE_FACTOR = 5  # spec §11


def in_ranges(key: tuple, ranges) -> bool:
    """Whether the version with `key` is inside any range: introduced <= it < fixed. A bound
    is None or has the `key` of its version."""
    for introduced, fixed in ranges:
        if (introduced is None or key >= introduced.key) and (fixed is None or key < fixed.key):
            return True
    return False


def days_to_fix(severity: int) -> int:
    return next(days for floor, days in FIX_DAYS if severity >= floor)


def fix_by_day(opened_day: int, severity: int) -> int:
    return opened_day + days_to_fix(severity)


def weight(criticality: int, severity: int, exploited_day: int | None, day: int,
           fix_by: int) -> int:
    """An open exposure's weight on `day` (spec §11)."""
    value = criticality * severity
    if exploited_day is not None and exploited_day <= day:
        value *= EXPLOITED_FACTOR
    if day > fix_by:
        value *= OVERDUE_FACTOR
    return value
