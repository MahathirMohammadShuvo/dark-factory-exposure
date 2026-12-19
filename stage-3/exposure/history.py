"""The fleet as it stood at the end of any earlier day (stage 3, "Reading the past"; D30).

The domain tells the history about a deployment after whatever changed it; the history keeps
each value with the days it held, never a copy per day. "End of day d" means after every
request whose `day` is at most d, and days never go back, so the last value recorded for a day
is the one that day ended with.

A deployment handed to `record` or `opened` is read as it is at that moment:
`deployment_id`, `team_id`, `criticality`, `windows`, `last_scan_day`,
`packages` ({(ecosystem, name): version with `.text`}), `exposures` ({advisory_id: a new
object for each opening, with `opened_day` and `fix_by`}) and `via`
({(ecosystem, name): package names}). Advisories are kept by reference: only their
`exploited_day` ever changes, and it says by itself since when.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right, insort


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


class _Opening:
    """One exposure, from the day it opened to the day it closed."""

    __slots__ = ("advisory", "exposure", "opened", "closed", "fix_by", "state")

    def __init__(self, advisory, exposure, day: int):
        self.advisory = advisory
        self.exposure = exposure          # the domain's object: a new one is a new exposure
        self.opened = day
        self.closed: int | None = None
        self.fix_by: int = exposure.fix_by
        self.state = _Dated()             # (version text, via)

    def holds(self, day: int) -> bool:
        return self.opened <= day and (self.closed is None or day < self.closed)


class _Past:
    """What one deployment has been."""

    def __init__(self, team_id: str):
        self.team_id = team_id
        self.criticality = _Dated()
        self.windows = _Dated()
        self.packages = _Dated()          # ((ecosystem, name, version text), ...), in order
        self.last_scan_day = _Dated()
        self.seen_packages = None         # the domain's dict last read: a scan makes a new one
        self.open: dict[str, _Opening] = {}
        self.openings: dict[str, list[_Opening]] = {}     # advisory_id -> oldest first
        self.order: list[str] = []                        # the keys of `openings`, sorted
        self.all: list[_Opening] = []


class History:
    """The dated record of a fleet, and what it answers for a past day."""

    def __init__(self):
        self.floor = 0                    # `as_of` may not go below this (D29)
        self._deployments: dict[str, _Past] = {}
        self._shared: dict = {}           # one copy of each tuple that recurs

    # ---- recording -----------------------------------------------------------------------

    def record(self, deployment, day: int, advisories) -> None:
        """Note how `deployment` stands after a reset, a scan or a change on `day`."""
        past = self._past(deployment)
        past.criticality.set(day, deployment.criticality)
        past.windows.set(day, self._one(tuple(deployment.windows)))
        if deployment.last_scan_day is not None:
            past.last_scan_day.set(day, deployment.last_scan_day)
        if deployment.packages is not past.seen_packages:
            past.seen_packages = deployment.packages
            past.packages.set(day, tuple(
                self._one((ecosystem, name, version.text))
                for (ecosystem, name), version in sorted(deployment.packages.items())))
        now = deployment.exposures
        for advisory_id in [a for a, opening in past.open.items()
                            if now.get(a) is not opening.exposure]:
            past.open.pop(advisory_id).closed = day
        states: dict = {}            # package -> (version text, via), read once per package
        for advisory_id, exposure in now.items():
            opening = past.open.get(advisory_id)
            if opening is None:
                self._open(past, deployment, day, advisories[advisory_id], exposure)
                continue
            package = opening.advisory.package
            state = states.get(package)
            if state is None:
                state = states[package] = self._state(deployment, package)
            if opening.state.values[-1] != state:
                opening.state.set(day, state)

    def opened(self, deployment, day: int, advisory) -> None:
        """Note that `advisory`, published on `day`, opened an exposure on `deployment`."""
        self._open(self._past(deployment), deployment, day, advisory,
                   deployment.exposures[advisory.advisory_id])

    def _past(self, deployment) -> _Past:
        past = self._deployments.get(deployment.deployment_id)
        if past is None:
            past = self._deployments[deployment.deployment_id] = _Past(deployment.team_id)
        return past

    def _open(self, past: _Past, deployment, day: int, advisory, exposure) -> None:
        advisory_id = advisory.advisory_id
        opening = _Opening(advisory, exposure, day)
        opening.state.set(day, self._state(deployment, advisory.package))
        openings = past.openings.get(advisory_id)
        if openings is None:
            openings = past.openings[advisory_id] = []
            insort(past.order, advisory_id)
        openings.append(opening)
        past.all.append(opening)
        past.open[advisory_id] = opening

    def _state(self, deployment, package: tuple) -> tuple:
        return self._one((deployment.packages[package].text,
                          tuple(deployment.via.get(package, ()))))

    def _one(self, value: tuple) -> tuple:
        return self._shared.setdefault(value, value)

    # ---- reading ---------------------------------------------------------------------------

    def exposures_at(self, day: int, deployment_ids: list[str],
                     after: tuple[str, str] | None, limit: int,
                     ecosystem: str | None = None) -> tuple[list[dict], bool]:
        """Up to `limit` exposures open at the end of `day` on the deployments of the sorted
        `deployment_ids`, in (deployment_id, advisory_id) order after `after`, and whether
        more follow."""
        rows: list[dict] = []
        start_at = bisect_left(deployment_ids, after[0]) if after else 0
        for at in range(start_at, len(deployment_ids)):
            deployment_id = deployment_ids[at]
            past = self._deployments[deployment_id]
            start = bisect_right(past.order, after[1]) \
                if after and deployment_id == after[0] else 0
            for index in range(start, len(past.order)):
                advisory_id = past.order[index]
                opening = _at(past.openings[advisory_id], day)
                if opening is None:
                    continue
                advisory = opening.advisory
                if ecosystem is not None and advisory.package[0] != ecosystem:
                    continue
                if len(rows) == limit:
                    return rows, True
                version, via = opening.state.at(day)
                flagged = advisory.exploited_day
                rows.append({
                    "deployment_id": deployment_id, "advisory_id": advisory_id,
                    "ecosystem": advisory.package[0], "package": advisory.package[1],
                    "version": version, "via": list(via), "opened_day": opening.opened,
                    "fix_by": opening.fix_by,
                    "exploited": flagged is not None and flagged <= day,
                    "overdue": day > opening.fix_by})
        return rows, False

    def summary_at(self, day: int) -> dict:
        """`GET /summary` as of the end of `day`, weighted on that day (§11)."""
        from .domain import weight      # here, because the domain imports this module
        opened = overdue = exploited = risk = 0
        for past in self._deployments.values():
            criticality = past.criticality.at(day)
            for opening in past.all:
                if opening.opened > day or (opening.closed is not None
                                            and opening.closed <= day):
                    continue
                flagged = opening.advisory.exploited_day
                opened += 1
                overdue += day > opening.fix_by
                exploited += flagged is not None and flagged <= day
                risk += weight(criticality, opening.advisory.severity, flagged, day,
                               opening.fix_by)
        return {"day": day, "open_exposures": opened, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}

    def deployment_at(self, deployment_id: str, day: int) -> dict:
        """A deployment's record as it stood at the end of `day`."""
        past = self._deployments[deployment_id]
        return {
            "deployment_id": deployment_id,
            "team_id": past.team_id,
            "criticality": past.criticality.at(day),
            "windows": list(past.windows.at(day)),
            "packages": [{"ecosystem": ecosystem, "package": name, "version": version}
                         for ecosystem, name, version in past.packages.at(day) or ()],
            "last_scan_day": past.last_scan_day.at(day),
        }


def _at(openings: list[_Opening], day: int) -> _Opening | None:
    """The opening of one advisory's exposure that holds at the end of `day`. They do not
    overlap, so only the latest one begun by then can."""
    for index in range(len(openings) - 1, -1, -1):
        if openings[index].opened <= day:
            return openings[index] if openings[index].holds(day) else None
    return None
