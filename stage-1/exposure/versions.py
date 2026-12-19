"""Versions, version ranges and names (spec §3)."""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right

Version = tuple[int, int, int]
Range = tuple["Version | None", "Version | None"]  # (introduced, fixed)

# [0-9] rather than \d, and fullmatch rather than $, so that other digits and a
# trailing newline are refused.
_PART = r"(0|[1-9][0-9]{0,8})"
_VERSION = re.compile(rf"{_PART}\.{_PART}\.{_PART}")
_PACKAGE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


def parse_version(text: object) -> Version | None:
    """The version `text` spells, or None when it is not one."""
    found = _VERSION.fullmatch(text) if isinstance(text, str) else None
    if found is None:
        return None
    major, minor, patch = found.groups()
    return int(major), int(minor), int(patch)


def format_version(version: Version) -> str:
    """The only spelling of `version` (no leading zeros are allowed)."""
    return "%d.%d.%d" % version


def is_package_name(text: object) -> bool:
    return isinstance(text, str) and _PACKAGE.fullmatch(text) is not None


def is_id(text: object) -> bool:
    return isinstance(text, str) and _ID.fullmatch(text) is not None


def in_ranges(version: Version, ranges: tuple[Range, ...]) -> bool:
    """Whether `version` is inside any range: introduced <= version < fixed."""
    for introduced, fixed in ranges:
        if (introduced is None or version >= introduced) and (fixed is None or version < fixed):
            return True
    return False


def first_outside(releases: list[Version], running: Version,
                  ranges: tuple[Range, ...]) -> Version | None:
    """The oldest of the sorted `releases` that is newer than `running` and outside every
    range, or None. Skips a whole range at a time, so long histories stay cheap."""
    at = bisect_right(releases, running)
    while at < len(releases):
        candidate = releases[at]
        for introduced, fixed in ranges:
            if (introduced is None or candidate >= introduced) and \
                    (fixed is None or candidate < fixed):
                if fixed is None:
                    return None
                at = bisect_left(releases, fixed, at)
                break
        else:
            return candidate
    return None
