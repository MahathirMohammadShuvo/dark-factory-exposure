"""The fleet over time (stage 4, "Exposures over time", "Late scans", "Reading what was known";
D34 to D39).

A *moment* is (day, seq): requests are ordered by their day and, on one day, by the order the
service accepted them. A request's *record day* is the highest day the service had accepted
once it took it; "what was known at the end of day k" is every request with record day <= k.

Three things change what an earlier day looks like. A scan may arrive late: it rewrites one
deployment's exposures from its day on, so each deployment keeps its exposures as they were
before each record day on which a late scan rewrote them. An exploit flag may say `since`: it
is read with the day it was recorded. Everything else only ever adds moments after all others.

So an exposure is kept as the days it ran, and everything else about it on a day - the version
and `via` of the scan in force, the advisory's severity and so its fix-by day, whether it was
exploited or accepted - is worked out when it is read.

A summary of a past day adds up every exposure of that day, which is too much to do on each
read. So the sums are kept per day and advisory, all days worked out in one pass, and only the
days from the earliest one something has since changed are worked out again. Flags and
acceptances are applied at each read and change nothing kept.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from collections import Counter, defaultdict
from itertools import accumulate, chain
from operator import itemgetter
from typing import NamedTuple

from .rules import EXPLOITED_FACTOR, OVERDUE_FACTOR, days_to_fix, in_ranges

_AFTER_ALL = float("inf")  # later than every seq
_READINGS_KEPT = 32  # sums for this many earlier states of knowledge are remembered


class _Dated:
    """A value over the days: what it was set to, from each day it changed."""

    __slots__ = ("days", "values")

    def __init__(self):
        self.days: list[int] = []
        self.values: list = []

    def set(self, day: int, value) -> None:
        if self.values:
            if self.values[-1] == value:
                return
            if self.days[-1] == day:
                self.values[-1] = value
                return
        self.days.append(day)
        self.values.append(value)

    def at(self, day: int):
        """The value at the end of `day`, or None before the first."""
        index = bisect_right(self.days, day) - 1
        return None if index < 0 else self.values[index]


class Scan(NamedTuple):
    """What a deployment was reported to run, from the moment (day, seq) to its next scan."""
    day: int
    seq: int
    record: int
    packages: dict  # (ecosystem, name) -> version with `key` and `text`
    via: dict  # (ecosystem, name) -> the names of the top-level packages reaching it


class _Advisory:
    """An advisory over the moments: its ranges (None once withdrawn) and severity."""

    def __init__(self, advisory_id: str, package: tuple):
        self.advisory_id = advisory_id
        self.package = package
        self.moments: list = []
        self.ranges: list = []
        self.severity = _Dated()
        self.flag: tuple[int, int] | None = None  # (day it was recorded, exploited since)

    def covers(self, moment: tuple, key: tuple) -> bool:
        index = bisect_right(self.moments, moment) - 1
        if index < 0:
            return False  # not published yet
        ranges = self.ranges[index]
        return ranges is not None and in_ranges(key, ranges)

    def exploited(self, day: int, known: int | None) -> bool:
        flag = self.flag
        return flag is not None and flag[1] <= day and (known is None or flag[0] <= known)


class _Past:
    """The days each of one deployment's exposures ran."""

    def __init__(self):
        self.open: dict[str, int] = {}  # advisory_id -> opened day
        self.closed: list[tuple[int, int, str]] = []  # (closed day, opened day, id), by closing
        self.intervals: dict[str, tuple] = {}  # advisory_id -> ((opened, closed), ...)
        self.order: list[str] = []  # the keys of `intervals`, sorted

    def copy(self) -> "_Past":
        past = _Past()
        past.open, past.closed = dict(self.open), list(self.closed)
        past.intervals, past.order = dict(self.intervals), list(self.order)
        return past

    def start(self, advisory_id: str, day: int) -> None:
        self.open[advisory_id] = day
        if advisory_id not in self.intervals:
            self.intervals[advisory_id] = ()
            insort(self.order, advisory_id)

    def end(self, advisory_id: str, day: int) -> None:
        opened = self.open.pop(advisory_id)
        if opened < day:  # one that ends on the day it began is seen at the end of no day
            self.closed.append((day, opened, advisory_id))
            self.intervals[advisory_id] += ((opened, day),)

    def truncate(self, day: int) -> None:
        """Forget everything from the start of `day` on."""
        for advisory_id in [a for a, opened in self.open.items() if opened >= day]:
            del self.open[advisory_id]
        while self.closed and self.closed[-1][0] >= day:
            _, opened, advisory_id = self.closed.pop()
            self.intervals[advisory_id] = self.intervals[advisory_id][:-1]
            if opened < day:
                self.open[advisory_id] = opened

    def opened_at(self, advisory_id: str, day: int) -> int | None:
        """The opened day of the exposure that runs at the end of `day`, or None."""
        opened = self.open.get(advisory_id)
        if opened is not None and opened <= day:
            return opened
        for opened, closed in reversed(self.intervals.get(advisory_id, ())):
            if opened <= day:
                return opened if day < closed else None
        return None

    def running_at(self, day: int):
        """(advisory_id, opened day) of every exposure that runs at the end of `day`."""
        for advisory_id, opened in self.open.items():
            if opened <= day:
                yield advisory_id, opened
        closed = self.closed
        for index in range(bisect_right(closed, day, key=itemgetter(0)), len(closed)):
            _, opened, advisory_id = closed[index]
            if opened <= day:
                yield advisory_id, opened


