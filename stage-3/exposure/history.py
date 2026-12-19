"""The fleet as it stood at the end of any earlier day (stage 3, "Reading the past"; D30).

The domain tells the history about a deployment after whatever changed it; the history keeps
each value with the days it held, never a copy per day. "End of day d" means after every
request whose `day` is at most d, and days never go back, so the last value recorded for a day
is the one that day ended with.

A deployment handed to `record` or `opened` is read as it is at that moment:
`deployment_id`, `team_id`, `criticality`, `windows`, `last_scan_day`,
`packages` ({(ecosystem, name): version with `.text`}), `via`
({(ecosystem, name): package names}), `exposures` ({advisory_id: object with `fix_by`}) and
`exposures_by_package` ({(ecosystem, name): the advisory ids of its exposures}).

`packages` and `via` are replaced when they change, never altered in place: the history keeps
the dicts themselves and compares old with new, so recording costs what changed, not what the
deployment holds. Advisories are kept by reference: only their `exploited_day` ever changes,
and it says by itself since when.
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

    __slots__ = ("advisory", "opened", "closed", "fix_by", "state")

    def __init__(self, advisory, exposure, day: int):
        self.advisory = advisory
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
        self.packages = _Dated()          # the domain's `packages` dicts
        self.last_scan_day = _Dated()
        self.seen_packages: dict = {}     # the dicts last recorded
        self.seen_via: dict = {}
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
        packages, via = deployment.packages, deployment.via
        changed: set = set()          # packages whose version or via is not as last recorded
        if packages is not past.seen_packages:
            old = past.seen_packages
            changed.update(p for p, version in packages.items() if old.get(p) != version)
            past.packages.set(day, packages)
            past.seen_packages = packages
        if via is not past.seen_via:
            old = past.seen_via
            changed.update(p for p, names in via.items() if old.get(p) != names)
            past.seen_via = via
        now, held = deployment.exposures, past.open
        for advisory_id in held.keys() - now.keys():
            held.pop(advisory_id).closed = day
        for package in changed:
            group = deployment.exposures_by_package.get(package)
            if not group:
                continue
            state = self._state(deployment, package)
            for advisory_id in group:
                opening = held.get(advisory_id)
                if opening is not None and opening.state.values[-1] != state:
                    opening.state.set(day, state)
        if len(now) != len(held):
            for advisory_id in sorted(now.keys() - held.keys()):
                self._open(past, deployment, day, advisories[advisory_id], now[advisory_id])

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
            "packages": [{"ecosystem": package[0], "package": package[1],
                          "version": version.text}
                         for package, version in sorted((past.packages.at(day) or {}).items())],
            "last_scan_day": past.last_scan_day.at(day),
        }


def _at(openings: list[_Opening], day: int) -> _Opening | None:
    """The opening of one advisory's exposure that holds at the end of `day`. They do not
    overlap, so only the latest one begun by then can."""
    for index in range(len(openings) - 1, -1, -1):
        if openings[index].opened <= day:
            return openings[index] if openings[index].holds(day) else None
    return None
