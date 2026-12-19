"""The reviewer's own reading of stage-2 "Versions", written from the spec text only.

`parse(eco, text)` returns a comparable key or None when `text` is not a version of `eco`.
Equal keys are the same version.
"""
from __future__ import annotations

import functools
import re

ECOSYSTEMS = ("plain", "wren", "heron", "crane")
NUM = r"(?:0|[1-9][0-9]{0,8})"
_PLAIN = re.compile(rf"({NUM})\.({NUM})\.({NUM})")
_WREN = re.compile(rf"({NUM})\.({NUM})\.({NUM})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
                   rf"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?")
_HERON = re.compile(rf"(?:({NUM})!)?({NUM}(?:\.{NUM}){{0,4}})(?:(a|b|rc)({NUM})|\.(post|dev)({NUM}))?")
_CRANE = re.compile(rf"(?:({NUM}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
_NUMBER = re.compile(NUM)


def _plain(text):
    m = _PLAIN.fullmatch(text)
    return None if m is None else tuple(int(x) for x in m.groups())



def _wren(text):
    m = _WREN.fullmatch(text)
    if m is None:
        return None
    core = tuple(int(x) for x in m.groups()[:3])
    pre = m.group(4)
    if pre is None:
        return core + ((1,),)
    ids = []
    for ident in pre.split("."):
        if ident.isdigit():
            if not _NUMBER.fullmatch(ident):
                return None
            ids.append((1, int(ident), ""))       # numeric is newer than alphanumeric
        else:
            ids.append((0, 0, ident))
    return core + ((0, tuple(ids)),)


_SUFFIX = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}


def _heron(text):
    m = _HERON.fullmatch(text)
    if m is None:
        return None
    epoch = int(m.group(1) or 0)
    release = [int(x) for x in m.group(2).split(".")]
    while release and release[-1] == 0:
        release.pop()
    kind = m.group(3) or m.group(5)
    number = int(m.group(4) or m.group(6) or 0)
    return (epoch, tuple(release), _SUFFIX[kind], number)


def _runs(part):
    """Alternating non-digit, digit runs."""
    out = []
    for nondigit, digit in re.findall(r"([^0-9]*)([0-9]*)", part):
        out.append(nondigit)
        out.append(digit)
    # findall ends with an empty match; drop trailing empty pairs
    while len(out) >= 2 and out[-1] == "" and out[-2] == "":
        out = out[:-2]
    return out


def _char_weight(c):
    if c == "~":
        return 0
    if c.isalpha():
        return 2 + ord(c)
    if c == ".":
        return 1000
    if c == "+":
        return 1001
    raise ValueError(c)


def _cmp_nondigit(a, b):
    wa = [_char_weight(c) for c in a] + [1]
    wb = [_char_weight(c) for c in b] + [1]
    return (wa > wb) - (wa < wb)


def _cmp_part(a, b):
    ra, rb = _runs(a), _runs(b)
    n = max(len(ra), len(rb))
    for i in range(n):
        x = ra[i] if i < len(ra) else ""
        y = rb[i] if i < len(rb) else ""
        if i % 2 == 0:
            c = _cmp_nondigit(x, y)
        else:
            xi, yi = int(x or 0), int(y or 0)
            c = (xi > yi) - (xi < yi)
        if c:
            return c
    return 0


@functools.total_ordering
class _CraneKey:
    def __init__(self, epoch, upstream, revision):
        self.t = (epoch, upstream, revision)

    def _cmp(self, other):
        if self.t[0] != other.t[0]:
            return (self.t[0] > other.t[0]) - (self.t[0] < other.t[0])
        return _cmp_part(self.t[1], other.t[1]) or _cmp_part(self.t[2], other.t[2])

    def __eq__(self, other):
        return self._cmp(other) == 0

    def __lt__(self, other):
        return self._cmp(other) < 0

    def __hash__(self):
        return 0


def _crane(text):
    m = _CRANE.fullmatch(text)
    if m is None:
        return None
    upstream, revision = m.group(2), m.group(3) or "0"
    if any(len(run) > 9 for run in re.findall(r"[0-9]+", upstream + "-" + revision)):
        return None
    return _CraneKey(int(m.group(1) or 0), upstream, revision)


_PARSERS = {"plain": _plain, "wren": _wren, "heron": _heron, "crane": _crane}


def parse(eco, text):
    if not isinstance(text, str) or len(text) > 64:
        return None
    return _PARSERS[eco](text)


def key(eco, text):
    k = parse(eco, text)
    assert k is not None, (eco, text)
    return k


def inside(eco, text, ranges):
    v = key(eco, text)
    return any((r["introduced"] is None or v >= key(eco, r["introduced"])) and
               (r["fixed"] is None or v < key(eco, r["fixed"])) for r in ranges)