class _Line:
    """One deployment over time."""

    def __init__(self, team_id: str):
        self.team_id = team_id
        self.criticality = _Dated()
        self.windows = _Dated()
        self.moments: list = []  # (day, seq) of each scan, sorted
        self.scans: list[Scan] = []  # in the same order
        self.froms = [0]  # versions[i] is what is known from record day froms[i]
        self.versions = [_Past()]

    def past(self, known: int | None) -> _Past:
        if known is None:
            return self.versions[-1]
        return self.versions[bisect_right(self.froms, known) - 1]

    def scan_at(self, day: int, known: int | None = None) -> Scan | None:
        """The scan in force at the end of `day`, among those known."""
        index = bisect_right(self.moments, (day, _AFTER_ALL)) - 1
        while index >= 0 and known is not None and self.scans[index].record > known:
            index -= 1
        return self.scans[index] if index >= 0 else None


class History:
    """Every deployment and advisory of a fleet over time. The fleet tells it of each change;
    a late scan is worked out here."""

    def __init__(self):
        self.floor = 0  # `as_of` may not go below this (D29)
        self._lines: dict[str, _Line] = {}
        self._advisories: dict[str, _Advisory] = {}
        self._by_package: dict[tuple, list[str]] = {}  # every advisory ever published
        self._events: list[tuple[int, int, str]] = []  # (day, seq, id) of advisory changes
        self._late_records: list[int] = []  # the record days of late scans, sorted
        # day -> ((advisory_id, open, overdue, criticality, overdue criticality), ...)
        self._sums: dict[int, list] = {}  # as known now; good below `_fresh_until`
        self._fresh_until = 0
        self._last_day = 0  # the latest day anything was recorded for
        self._earlier: dict[int, dict[int, list]] = {}  # as known before late record i

    # ---- recording -----------------------------------------------------------------------

    def add_deployment(self, deployment) -> None:
        line = self._lines[deployment.deployment_id] = _Line(deployment.team_id)
        self.changed(deployment, 0)

    def changed(self, deployment, day: int) -> None:
        """The deployment's criticality or windows are these from `day` on."""
        self._changed_from(day)
        line = self._lines[deployment.deployment_id]
        line.criticality.set(day, deployment.criticality)
        line.windows.set(day, tuple(deployment.windows))

    def advisory_changed(self, advisory, day: int, seq: int) -> None:
        """Published, amended or withdrawn at the moment (day, seq)."""
        self._changed_from(day)
        advisory_id = advisory.advisory_id
        known = self._advisories.get(advisory_id)
        if known is None:
            known = self._advisories[advisory_id] = _Advisory(advisory_id, advisory.package)
            self._by_package.setdefault(advisory.package, []).append(advisory_id)
        known.moments.append((day, seq))
        known.ranges.append(None if advisory.withdrawn_day is not None else advisory.ranges)
        known.severity.set(day, advisory.severity)
        self._events.append((day, seq, advisory_id))

    def flagged(self, advisory_id: str, record: int, since: int) -> None:
        self._advisories[advisory_id].flag = (record, since)

    def opened(self, deployment_id: str, advisory_id: str, day: int) -> None:
        self._changed_from(day)
        self._lines[deployment_id].versions[-1].start(advisory_id, day)

    def closed(self, deployment_id: str, advisory_id: str, day: int) -> None:
        self._changed_from(day)
        self._lines[deployment_id].versions[-1].end(advisory_id, day)

    def _changed_from(self, day: int) -> None:
        """Something on `day` changed: the sums of it and of every later day are stale.
        Those of an earlier state of knowledge are of versions that no longer change."""
        if day < self._fresh_until:
            self._fresh_until = day
        if day > self._last_day:
            self._last_day = day

    def scanned(self, deployment_id: str, scan: Scan) -> None:
        """A scan that is later than everything recorded. The fleet reports what it opened
        and closed."""
        line = self._lines[deployment_id]
        line.moments.append((scan.day, scan.seq))
        line.scans.append(scan)

    def late_scan(self, deployment_id: str, scan: Scan) -> dict[str, int]:
        """A scan from an earlier day: work the deployment's exposures out again from that
        day on. Returns those now open, advisory_id -> opened day."""
        line = self._lines[deployment_id]
        if not self._late_records or self._late_records[-1] < scan.record:
            self._late_records.append(scan.record)
        self._changed_from(scan.day)
        moment = (scan.day, scan.seq)
        at = bisect_right(line.moments, moment)
        line.moments.insert(at, moment)
        line.scans.insert(at, scan)
        if line.froms[-1] < scan.record:  # keep what was known before this record day
            line.froms.append(scan.record)
            line.versions.append(line.versions[-1].copy())
        past = line.versions[-1]
        past.truncate(scan.day)

        # Replay the day of the scan and all after it: this deployment's scans and the
        # changes of advisories, in the order of their moments.
        start = bisect_left(line.moments, (scan.day,))
        running = line.scans[start - 1].packages if start else {}
        events = self._events
        event = bisect_left(events, (scan.day,))
        while start < len(line.scans) or event < len(events):
            if event >= len(events) or (start < len(line.scans)
                                        and line.moments[start] < events[event][:2]):
                running = line.scans[start].packages
                self._replay_scan(past, line.moments[start], running)
                start += 1
            else:
                day, seq, advisory_id = events[event]
                self._replay_advisory(past, (day, seq), advisory_id, running)
                event += 1
        return dict(past.open)

    def _replay_scan(self, past: _Past, moment: tuple, running: dict) -> None:
        holding = [advisory_id
                   for package, version in running.items()
                   for advisory_id in self._by_package.get(package, ())
                   if self._advisories[advisory_id].covers(moment, version.key)]
        kept = set(holding)
        for advisory_id in [a for a in past.open if a not in kept]:
            past.end(advisory_id, moment[0])
        for advisory_id in holding:
            if advisory_id not in past.open:
                past.start(advisory_id, moment[0])

    def _replay_advisory(self, past: _Past, moment: tuple, advisory_id: str,
                         running: dict) -> None:
        advisory = self._advisories[advisory_id]
        version = running.get(advisory.package)
        holds = version is not None and advisory.covers(moment, version.key)
        if holds and advisory_id not in past.open:
            past.start(advisory_id, moment[0])
        elif not holds and advisory_id in past.open:
            past.end(advisory_id, moment[0])

    # ---- reading ---------------------------------------------------------------------------

    def exposures_at(self, day: int, known: int | None, deployment_ids: list[str],
                     after: tuple[str, str] | None, limit: int, ecosystem: str | None,
                     accepted_until) -> tuple[list[dict], bool]:
        """Up to `limit` exposures running at the end of `day`, as known at the end of day
        `known`, on the deployments of the sorted `deployment_ids`, in (deployment_id,
        advisory_id) order after `after`, and whether more follow."""
        rows: list[dict] = []
        first = bisect_left(deployment_ids, after[0]) if after else 0
        for at in range(first, len(deployment_ids)):
            deployment_id = deployment_ids[at]
            line = self._lines[deployment_id]
            past = line.past(known)
            start = bisect_right(past.order, after[1]) \
                if after and deployment_id == after[0] else 0
            scan = None
            for index in range(start, len(past.order)):
                advisory_id = past.order[index]
                opened = past.opened_at(advisory_id, day)
                if opened is None:
                    continue
                advisory = self._advisories[advisory_id]
                package = advisory.package
                if ecosystem is not None and package[0] != ecosystem:
                    continue
                if len(rows) == limit:
                    return rows, True
                if scan is None:
                    scan = line.scan_at(day, known)
                fix_by = opened + days_to_fix(advisory.severity.at(day))
                accepted = accepted_until(deployment_id, advisory_id, day)
                rows.append({
                    "deployment_id": deployment_id, "advisory_id": advisory_id,
                    "ecosystem": package[0], "package": package[1],
                    "version": scan.packages[package].text,
                    "via": list(scan.via.get(package, ())), "opened_day": opened,
                    "fix_by": fix_by, "exploited": advisory.exploited(day, known),
                    "overdue": accepted is None and day > fix_by,
                    "accepted_until": accepted})
        return rows, False

    def summary_at(self, day: int, known: int | None, accepted: set) -> dict:
        """`GET /summary` as of the end of `day` as known at the end of day `known`;
        `accepted` holds the (deployment_id, advisory_id) pairs accepted on `day`."""
        opened = overdue = exploited = risk = 0
        factors: dict[str, int] = {}  # advisory_id -> severity with the exploited factor
        for advisory_id, count, late, criticality, late_criticality in \
                self._sums_of(day, known):
            advisory = self._advisories[advisory_id]
            flagged = advisory.exploited(day, known)
            factor = factors[advisory_id] = \
                advisory.severity.at(day) * (EXPLOITED_FACTOR if flagged else 1)
            opened += count
            overdue += late
            if flagged:
                exploited += count
            risk += factor * (criticality + (OVERDUE_FACTOR - 1) * late_criticality)
        # An accepted exposure stays open, but is not overdue and weighs nothing.
        for deployment_id, advisory_id in accepted:
            line = self._lines[deployment_id]
            start = line.past(known).opened_at(advisory_id, day)
            if start is None:
                continue
            weight = factors[advisory_id] * line.criticality.at(day)
            if day > start + days_to_fix(self._advisories[advisory_id].severity.at(day)):
                overdue -= 1
                weight *= OVERDUE_FACTOR
            risk -= weight
        return {"day": day, "open_exposures": opened, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}

    def _sums_of(self, day: int, known: int | None) -> list:
        """What the exposures at the end of `day` add up to, per advisory. Every `known`
        between the same two late record days sees the same exposures."""
        records = self._late_records
        if known is None or not records or known >= records[-1]:
            if day >= self._fresh_until:
                last = max(day, self._last_day)
                self._sums.update(self._add_up(None, self._fresh_until, last))
                self._fresh_until = last + 1
            return self._sums[day]
        index = bisect_right(records, known)
        sums = self._earlier.get(index)
        if sums is None:
            if len(self._earlier) >= _READINGS_KEPT:
                del self._earlier[next(iter(self._earlier))]
            last = records[index] - 1
            sums = self._earlier[index] = self._add_up(last, 0, last)
        return sums[day]

    def _add_up(self, known: int | None, first: int, last: int) -> dict[int, list]:
        """The sums of every day from `first` to `last`, in one pass: each exposure adds
        from the day it begins and takes away from the day it ends.

        Deployments share advisories, days and criticalities, so equal exposures are counted
        first (in C, by `Counter`) and added up once."""
        size = last - first + 1
        running: defaultdict = defaultdict(Counter)  # criticality -> (id, opened) still open
        ended: defaultdict = defaultdict(Counter)  # criticality -> (closed, opened, id)
        pieces: Counter = Counter()  # (id, opened, from, to, criticality) where it changed
        for line in self._lines.values():
            past = line.past(known)
            closed = past.closed[bisect_right(past.closed, first, key=itemgetter(0)):]
            days, values = line.criticality.days, line.criticality.values
            if len(values) == 1:
                running[values[0]].update(past.open.items())
                ended[values[0]].update(closed)
                continue
            for end, opened, advisory_id in chain(
                    closed, ((None, opened, a) for a, opened in past.open.items())):
                low = opened if opened > first else first
                high = last + 1 if end is None or end > last else end
                at = bisect_right(days, low) - 1
                while low < high:  # one piece for each criticality the days had
                    upto = days[at + 1] if at + 1 < len(days) and days[at + 1] < high else high
                    pieces[advisory_id, opened, low, upto, values[at]] += 1
                    low, at = upto, at + 1

        changes: dict[str, tuple] = {}  # advisory_id -> four arrays of daily changes

        def add(advisory_id: str, opened: int, low: int, high: int, value: int,
                number: int) -> None:
            if low >= high:
                return
            arrays = changes.get(advisory_id)
            if arrays is None:
                arrays = changes[advisory_id] = tuple([0] * (size + 1) for _ in range(4))
            count, late, weighed, late_weighed = arrays
            total = number * value
            count[low - first] += number
            count[high - first] -= number
            weighed[low - first] += total
            weighed[high - first] -= total
            # Overdue from the day after the fix-by day that the severity of a day gives.
            severity = self._advisories[advisory_id].severity
            for index, since in enumerate(severity.days):
                begins = opened + days_to_fix(severity.values[index]) + 1
                begins = max(low, since, begins)
                finish = high
                if index + 1 < len(severity.days) and severity.days[index + 1] < high:
                    finish = severity.days[index + 1]
                if begins < finish:
                    late[begins - first] += number
                    late[finish - first] -= number
                    late_weighed[begins - first] += total
                    late_weighed[finish - first] -= total

        for value, exposures in running.items():
            for (advisory_id, opened), number in exposures.items():
                add(advisory_id, opened, max(opened, first), last + 1, value, number)
        for value, exposures in ended.items():
            for (end, opened, advisory_id), number in exposures.items():
                add(advisory_id, opened, max(opened, first), min(end, last + 1), value,
                    number)
        for (advisory_id, opened, low, high, value), number in pieces.items():
            add(advisory_id, opened, low, high, value, number)

        sums: list[list] = [[] for _ in range(size)]
        for advisory_id, arrays in changes.items():
            totals = zip(*(accumulate(array) for array in arrays))
            for rows, (count, late, weighed, late_weighed) in zip(sums, totals):
                if count:
                    rows.append((advisory_id, count, late, weighed, late_weighed))
        return {first + offset: rows for offset, rows in enumerate(sums)}

    def deployment_at(self, deployment_id: str, day: int) -> dict:
        """A deployment's record as it stood at the end of `day`."""
        line = self._lines[deployment_id]
        scan = line.scan_at(day)
        packages = scan.packages if scan else {}
        return {
            "deployment_id": deployment_id,
            "team_id": line.team_id,
            "criticality": line.criticality.at(day),
            "windows": list(line.windows.at(day)),
            "packages": [{"ecosystem": package[0], "package": package[1],
                          "version": version.text}
                         for package, version in sorted(packages.items())],
            "last_scan_day": scan.day if scan else None,
        }
