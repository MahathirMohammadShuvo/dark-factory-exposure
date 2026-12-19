"""The fleet and its rules (spec §3–§11).

Everything here is deterministic: no clock and no randomness, so replaying the same requests
rebuilds the same state. Calls are not thread-safe; the HTTP shell serialises them.
Every mutating method makes all its state checks before it changes anything.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from typing import NamedTuple

from .core import ApiError, Caller
from .versions import Range, Version, format_version, in_ranges, is_id

# Spec §9: (severity floor, days to fix).
FIX_DAYS = ((90, 7), (70, 30), (40, 90), (0, 180))
EXPLOITED_FACTOR = 10  # spec §11
OVERDUE_FACTOR = 5  # spec §11


def invalid(message: str) -> ApiError:
    return ApiError(422, "validation_failed", message)


def not_found(message: str) -> ApiError:
    return ApiError(404, "not_found", message)


def check_fields(obj: object, required: tuple[str, ...], optional: tuple[str, ...] = (),
                 what: str = "body") -> None:
    """`obj` is an object with every `required` field and no field that is not named."""
    if not isinstance(obj, dict):
        raise invalid(f"{what} must be an object")
    for name in required:
        if name not in obj:
            raise invalid(f"{what} is missing {name}")
    for name in obj:
        if name not in required and name not in optional:
            raise invalid(f"{what} has an unknown field {name!r}")


def check_integer(value: object, name: str, low: int, high: int | None = None) -> int:
    # bool is a subclass of int, but JSON true is not an integer.
    if type(value) is not int or value < low or (high is not None and value > high):
        bounds = f"{low} or more" if high is None else f"from {low} to {high}"
        raise invalid(f"{name} must be an integer {bounds}")
    return value


def check_list(value: object, name: str) -> list:
    if not isinstance(value, list):
        raise invalid(f"{name} must be a list")
    return value


def check_id(value: object, name: str) -> str:
    if not is_id(value):
        raise invalid(f"{name} is not a valid id")
    return value


def check_token(value: object, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise invalid(f"{name} must be a non-empty string")
    return value


def check_windows(value: object) -> list[int]:
    """A non-empty list of distinct integers from 0 to 6 (spec §4)."""
    windows = [check_integer(day, "a window", 0, 6) for day in check_list(value, "windows")]
    if not windows or len(set(windows)) != len(windows):
        raise invalid("windows must be a non-empty list of distinct days")
    return windows


def fix_by_day(opened_day: int, severity: int) -> int:
    return opened_day + next(days for floor, days in FIX_DAYS if severity >= floor)


def weight(criticality: int, severity: int, exploited_day: int | None, day: int,
           fix_by: int) -> int:
    """An open exposure's weight on `day` (spec §11)."""
    value = criticality * severity
    if exploited_day is not None and exploited_day <= day:
        value *= EXPLOITED_FACTOR
    if day > fix_by:
        value *= OVERDUE_FACTOR
    return value


class Exposure(NamedTuple):
    """What is fixed when an exposure opens; its package and version are read from the
    advisory and the deployment."""
    opened_day: int
    fix_by: int


class Deployment:
    def __init__(self, deployment_id: str, team_id: str, criticality: int, windows: list[int]):
        self.deployment_id = deployment_id
        self.team_id = team_id
        self.criticality = criticality
        self.windows = windows
        self.packages: dict[str, Version] = {}  # what the latest scan reported
        self.last_scan_day: int | None = None
        self.exposures: dict[str, Exposure] = {}  # advisory_id -> open exposure
        self.advisory_order: list[str] = []  # the keys of `exposures`, sorted
        # The same exposures grouped: package -> {advisory_id: Exposure}. No empty groups.
        self.exposures_by_package: dict[str, dict[str, Exposure]] = {}

    def in_window(self, day: int) -> bool:
        return day % 7 in self.windows

    def open(self, advisory: Advisory, day: int) -> None:
        exposure = Exposure(day, fix_by_day(day, advisory.severity))
        self.exposures[advisory.advisory_id] = exposure
        self.exposures_by_package.setdefault(advisory.package, {})[
            advisory.advisory_id] = exposure
        insort(self.advisory_order, advisory.advisory_id)

    def close(self, advisory: Advisory) -> None:
        del self.exposures[advisory.advisory_id]
        group = self.exposures_by_package[advisory.package]
        del group[advisory.advisory_id]
        if not group:
            del self.exposures_by_package[advisory.package]
        del self.advisory_order[bisect_left(self.advisory_order, advisory.advisory_id)]

    def record(self) -> dict:
        return {
            "deployment_id": self.deployment_id,
            "team_id": self.team_id,
            "criticality": self.criticality,
            "windows": list(self.windows),
            "packages": [{"package": name, "version": format_version(self.packages[name])}
                         for name in sorted(self.packages)],
            "last_scan_day": self.last_scan_day,
        }


