"""The fleet and its rules (spec §3–§11; stage 2: ecosystems, yanks, freezes; stage 3:
requirements between releases and the `via` of an exposure; stage 4: amendments, late scans
and accepted risk).

A package is its ecosystem and its name. A version keeps the text it was written in and the
key that places it in its ecosystem's order; equal keys are the same version, so every
comparison and lookup goes by key and every record shows the text.

Everything here is deterministic: no clock and no randomness, so replaying the same requests
rebuilds the same state. Calls are not thread-safe; the HTTP shell serialises them.
Every mutating method makes all its state checks before it changes anything.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from typing import NamedTuple

from .acceptances import Acceptances
from .core import ApiError, Caller
from .history import History, Scan
from .rules import (EXPLOITED_FACTOR, OVERDUE_FACTOR, fix_by_day, in_ranges,  # noqa: F401
                    weight)
from .versions import is_id

Package = tuple[str, str]  # (ecosystem, name)


class Version(NamedTuple):
    """A version as one request wrote it."""
    key: tuple  # versions.order(ecosystem, text)
    text: str


Range = tuple["Version | None", "Version | None"]  # (introduced, fixed)


class Requirement(NamedTuple):
    """What a release requires of another package of its ecosystem, bounds as published."""
    package: Package
    introduced: Version | None
    fixed: Version | None

    def holds(self, key: tuple) -> bool:
        """Whether the version with `key` is inside the required range."""
        return ((self.introduced is None or key >= self.introduced.key)
                and (self.fixed is None or key < self.fixed.key))

    def record(self) -> dict:
        return {"package": self.package[1],
                "range": {"introduced": None if self.introduced is None else
                          self.introduced.text,
                          "fixed": None if self.fixed is None else self.fixed.text}}


def label(package: Package) -> str:
    return f"{package[0]} {package[1]}"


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


class Exposure(NamedTuple):
    """An open exposure: the day it opened and its fix-by day as read today, which follows
    the advisory's severity. Its package and version are read from the advisory and the
    deployment."""
    opened_day: int
    fix_by: int


class Deployment:
    def __init__(self, deployment_id: str, team_id: str, criticality: int, windows: list[int]):
        self.deployment_id = deployment_id
        self.team_id = team_id
        self.criticality = criticality
        self.windows = windows
        self.packages: dict[Package, Version] = {}  # as the latest scan reported them
        # From the releases it runs, and so changed only by a scan:
        self.via: dict[Package, list[str]] = {}  # package -> the top-level packages reaching it
        # package -> (the running package that requires it, the requirement)
        self.dependents: dict[Package, list[tuple[Package, Requirement]]] = {}
        self.freezes: list[tuple[int, int]] = []  # (from, until), both frozen
        self.last_scan_day: int | None = None
        self.exposures: dict[str, Exposure] = {}  # advisory_id -> open exposure
        self.advisory_order: list[str] = []  # the keys of `exposures`, sorted
        self.ecosystem_order: dict[str, list[str]] = {}  # the same, for one ecosystem
        # The same exposures grouped: package -> {advisory_id: Exposure}. No empty groups.
        self.exposures_by_package: dict[Package, dict[str, Exposure]] = {}

    def in_window(self, day: int) -> bool:
        return day % 7 in self.windows

    def is_frozen(self, day: int) -> bool:
        return any(start <= day <= until for start, until in self.freezes)

    def open(self, advisory: Advisory, day: int) -> None:
        exposure = Exposure(day, fix_by_day(day, advisory.severity))
        self.exposures[advisory.advisory_id] = exposure
        self.exposures_by_package.setdefault(advisory.package, {})[
            advisory.advisory_id] = exposure
        insort(self.advisory_order, advisory.advisory_id)
        insort(self.ecosystem_order.setdefault(advisory.package[0], []), advisory.advisory_id)

    def close(self, advisory: Advisory) -> None:
        del self.exposures[advisory.advisory_id]
        group = self.exposures_by_package[advisory.package]
        del group[advisory.advisory_id]
        if not group:
            del self.exposures_by_package[advisory.package]
        for order_ in (self.advisory_order, self.ecosystem_order[advisory.package[0]]):
            del order_[bisect_left(order_, advisory.advisory_id)]

    def record(self) -> dict:
        return {
            "deployment_id": self.deployment_id,
            "team_id": self.team_id,
            "criticality": self.criticality,
            "windows": list(self.windows),
            "packages": [{"ecosystem": package[0], "package": package[1],
                          "version": self.packages[package].text}
                         for package in sorted(self.packages)],
            "last_scan_day": self.last_scan_day,
        }


class Advisory:
    def __init__(self, advisory_id: str, package: Package, ranges: tuple[Range, ...],
                 severity: int, likelihood: int, published_day: int):
        self.advisory_id = advisory_id
        self.package = package
        self.ranges = ranges
        self.severity = severity
        self.likelihood = likelihood
        self.published_day = published_day
        self.exploited_day: int | None = None
        self.amended_day: int | None = None
        self.withdrawn_day: int | None = None

    def covers(self, key: tuple) -> bool:
        """A withdrawn advisory covers nothing; it keeps its last ranges to show them."""
        return self.withdrawn_day is None and in_ranges(key, self.ranges)

    def record(self) -> dict:
        def spelled(version: Version | None) -> str | None:
            return None if version is None else version.text

        return {
            "advisory_id": self.advisory_id,
            "ecosystem": self.package[0],
            "package": self.package[1],
            "ranges": [{"introduced": spelled(low), "fixed": spelled(high)}
                       for low, high in self.ranges],
            "severity": self.severity,
            "likelihood": self.likelihood,
            "published_day": self.published_day,
            "exploited_day": self.exploited_day,
            "amended_day": self.amended_day,
            "withdrawn_day": self.withdrawn_day,
        }


class Fleet:
    """All the state of the service, as made by one `POST /_test/reset`."""

    def __init__(self) -> None:
        self.max_day = 0  # the highest accepted day; the HTTP shell raises it
        self.seq = 0  # orders the requests of one day (D34)
        # The fleet over time. Its `floor` is the earliest `as_of`, raised by an import of
        # an older stage.
        self.history = History()
        # No scan or `known` may be before this day: what an import left unrecorded (§13).
        self.import_floor = 0
        self.acceptances = Acceptances()
        self.deployments: dict[str, Deployment] = {}
        self.deployment_ids: list[str] = []  # sorted
        self.releases: dict[Package, list[Version]] = {}  # oldest first, text as released
        self._released: dict[tuple[Package, tuple], Version] = {}  # the same, by key
        self._yanked: set[tuple[Package, tuple]] = set()
        # What each release requires; releases that require nothing have no entry.
        self._requires: dict[tuple[Package, tuple], tuple[Requirement, ...]] = {}
        # package -> {key: the advisories containing it}; a publish drops its package.
        self._covering: dict[Package, dict[tuple, tuple[Advisory, ...]]] = {}
        self.advisories: dict[str, Advisory] = {}
        self.advisories_by_package: dict[Package, list[Advisory]] = {}
        self.deployments_by_package: dict[Package, set[str]] = {}  # who runs a package now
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
        for deployment_id in fleet.deployment_ids:
            fleet.history.add_deployment(fleet.deployments[deployment_id])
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

    def release(self, package: Package, version: Version,
                requires: tuple[Requirement, ...] = ()) -> None:
        if (package, version.key) in self._released:
            raise ApiError(409, "already_released",
                           f"{label(package)} {version.text} is already released")
        self._released[package, version.key] = version
        insort(self.releases.setdefault(package, []), version)  # keys differ: text unused
        if requires:
            self._requires[package, version.key] = requires

    def requirements(self, package: Package, key: tuple) -> tuple[Requirement, ...]:
        """What the release that is the version with `key` requires."""
        return self._requires.get((package, key), ())

    def released(self, package: Package, key: tuple) -> Version | None:
        """The release that is the version with `key`, or None."""
        return self._released.get((package, key))

    def yank(self, package: Package, version: Version) -> Version:
        """Withdraw a release from plans; returns it as it was released."""
        release = self.released(package, version.key)
        if release is None:
            raise ApiError(409, "unknown_release",
                           f"{label(package)} {version.text} has not been released")
        if (package, release.key) in self._yanked:
            raise ApiError(409, "already_yanked",
                           f"{label(package)} {release.text} is already yanked")
        self._yanked.add((package, release.key))
        return release

    def is_yanked(self, package: Package, key: tuple) -> bool:
        return (package, key) in self._yanked

    def covering(self, package: Package, key: tuple) -> tuple[Advisory, ...]:
        """The advisories whose ranges contain the version of `package` with `key`."""
        known = self._covering.setdefault(package, {})
        found = known.get(key)
        if found is None:
            found = known[key] = tuple(
                advisory for advisory in self.advisories_by_package.get(package, ())
                if advisory.covers(key))
        return found

    def _next(self) -> int:
        self.seq += 1
        return self.seq

    def publish(self, advisory_id: str, package: Package, ranges: tuple[Range, ...],
                severity: int, likelihood: int, day: int) -> Advisory:
        if advisory_id in self.advisories:
            raise ApiError(409, "already_exists", "that advisory_id is already published")
        advisory = Advisory(advisory_id, package, ranges, severity, likelihood, day)
        self.advisories[advisory_id] = advisory
        self.advisories_by_package.setdefault(package, []).append(advisory)
        self._covering.pop(package, None)
        self.history.advisory_changed(advisory, day, self._next())
        contains: dict[tuple, bool] = {}  # many deployments run the same version
        for deployment_id in self.deployments_by_package.get(package, ()):
            deployment = self.deployments[deployment_id]
            key = deployment.packages[package].key
            if key not in contains:
                contains[key] = advisory.covers(key)
            if contains[key]:
                self._open(deployment, advisory, day)
                self.history.opened(deployment_id, advisory_id, day)
        return advisory

    def advisory(self, advisory_id: str) -> Advisory:
        found = self.advisories.get(advisory_id)
        if found is None:
            raise not_found("no such advisory")
        return found

    def _standing(self, advisory_id: str) -> Advisory:
        """An advisory that may still be changed."""
        advisory = self.advisory(advisory_id)
        if advisory.withdrawn_day is not None:
            raise ApiError(409, "withdrawn", "that advisory is withdrawn")
        return advisory

    def amend(self, advisory_id: str, ranges: tuple[Range, ...] | None,
              severity: int | None, day: int) -> Advisory:
        """New ranges, a new severity, or both, from this moment on."""
        advisory = self._standing(advisory_id)
        self._revise(advisory, day,
                     advisory.ranges if ranges is None else ranges,
                     advisory.severity if severity is None else severity, False)
        advisory.amended_day = day
        return advisory

    def withdraw(self, advisory_id: str, day: int) -> Advisory:
        """From this moment on the advisory exposes nothing."""
        advisory = self._standing(advisory_id)
        self._revise(advisory, day, advisory.ranges, advisory.severity, True)
        return advisory

    def _revise(self, advisory: Advisory, day: int, ranges: tuple[Range, ...], severity: int,
                withdrawn: bool) -> None:
        """Change what an advisory covers or weighs, and with it the exposures of every
        deployment that runs its package now."""
        advisory_id, package = advisory.advisory_id, advisory.package
        running = [self.deployments[d] for d in self.deployments_by_package.get(package, ())]
        # Taken out and put back, so that the totals follow the severity and fix-by day.
        opened = {}
        for deployment in running:
            exposure = deployment.exposures.get(advisory_id)
            if exposure is not None:
                opened[deployment.deployment_id] = exposure.opened_day
                self._close(deployment, advisory_id)
        advisory.ranges, advisory.severity = ranges, severity
        if withdrawn:
            advisory.withdrawn_day = day
            self.advisories_by_package[package].remove(advisory)
        self._covering.pop(package, None)
        self.history.advisory_changed(advisory, day, self._next())
        for deployment in running:
            deployment_id = deployment.deployment_id
            if advisory.covers(deployment.packages[package].key):
                self._open(deployment, advisory, opened.get(deployment_id, day))
                if deployment_id not in opened:
                    self.history.opened(deployment_id, advisory_id, day)
            elif deployment_id in opened:
                self.history.closed(deployment_id, advisory_id, day)

    def flag_exploited(self, advisory_id: str, day: int,
                       since: int | None = None) -> Advisory:
        """Exploited from `since`, or from the flag's own day."""
        advisory = self.advisory(advisory_id)
        if advisory.exploited_day is not None:
            raise ApiError(409, "already_exploited", "that advisory is already flagged")
        self._standing(advisory_id)
        if since is not None and since < advisory.published_day:
            raise ApiError(409, "before_publication",
                           "since is before the advisory was published")
        exposed = [deployment for deployment in
                   (self.deployments[d] for d in
                    self.deployments_by_package.get(advisory.package, ()))
                   if advisory_id in deployment.exposures]
        for deployment in exposed:
            self._count(deployment, advisory_id, -1)
        advisory.exploited_day = day if since is None else since
        for deployment in exposed:
            self._count(deployment, advisory_id, 1)
        self.history.flagged(advisory_id, max(self.max_day, day), advisory.exploited_day)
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
        """The deployments a plan for `day` may upgrade, in deployment_id order: `day` is in
        their windows and they are not frozen."""
        return [deployment for deployment in map(self.deployments.__getitem__,
                                                 self.deployment_ids)
                if deployment.in_window(day) and not deployment.is_frozen(day)]

    def freeze(self, deployment_id: str, team_id: str | None, start: int, until: int) -> None:
        """No plan upgrades the deployment from day `start` to day `until`."""
        self.deployment(deployment_id, team_id).freezes.append((start, until))

    def scan(self, deployment_id: str, packages: dict[Package, Version],
             day: int) -> Deployment:
        """Record what a deployment was found running on `day`, and bring its exposures, and
        for a late scan its past, into line (§1, §9, stage 4 "Late scans")."""
        deployment = self.deployment(deployment_id)
        for package, version in packages.items():
            if (package, version.key) not in self._released:
                raise ApiError(409, "unknown_release",
                               f"{label(package)} {version.text} has not been released")
        packages = dict(packages)
        seq = self._next()
        if day >= self.max_day:
            self._scan_now(deployment, packages, seq, day)
        else:
            self._scan_late(deployment, packages, seq, day)
        return deployment

    def _run(self, deployment: Deployment, packages: dict[Package, Version]) -> None:
        """The deployment runs `packages` from here on."""
        deployment_id, before = deployment.deployment_id, deployment.packages
        for package in before:
            if package not in packages:
                self.deployments_by_package[package].discard(deployment_id)
        for package in packages:
            if package not in before:
                self.deployments_by_package.setdefault(package, set()).add(deployment_id)
        deployment.packages = packages
        self._follow_requirements(deployment)

    def _scan_now(self, deployment: Deployment, packages: dict[Package, Version], seq: int,
                  day: int) -> None:
        """A scan later than everything known. A deployment's exposures to a package are
        always the advisories covering the version it runs, so only packages that changed
        are looked at."""
        deployment_id, before = deployment.deployment_id, deployment.packages
        removed = [package for package in before if package not in packages]
        changed = [(package, version) for package, version in packages.items()
                   if before.get(package) != version]
        closed: list[str] = []
        opened: list[str] = []
        for package in removed:
            closed += deployment.exposures_by_package.get(package, ())
        for package, version in changed:
            holding = self.covering(package, version.key)
            held = deployment.exposures_by_package.get(package, {})
            closed += [a for a in held if self.advisories[a] not in holding]
            opened += [a.advisory_id for a in holding if a.advisory_id not in held]
        for advisory_id in closed:
            self._close(deployment, advisory_id)
            self.history.closed(deployment_id, advisory_id, day)
        self._run(deployment, packages)
        deployment.last_scan_day = day
        for advisory_id in opened:
            self._open(deployment, self.advisories[advisory_id], day)
            self.history.opened(deployment_id, advisory_id, day)
        self.history.scanned(deployment_id, Scan(day, seq, day, packages, deployment.via))

    def _scan_late(self, deployment: Deployment, packages: dict[Package, Version], seq: int,
                   day: int) -> None:
        """A scan of an earlier day. It holds only until the deployment's next scan; the
        history works out what that does to the exposures, then and since."""
        latest = deployment.last_scan_day is None or day >= deployment.last_scan_day
        if latest:  # nothing was scanned after it, so this is what runs now
            self._run(deployment, packages)
            deployment.last_scan_day = day
            via = deployment.via
        else:
            via = self._via_of(packages)[0]
        opened = self.history.late_scan(
            deployment.deployment_id, Scan(day, seq, self.max_day, packages, via))
        for advisory_id in [a for a, exposure in deployment.exposures.items()
                            if opened.get(a) != exposure.opened_day]:
            self._close(deployment, advisory_id)
        for advisory_id in sorted(opened.keys() - deployment.exposures.keys()):
            self._open(deployment, self.advisories[advisory_id], opened[advisory_id])

    # ---- requirements (stage 3) ----------------------------------------------------------

    def _follow_requirements(self, deployment: Deployment) -> None:
        """Recompute `dependents` and `via` for what the deployment now runs."""
        deployment.via, deployment.dependents = self._via_of(deployment.packages)

    def _via_of(self, running: dict[Package, Version]) -> tuple[dict, dict]:
        """(via, dependents) of a running set.

        A package is top-level when no other running package requires it, whether or not the
        requirement holds; `via` names the top-level packages that reach a package along
        requirements between running packages."""
        requires: dict[Package, list[Package]] = {}
        dependents: dict[Package, list[tuple[Package, Requirement]]] = {}
        for package, version in running.items():
            for requirement in self._requires.get((package, version.key), ()):
                if requirement.package in running:
                    requires.setdefault(package, []).append(requirement.package)
                    dependents.setdefault(requirement.package, []).append(
                        (package, requirement))
        if not dependents:  # every package is top-level and reaches only itself
            return {package: [package[1]] for package in running}, dependents
        # Bit i of a mask stands for the i-th top-level package by name. Masks are passed
        # along the requirements until none grows, which also settles cycles.
        tops = sorted((package for package in running if package not in dependents),
                      key=lambda package: package[1])
        masks = dict.fromkeys(running, 0)
        for bit, top in enumerate(tops):
            masks[top] = 1 << bit
        waiting = list(tops)
        while waiting:
            package = waiting.pop()
            for required in requires.get(package, ()):
                grown = masks[required] | masks[package]
                if grown != masks[required]:
                    masks[required] = grown
                    waiting.append(required)
        names: dict[int, list[str]] = {}
        for mask in masks.values():
            if mask not in names:
                # A name is listed once: the same name in two ecosystems never meets here,
                # since requirements stay inside one ecosystem.
                names[mask] = sorted({top[1] for bit, top in enumerate(tops)
                                      if mask >> bit & 1})
        return {package: names[mask] for package, mask in masks.items()}, dependents

    def upgrade_set_allowed(self, deployment: Deployment, upgrades: dict[Package, Version],
                            day: int) -> bool:
        """Rule 3 for `upgrades`, all of one deployment's upgrades in the plan of `day`: its
        window, no freeze, each package run and moved to a strictly newer release that is not
        yanked, and afterwards every requirement of an upgraded package and every
        requirement on one holds."""
        if not deployment.in_window(day) or deployment.is_frozen(day):
            return False
        running = deployment.packages
        for package, version in upgrades.items():
            current = running.get(package)
            release = (package, version.key)
            if (current is None or version.key <= current.key
                    or release not in self._released or release in self._yanked):
                return False
            for requirement in self._requires.get(release, ()):
                target = upgrades.get(requirement.package) or running.get(requirement.package)
                if target is None or not requirement.holds(target.key):
                    return False
            # What else requires it; an upgraded one is judged by its new release above.
            for dependent, requirement in deployment.dependents.get(package, ()):
                if dependent not in upgrades and not requirement.holds(version.key):
                    return False
        return True

    def change(self, deployment_id: str, criticality: int | None,
               windows: list[int] | None, day: int) -> Deployment:
        deployment = self.deployment(deployment_id)
        if criticality is not None:
            for advisory_id in deployment.exposures:
                self._count(deployment, advisory_id, -1)
            deployment.criticality = criticality
            for advisory_id in deployment.exposures:
                self._count(deployment, advisory_id, 1)
        if windows is not None:
            deployment.windows = list(windows)
        self.history.changed(deployment, day)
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

    def _listed(self, team_id: str | None, deployment_id: str | None) -> list[str]:
        """The deployments an exposure list covers, sorted. A `deployment_id` that is unknown,
        or another team's to a team, is 404."""
        if deployment_id is not None:
            return [self.deployment(deployment_id, team_id).deployment_id]
        if team_id is not None:
            return self._team_deployments.get(team_id, [])
        return self.deployment_ids

    # ---- accepted risk (stage 4) ---------------------------------------------------------

    def is_exposed(self, deployment_id: str, advisory_id: str) -> bool:
        """Whether the deployment has an open exposure to the advisory now."""
        return advisory_id in self.deployments[deployment_id].exposures

    # ---- reading the past (stage 3; `known`: stage 4) ------------------------------------

    def exposures_at(self, as_of: int, known: int | None, team_id: str | None,
                     deployment_id: str | None, after: tuple[str, str] | None, limit: int,
                     ecosystem: str | None = None) -> tuple[list[dict], bool]:
        """`exposures_page` for day `as_of`, as known at the end of day `known`."""
        return self.history.exposures_at(
            as_of, known, self._listed(team_id, deployment_id), after, limit, ecosystem,
            self.acceptances.accepted_until)

    def summary_at(self, as_of: int, known: int | None = None) -> dict:
        if as_of == self.max_day:  # today as known today, which the running totals hold
            return self.summary()
        accepted = {(row[0], row[1]) for row in self.acceptances.accepted_on(as_of)}
        return self.history.summary_at(as_of, known, accepted)

    def deployment_at(self, deployment_id: str, as_of: int) -> dict:
        return self.history.deployment_at(deployment_id, as_of)

    def exposures_page(self, team_id: str | None, deployment_id: str | None,
                       after: tuple[str, str] | None, limit: int,
                       ecosystem: str | None = None) -> tuple[list[dict], bool]:
        """Up to `limit` open exposures in (deployment_id, advisory_id) order that sort after
        `after`, and whether more follow. `team_id` restricts them to that team's and
        `ecosystem` to the packages of that ecosystem."""
        ids = self._listed(team_id, deployment_id)
        rows: list[dict] = []
        for at in range(bisect_left(ids, after[0]) if after else 0, len(ids)):
            deployment = self.deployments[ids[at]]
            order = deployment.advisory_order if ecosystem is None else \
                deployment.ecosystem_order.get(ecosystem, [])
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
        accepted = self.acceptances.accepted_until(deployment.deployment_id, advisory_id,
                                                   self.max_day)
        return {
            "deployment_id": deployment.deployment_id,
            "advisory_id": advisory_id,
            "ecosystem": advisory.package[0],
            "package": advisory.package[1],
            "version": deployment.packages[advisory.package].text,
            "via": list(deployment.via[advisory.package]),
            "opened_day": exposure.opened_day,
            "fix_by": exposure.fix_by,
            "exploited": advisory.exploited_day is not None,
            "overdue": accepted is None and self.max_day > exposure.fix_by,
            "accepted_until": accepted,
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
        # An accepted exposure stays open, but is not overdue and weighs nothing.
        for deployment_id, advisory_id, _ in self.acceptances.accepted_on(day):
            deployment = self.deployments[deployment_id]
            exposure = deployment.exposures.get(advisory_id)
            if exposure is not None:
                advisory = self.advisories[advisory_id]
                overdue -= day > exposure.fix_by
                risk -= weight(deployment.criticality, advisory.severity,
                               advisory.exploited_day, day, exposure.fix_by)
        return {"day": day, "open_exposures": opened, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}
