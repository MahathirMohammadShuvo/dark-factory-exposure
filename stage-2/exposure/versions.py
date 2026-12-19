"""Versions, version ranges and names (spec §3, and "Ecosystems" and "Versions" of stage 2).

`order(ecosystem, text)` is how every version is read: it returns a key that sorts in that
ecosystem's order, and two texts are the same version when their keys are equal. The range
functions at the end work on such keys.
"""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from functools import lru_cache

from .core import ApiError

Version = tuple[int, int, int]
Range = tuple["Version | None", "Version | None"]  # (introduced, fixed)

# [0-9] rather than \d, and fullmatch rather than $, so that other digits and a
# trailing newline are refused.
_PART = r"(0|[1-9][0-9]{0,8})"
_VERSION = re.compile(rf"{_PART}\.{_PART}\.{_PART}")
_PACKAGE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")

# A replay reads the same few thousand names and versions hundreds of thousands of times, so
# the answers are kept. Only strings no longer than a valid one reach a cache: other JSON
# values may be unhashable, and a long refused string must not be held on to.
_LONGEST_VERSION = 29  # three numbers of 9 digits and two dots
_LONGEST_PACKAGE = 64
_CACHED = 1 << 14


def parse_version(text: object) -> Version | None:
    """The version `text` spells, or None when it is not one."""
    if isinstance(text, str) and len(text) <= _LONGEST_VERSION:
        return _read_version(text)
    return None


@lru_cache(maxsize=_CACHED)
def _read_version(text: str) -> Version | None:
    found = _VERSION.fullmatch(text)
    if found is None:
        return None
    major, minor, patch = found.groups()
    return int(major), int(minor), int(patch)


@lru_cache(maxsize=_CACHED)
def format_version(version: Version) -> str:
    """The only spelling of `version` (no leading zeros are allowed)."""
    return "%d.%d.%d" % version


# ---- ecosystem versions (stage 2) --------------------------------------------------------

ECOSYSTEMS = ("plain", "wren", "heron", "crane")
MOST_TEXT = 64          # a longer version text is refused
Key = tuple             # what `order` returns; only keys of one ecosystem compare

# A number: at most 9 digits and no leading zero.
_NUM = r"(?:0|[1-9][0-9]{0,8})"
_IDENTIFIERS = r"[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*"

_WREN = re.compile(rf"({_NUM})\.({_NUM})\.({_NUM})(?:-({_IDENTIFIERS}))?(?:\+{_IDENTIFIERS})?")
_NUMBER = re.compile(_NUM)
_HERON = re.compile(rf"(?:({_NUM})!)?({_NUM}(?:\.{_NUM}){{0,4}})"
                    rf"(?:(a|b|rc)({_NUM})|\.(post|dev)({_NUM}))?")
_CRANE = re.compile(rf"(?:({_NUM}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
_CRANE_RUNS = re.compile(r"([^0-9]*)([0-9]*)")

_HERON_RELEASE = 5                                        # at most five numbers
_HERON_SUFFIX = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}
# crane's order of characters: "~", then the end of a run, then letters, ".", "+".
_CRANE_TILDE, _CRANE_END, _CRANE_DOT, _CRANE_PLUS = 0, 1, 200, 201


def _plain_key(text: str) -> Key | None:
    return _read_version(text)


def _wren_key(text: str) -> Key | None:
    found = _WREN.fullmatch(text)
    if found is None:
        return None
    major, minor, patch, pre = found.groups()
    release = (int(major), int(minor), int(patch))
    if pre is None:
        return release + (1, ())          # newer than every pre-release of the same numbers
    identifiers = []
    for identifier in pre.split("."):
        if identifier.isdigit():
            if _NUMBER.fullmatch(identifier) is None:
                return None
            identifiers.append((1, int(identifier)))      # newer than an alphanumeric one
        else:
            identifiers.append((0, identifier))
    return release + (0, tuple(identifiers))  # a tuple is older than any it is a prefix of


def _heron_key(text: str) -> Key | None:
    found = _HERON.fullmatch(text)
    if found is None:
        return None
    epoch, release, kind, number, other, other_number = found.groups()
    parts = [int(part) for part in release.split(".")]
    parts += [0] * (_HERON_RELEASE - len(parts))          # the shorter is followed by zeros
    return (int(epoch or 0), tuple(parts), _HERON_SUFFIX[kind or other],
            int(number or other_number or 0))


def _crane_character(character: str) -> int:
    if character == "~":
        return _CRANE_TILDE
    if character == ".":
        return _CRANE_DOT
    if character == "+":
        return _CRANE_PLUS
    return 2 + ord(character)                             # a letter


def _crane_part(part: str) -> Key | None:
    """An upstream part or revision as its runs: (non-digit run, digit run) pairs."""
    pairs = []
    for characters, digits in _CRANE_RUNS.findall(part):
        if not characters and not digits:
            continue
        if len(digits) > 9:
            return None
        run = tuple(map(_crane_character, characters)) + (_CRANE_END,)
        pairs.append((run, int(digits or 0)))
    # A part that has ended goes on as empty runs. One such pair is enough to compare with
    # whatever the longer part has next, as a later pair never has an empty non-digit run.
    pairs.append(((_CRANE_END,), 0))
    return tuple(pairs)


def _crane_key(text: str) -> Key | None:
    found = _CRANE.fullmatch(text)
    if found is None:
        return None
    epoch, upstream, revision = found.groups()
    upstream_key, revision_key = _crane_part(upstream), _crane_part(revision or "0")
    if upstream_key is None or revision_key is None:
        return None
    return int(epoch or 0), upstream_key, revision_key


_KEYS = {"plain": _plain_key, "wren": _wren_key, "heron": _heron_key, "crane": _crane_key}


@lru_cache(maxsize=_CACHED)
def _order(ecosystem: str, text: str) -> Key | None:
    return _KEYS[ecosystem](text)


def order(ecosystem: str, text: object) -> Key:
    """The key of the version `text` spells in `ecosystem`: keys sort oldest first, and equal
    keys are the same version. 422 for anything that is not a version of that ecosystem."""
    if ecosystem in ECOSYSTEMS and isinstance(text, str) and len(text) <= MOST_TEXT:
        key = _order(ecosystem, text)
        if key is not None:
            return key
    raise ApiError(422, "validation_failed", "not a version of the package's ecosystem")


# ---- names -------------------------------------------------------------------------------

def is_package_name(text: object) -> bool:
    return isinstance(text, str) and len(text) <= _LONGEST_PACKAGE and _is_package(text)


@lru_cache(maxsize=_CACHED)
def _is_package(text: str) -> bool:
    return _PACKAGE.fullmatch(text) is not None


def is_id(text: object) -> bool:
    return isinstance(text, str) and _ID.fullmatch(text) is not None


# ---- ranges (versions as keys of one ecosystem) --------------------------------------------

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