class Advisory:
    def __init__(self, advisory_id: str, package: str, ranges: tuple[Range, ...],
                 severity: int, likelihood: int, published_day: int):
        self.advisory_id = advisory_id
        self.package = package
        self.ranges = ranges
        self.severity = severity
        self.likelihood = likelihood
        self.published_day = published_day
        self.exploited_day: int | None = None

    def record(self) -> dict:
        def spelled(version: Version | None) -> str | None:
            return None if version is None else format_version(version)

        return {
            "advisory_id": self.advisory_id,
            "package": self.package,
            "ranges": [{"introduced": spelled(low), "fixed": spelled(high)}
                       for low, high in self.ranges],
            "severity": self.severity,
            "likelihood": self.likelihood,
            "published_day": self.published_day,
            "exploited_day": self.exploited_day,
        }


class Fleet:
    """All the state of the service, as made by one `POST /_test/reset`."""

    def __init__(self) -> None:
        self.max_day = 0  # the highest accepted day; the HTTP shell raises it
        self.deployments: dict[str, Deployment] = {}
        self.deployment_ids: list[str] = []  # sorted
        self.releases: dict[str, list[Version]] = {}  # package -> versions, oldest first
        self._released: set[tuple[str, Version]] = set()  # the same, for lookup
        # package -> {version: the advisories containing it}; a publish drops its package.
        self._covering: dict[str, dict[Version, tuple[Advisory, ...]]] = {}
        self.advisories: dict[str, Advisory] = {}
        self.advisories_by_package: dict[str, list[Advisory]] = {}
        self.deployments_by_package: dict[str, set[str]] = {}  # who runs a package now
        self.plans: dict[int, list[dict]] = {}  # day -> upgrades
        # Running totals of the open exposures by fix-by day, so that the summary does not
        # walk them all: fix_by -> [open, exploited, weight before the overdue factor].
        self._totals: dict[int, list[int]] = {}
        self._team_deployments: dict[str, list[str]] = {}  # team_id -> sorted ids
        self._callers: dict[str, Caller] = {}  # current token -> caller
        self._tokens: dict[Caller, str] = {}  # caller -> current token
        self._held_tokens: set[str] = set()  # every token any caller has ever held

    # ---- reset (§4) and callers (§5) ---------------------------------------------------

    @classmethod
    def from_reset(cls, body: object) -> "Fleet":
        check_fields(body, ("teams", "deployments", "feed_token", "scanner_token", "ops_token"))
        fleet = cls()
        for team in check_list(body["teams"], "teams"):
            check_fields(team, ("team_id", "token"), what="a team")
            team_id = check_id(team["team_id"], "team_id")
            if team_id in fleet._team_deployments:
                raise invalid("team_id is listed twice")
            fleet._team_deployments[team_id] = []
            fleet._enrol(Caller("team", team_id), check_token(team["token"], "token"))
        for row in check_list(body["deployments"], "deployments"):
            check_fields(row, ("deployment_id", "team_id", "criticality", "windows"),
                         what="a deployment")
            deployment_id = check_id(row["deployment_id"], "deployment_id")
            if deployment_id in fleet.deployments:
                raise invalid("deployment_id is listed twice")
            team_id = check_id(row["team_id"], "team_id")
            if team_id not in fleet._team_deployments:
                raise invalid("a deployment's team_id is not a listed team")
            fleet.deployments[deployment_id] = Deployment(
                deployment_id, team_id, check_integer(row["criticality"], "criticality", 1, 5),
                check_windows(row["windows"]))
            fleet._team_deployments[team_id].append(deployment_id)
        for role in ("feed", "scanner", "ops"):
            fleet._enrol(Caller(role), check_token(body[f"{role}_token"], f"{role}_token"))
        fleet.deployment_ids = sorted(fleet.deployments)
        for owned in fleet._team_deployments.values():
            owned.sort()
        return fleet

    def _enrol(self, caller: Caller, token: str) -> None:
        if token in self._held_tokens:
            raise invalid("tokens must be unique")
        self._held_tokens.add(token)
        self._callers[token] = caller
        self._tokens[caller] = token

    def caller_for_token(self, token: str) -> Caller | None:
        return self._callers.get(token)

    def give_token(self, caller: Caller, token: str) -> None:
        """Replace the token of the feed, the scanner or a team (§5)."""
        if caller.role == "team" and caller.team_id not in self._team_deployments:
            raise not_found("no such team")
        if token in self._held_tokens:
            raise ApiError(409, "token_taken", "that token is or has been in use")
        del self._callers[self._tokens[caller]]
        self._held_tokens.add(token)
        self._callers[token] = caller
        self._tokens[caller] = token

    # ---- the feed (§6, §7) -------------------------------------------------------------

    def release(self, package: str, version: Version) -> None:
        versions = self.releases.get(package, [])
        at = bisect_left(versions, version)
        if at < len(versions) and versions[at] == version:
            raise ApiError(409, "already_released",
                           f"{package} {format_version(version)} is already released")
        versions.insert(at, version)
        self.releases[package] = versions
        self._released.add((package, version))

    def is_released(self, package: str, version: Version) -> bool:
        return (package, version) in self._released

    def covering(self, package: str, version: Version) -> tuple[Advisory, ...]:
        """The advisories whose ranges contain `version` of `package`."""
        known = self._covering.setdefault(package, {})
        found = known.get(version)
        if found is None:
            found = known[version] = tuple(
                advisory for advisory in self.advisories_by_package.get(package, ())
                if in_ranges(version, advisory.ranges))
        return found

    def publish(self, advisory_id: str, package: str, ranges: tuple[Range, ...], severity: int,
                likelihood: int, day: int) -> Advisory:
        if advisory_id in self.advisories:
            raise ApiError(409, "already_exists", "that advisory_id is already published")
        advisory = Advisory(advisory_id, package, ranges, severity, likelihood, day)
        self.advisories[advisory_id] = advisory
        self.advisories_by_package.setdefault(package, []).append(advisory)
        self._covering.pop(package, None)
        contains: dict[Version, bool] = {}  # many deployments run the same version
        for deployment_id in self.deployments_by_package.get(package, ()):
            deployment = self.deployments[deployment_id]
            version = deployment.packages[package]
            if version not in contains:
                contains[version] = in_ranges(version, ranges)
            if contains[version]:
                self._open(deployment, advisory, day)
        return advisory

    def advisory(self, advisory_id: str) -> Advisory:
        found = self.advisories.get(advisory_id)
        if found is None:
            raise not_found("no such advisory")
        return found

    def flag_exploited(self, advisory_id: str, day: int) -> Advisory:
        advisory = self.advisory(advisory_id)
        if advisory.exploited_day is not None:
            raise ApiError(409, "already_exploited", "that advisory is already flagged")
        exposed = [deployment for deployment in
                   (self.deployments[d] for d in
                    self.deployments_by_package.get(advisory.package, ()))
                   if advisory_id in deployment.exposures]
        for deployment in exposed:
            self._count(deployment, advisory_id, -1)
        advisory.exploited_day = day
        for deployment in exposed:
            self._count(deployment, advisory_id, 1)
        return advisory

    # ---- deployments (§8) --------------------------------------------------------------

    def deployment(self, deployment_id: str, team_id: str | None = None) -> Deployment:
        """The deployment, as seen by `team_id` when a team asks: another team's deployment
        does not exist for it (§5)."""
        found = self.deployments.get(deployment_id)
        if found is None or (team_id is not None and found.team_id != team_id):
            raise not_found("no such deployment")
        return found

    def deployments_in_window(self, day: int) -> list[Deployment]:
        """The deployments a plan for `day` may upgrade, in deployment_id order."""
        weekday = day % 7
        return [deployment for deployment in map(self.deployments.__getitem__,
                                                 self.deployment_ids)
                if weekday in deployment.windows]

    def scan(self, deployment_id: str, packages: dict[str, Version], day: int) -> Deployment:
        """Replace what a deployment runs, closing and opening its exposures (§1, §9).

        A deployment's exposures to a package are always the advisories covering the version
        it runs (scan and publish both keep it so), so only packages that changed are looked
        at."""
        deployment = self.deployment(deployment_id)
        if not packages.items() <= self._released:
            package, version = next(pair for pair in packages.items()
                                    if pair not in self._released)
            raise ApiError(409, "unknown_release",
                           f"{package} {format_version(version)} has not been released")
        before = deployment.packages
        removed = [package for package in before if package not in packages]
        changed = [(package, version) for package, version in packages.items()
                   if before.get(package) != version]
        for package in removed:
            self.deployments_by_package[package].discard(deployment_id)
            for advisory_id in list(deployment.exposures_by_package.get(package, ())):
                self._close(deployment, advisory_id)
        deployment.packages = dict(packages)
        deployment.last_scan_day = day
        for package, version in changed:
            if package not in before:
                self.deployments_by_package.setdefault(package, set()).add(deployment_id)
            holding = self.covering(package, version)
            held = deployment.exposures_by_package.get(package, {})
            for advisory_id in [a for a in held if self.advisories[a] not in holding]:
                self._close(deployment, advisory_id)
            for advisory in holding:
                if advisory.advisory_id not in deployment.exposures:
                    self._open(deployment, advisory, day)
        return deployment

    def change(self, deployment_id: str, criticality: int | None,
               windows: list[int] | None) -> Deployment:
        deployment = self.deployment(deployment_id)
        if criticality is not None:
            for advisory_id in deployment.exposures:
                self._count(deployment, advisory_id, -1)
            deployment.criticality = criticality
            for advisory_id in deployment.exposures:
                self._count(deployment, advisory_id, 1)
        if windows is not None:
            deployment.windows = list(windows)
        return deployment

    # ---- exposures and risk (§9, §11) --------------------------------------------------

    def _open(self, deployment: Deployment, advisory: Advisory, day: int) -> None:
        deployment.open(advisory, day)
        self._count(deployment, advisory.advisory_id, 1)

    def _close(self, deployment: Deployment, advisory_id: str) -> None:
        self._count(deployment, advisory_id, -1)
        deployment.close(self.advisories[advisory_id])

    def _count(self, deployment: Deployment, advisory_id: str, sign: int) -> None:
        """Add an open exposure to the running totals, or with -1 take it out. Whatever
        changes an exposure's weight takes it out first and adds it back."""
        advisory = self.advisories[advisory_id]
        # A flag's day is never later than the highest accepted day the summary weighs on.
        exploited = advisory.exploited_day is not None
        totals = self._totals.setdefault(deployment.exposures[advisory_id].fix_by, [0, 0, 0])
        totals[0] += sign
        totals[1] += sign * exploited
        totals[2] += sign * deployment.criticality * advisory.severity * (
            EXPLOITED_FACTOR if exploited else 1)

    def exposures_page(self, team_id: str | None, deployment_id: str | None,
                       after: tuple[str, str] | None, limit: int) -> tuple[list[dict], bool]:
        """Up to `limit` open exposures in (deployment_id, advisory_id) order that sort after
        `after`, and whether more follow. `team_id` restricts them to that team's."""
        if deployment_id is not None:
            ids = [self.deployment(deployment_id, team_id).deployment_id]
        elif team_id is not None:
            ids = self._team_deployments.get(team_id, [])
        else:
            ids = self.deployment_ids
        rows: list[dict] = []
        for at in range(bisect_left(ids, after[0]) if after else 0, len(ids)):
            deployment = self.deployments[ids[at]]
            order = deployment.advisory_order
            start = 0
            if after and deployment.deployment_id == after[0]:
                start = bisect_right(order, after[1])
            for index in range(start, len(order)):
                if len(rows) == limit:
                    return rows, True
                rows.append(self._exposure_row(deployment, order[index]))
        return rows, False

    def _exposure_row(self, deployment: Deployment, advisory_id: str) -> dict:
        advisory = self.advisories[advisory_id]
        exposure = deployment.exposures[advisory_id]
        return {
            "deployment_id": deployment.deployment_id,
            "advisory_id": advisory_id,
            "package": advisory.package,
            "version": format_version(deployment.packages[advisory.package]),
            "opened_day": exposure.opened_day,
            "fix_by": exposure.fix_by,
            "exploited": advisory.exploited_day is not None,
            "overdue": self.max_day > exposure.fix_by,
        }

    def summary(self) -> dict:
        day = self.max_day
        opened = overdue = exploited = risk = 0
        for fix_by, (count, flagged, base) in self._totals.items():
            opened += count
            exploited += flagged
            if day > fix_by:
                overdue += count
                base *= OVERDUE_FACTOR
            risk += base
        return {"day": day, "open_exposures": opened, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}
