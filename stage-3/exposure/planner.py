"""Which upgrades to make on a day (spec §10, stage 2 "Plans", stage 3 "Plans"): the ones that
take the most risk off the fleet.

What a plan pays for is slots: a `plain` upgrade has one to itself, while the upgrades of one
`wren`, `heron` or `crane` package to one release share one. And what a plan may move together
is bounded by requirements: after a deployment's upgrades, every requirement of and on an
upgraded package holds (`bundles.py`).

So the plan ranks **bundles**, the smallest set of upgrades of a deployment that closes an
exposure and that rule 3 allows, joined across the deployments that would take the same one:

* **Value.** The weight (§11) of the exposures the bundle closes, averaged over the next
  `LOOK_DAYS` days so that a fix-by day about to pass already counts, less the weight of any
  exposure its releases would open.
* **Price.** The slots it needs that the plan has not already paid for. Bundles are taken by
  value for each slot, and one already paid for in full costs nothing.
* **Waiting.** A deployment whose next window is days away keeps its risk until then. When a
  bundle is worth more for each slot than the last one a week of plans would reach, that
  difference counts again for the days its deployments would wait.
* **Riders.** Once a release is paid for, every other deployment that may take it today does,
  unless that would open more weight than it closes.

A plan that is still short of `slots` then searches every open exposure again for any set that
fits, so it is short only when there is none (rule 4). Slots still free go to moving old
versions, on the most critical deployments and most advised packages first, to releases no
advisory covers. Yanked releases are never targets and frozen deployments are left alone.

The plan is a function of the fleet and the day: no clock, no randomness, ties broken by
package, release and deployment_id.
"""
from __future__ import annotations

import heapq

from .bundles import Package, Site
from .domain import EXPLOITED_FACTOR, OVERDUE_FACTOR, Fleet

LOOK_DAYS = 14      # days an exposure's weight is averaged over
WAIT_WEIGHT = 2     # what each further day of waiting for a window is worth
MOST_BEHIND = 4     # releases behind that still count towards moving an old version
MOST_TARGETS = 6    # releases of an exposed package weighed against each other
LONGEST_WAIT = 14   # days a deployment can be waited for, windows and freezes together
LARGEST_BUNDLE = 30  # upgrades of one deployment looked for in one search
OWN_SLOT = "plain"  # the ecosystem whose upgrades never share a slot


def requirements(fleet: Fleet, name, release) -> list:
    """(required package, introduced key or None, fixed key or None) of a release."""
    return [(wanted.package, wanted.introduced and wanted.introduced.key,
             wanted.fixed and wanted.fixed.key)
            for wanted in fleet.requirements(name, release.key)]


class Catalog(dict):
    """package -> `Package`, made when first asked for; None for a package never released."""

    def __init__(self, fleet: Fleet):
        super().__init__()
        self.fleet = fleet
        self.options: dict = {}     # (package, running release, bounds) -> Site.options

    def __missing__(self, name):
        fleet = self.fleet
        releases = fleet.releases.get(name)
        found = None
        if releases:
            found = Package(name, releases, fleet.advisories_by_package.get(name, []),
                            {i for i, release in enumerate(releases)
                             if fleet.is_yanked(name, release.key)},
                            lambda release: requirements(fleet, name, release))
        self[name] = found
        return found

    def get(self, name, default=None):
        return self[name] or default


def _taken(upgrades: list[dict]) -> int:
    """The slots a plan's upgrades take."""
    shared = {(u["ecosystem"], u["package"], u["version"]) for u in upgrades
              if u["ecosystem"] != OWN_SLOT}
    return len(shared) + sum(u["ecosystem"] == OWN_SLOT for u in upgrades)


def _wait(deployment, day: int) -> int:
    """Days until a plan may upgrade the deployment again."""
    return next((gap for gap in range(1, LONGEST_WAIT)
                 if deployment.in_window(day + gap) and not deployment.is_frozen(day + gap)),
                LONGEST_WAIT)


class Planner:
    """One day's plan as it is being made."""

    def __init__(self, fleet: Fleet, day: int, slots: int):
        self.fleet, self.day, self.slots = fleet, day, slots
        self.catalog = Catalog(fleet)
        self.urgency = {
            advisory_id: advisory.severity * (
                EXPLOITED_FACTOR
                if advisory.exploited_day is not None and advisory.exploited_day <= day else 1)
            for advisory_id, advisory in fleet.advisories.items()}
        self.weights = self._weights()
        self.margin = self._margin()
        self.used = 0
        self.paid: set = set()       # (package, release index) of shared upgrades
        self.chosen: dict = {}       # deployment_id -> {package: release index}
        self.sites: dict = {}        # deployment_id -> Site, for those that may be upgraded
        self.waits: dict = {}
        self.criticality: dict = {}
        for deployment in fleet.deployments_in_window(day):
            deployment_id = deployment.deployment_id
            running = {name: self.catalog[name].index(release.key)
                       for name, release in deployment.packages.items()}
            self.sites[deployment_id] = Site(running, self.catalog)
            self.waits[deployment_id] = _wait(deployment, day)
            self.criticality[deployment_id] = deployment.criticality
            self.chosen[deployment_id] = {}

    # ---- what things are worth ---------------------------------------------------------

    def _weights(self) -> dict:
        """deployment_id -> {package: {advisory_id: weight over the next LOOK_DAYS days}}."""
        horizon = self.day + LOOK_DAYS - 1
        found = {}
        for deployment_id, deployment in self.fleet.deployments.items():
            packages: dict = {}
            criticality = deployment.criticality
            for advisory_id, (_, fix_by) in deployment.exposures.items():
                late = min(LOOK_DAYS, max(0, horizon - fix_by))
                package = self.fleet.advisories[advisory_id].package
                packages.setdefault(package, {})[advisory_id] = (
                    criticality * self.urgency[advisory_id]
                    * (LOOK_DAYS + (OVERDUE_FACTOR - 1) * late))
            found[deployment_id] = packages
        return found

    def _margin(self) -> int:
        """The value of the last slot that a week of plans, at last week's rate, would fill."""
        plans, day = self.fleet.plans, self.day
        made = [_taken(plans[d]) for d in range(day - 7, day) if d in plans]
        reach = (sum(made) + self.slots) * 7 // (len(made) + 1)
        values: dict = {}
        for deployment_id, packages in self.weights.items():
            for name, here in packages.items():
                group = (name, deployment_id) if name[0] == OWN_SLOT else name
                values[group] = values.get(group, 0) + sum(here.values())
        if reach >= len(values):
            return 0
        return heapq.nlargest(reach + 1, values.values())[reach]

    def worth(self, deployment_id: str, package: Package, mine: dict, now: int,
              then: int) -> int:
        """What a move from the releases covered by `now` to `then` closes, less what it
        opens."""
        value = 0
        for advisory_id, weight in mine.items():
            if not then & package.bit[advisory_id]:
                value += weight
        opened = then & ~now
        while opened:
            bit = opened & -opened
            opened ^= bit
            advisory = package.advisories[bit.bit_length() - 1]
            value -= (self.criticality[deployment_id] * self.urgency[advisory.advisory_id]
                      * LOOK_DAYS)
        return value

    def gain(self, deployment_id: str, name, index: int) -> int:
        """`worth` of moving one package of a deployment to the release at `index`."""
        package = self.catalog[name]
        return self.worth(deployment_id, package, self.weights[deployment_id].get(name, {}),
                          package.masks[self.sites[deployment_id].running[name]],
                          package.masks[index])

    def closes(self, deployment_id: str, name, index: int) -> int:
        """How many of the deployment's open exposures to `name` that release closes."""
        package = self.catalog[name]
        then = package.masks[index]
        return sum(not then & package.bit[a] for a in self.weights[deployment_id].get(name, ()))

    def price(self, name, index: int) -> int:
        """The slots an upgrade needs that the plan has not paid for."""
        return 0 if name[0] != OWN_SLOT and (name, index) in self.paid else 1

    # ---- taking upgrades ---------------------------------------------------------------

    def take(self, deployment_id: str, bundle: dict) -> None:
        for name, index in bundle.items():
            self.used += self.price(name, index)
            if name[0] != OWN_SLOT:
                self.paid.add((name, index))
            self.chosen[deployment_id][name] = index

    def fits(self, bundle: dict) -> bool:
        return sum(self.price(n, i) for n, i in bundle.items()) <= self.slots - self.used

    def joins(self, deployment_id: str, bundle: dict) -> dict | None:
        """The part of `bundle` still to add to a deployment, when rule 3 allows it."""
        have = self.chosen[deployment_id]
        if any(have.get(name, index) != index for name, index in bundle.items()):
            return None
        more = {name: index for name, index in bundle.items() if name not in have}
        if not more:
            return None
        if self.sites[deployment_id].violation({**have, **more}) is not None:
            return None
        return more

    # ---- bundles that close something --------------------------------------------------

    def best_bundle(self, deployment_id: str, name) -> tuple[int, dict] | None:
        """(value, upgrades) of the best way, for each slot, to close something of `name`."""
        site, best = self.sites[deployment_id], None
        package = self.catalog[name]
        mine = self.weights[deployment_id][name]
        running = package.masks[site.running[name]]
        everything = sum(package.bit[advisory_id] for advisory_id in mine)
        ranked = []
        for index in site.options(name):
            then = package.masks[index]
            if everything & ~then:      # it closes something
                ranked.append((-self.worth(deployment_id, package, mine, running, then),
                               then.bit_count(), -index))
        ranked.sort()
        tried = 0
        for worth, _, index in ranked:
            index = -index
            if site.free(name, index):
                bundle, value = {name: index}, -worth
            else:
                bundle = site.solve({name: index}, {}, LARGEST_BUNDLE, _one)
                if bundle is None:
                    continue
                value = sum(self.gain(deployment_id, n, i) for n, i in bundle.items())
            score = value / len(bundle)
            if best is None or score > best[0]:
                best = (score, value, bundle)
            tried += 1
            if len(bundle) == 1 or tried >= MOST_TARGETS:
                break
        return best[1:] if best else None

    def closing(self) -> None:
        """Take bundles by value for each slot until none that closes anything fits."""
        groups: dict = {}       # (deployment for plain or "", upgrades) -> [value, wait, ids]
        for deployment_id, site in self.sites.items():
            for name in self.weights[deployment_id]:
                if name not in site.running:
                    continue
                found = self.best_bundle(deployment_id, name)
                if found is None:
                    continue
                value, bundle = found
                alone = deployment_id if name[0] == OWN_SLOT else ""
                key = (alone, tuple(sorted(bundle.items())))
                group = groups.setdefault(key, [0, 0, []])
                if deployment_id in group[2]:
                    continue
                group[0] += value
                group[1] += value * (self.waits[deployment_id] - 1)
                group[2].append(deployment_id)

        holding: dict = {}      # (package, release index) -> the groups that need it
        for key in groups:
            for item in key[1]:
                holding.setdefault(item, []).append(key)
        queue: list = []

        def offer(key) -> None:
            value, waiting, _ = groups[key]
            price = sum(self.price(n, i) for n, i in key[1])
            if not price:
                heapq.heappush(queue, (0, -value, key, price))
                return
            each = value / price
            if value > 0:
                each += WAIT_WEIGHT * max(0.0, each - self.margin) * waiting / value
            heapq.heappush(queue, (1, -each, key, price))

        for key in groups:
            offer(key)
        taken: set = set()
        while queue:
            _, _, key, price = heapq.heappop(queue)
            if key in taken or price != sum(self.price(n, i) for n, i in key[1]):
                continue
            if price > self.slots - self.used:
                continue
            bundle = dict(key[1])
            before = set(self.paid)
            for deployment_id in groups[key][2]:
                more = self.joins(deployment_id, bundle)
                if more is None or not self.fits(more):
                    continue
                self.take(deployment_id, more)
                taken.add(key)
            for item in self.paid - before:
                for other in holding.get(item, ()):
                    if other not in taken:
                        offer(other)

    def riders(self) -> None:
        """Releases already paid for go to everything else that may take them."""
        paid: dict = {}
        for name, index in self.paid:
            paid.setdefault(name, []).append(index)
        for deployment_id, site in self.sites.items():
            for name, running in site.running.items():
                if name not in paid or name in self.chosen[deployment_id]:
                    continue
                for index in sorted(paid[name], reverse=True):
                    if index <= running:
                        break
                    package = self.catalog[name]
                    free = not package.masks[index] & ~package.masks[running]
                    if not free and self.gain(deployment_id, name, index) <= 0:
                        continue
                    if self.joins(deployment_id, {name: index}):
                        self.take(deployment_id, {name: index})
                        break

    def complete(self) -> None:
        """Rule 4: while slots are left, add any set that would still close an exposure."""
        added = True
        while added and self.used < self.slots:
            added = False
            for deployment_id, site in self.sites.items():
                for name in self.weights[deployment_id]:
                    have = self.chosen[deployment_id]
                    if name not in site.running or name in have:
                        continue
                    for index in site.options(name):
                        if not self.closes(deployment_id, name, index):
                            continue
                        bundle = site.solve({name: index}, have, self.slots - self.used,
                                            self.price)
                        if bundle is not None:
                            self.take(deployment_id, bundle)
                            added = True
                            break

    def move_on(self) -> None:
        """Spend slots still free on releases that no advisory covers."""
        groups: dict = {}       # (package, index, deployment for plain or "") -> [score, ids]
        for deployment_id, site in self.sites.items():
            for name, running in site.running.items():
                if name in self.chosen[deployment_id] or name in self.weights[deployment_id]:
                    continue
                package = self.catalog[name]
                if package.clean <= running:
                    continue
                behind = min(MOST_BEHIND, len(package.releases) - 1 - running)
                score = (self.criticality[deployment_id] * (1 + len(package.advisories))
                         * behind)
                alone = deployment_id if name[0] == OWN_SLOT else ""
                group = groups.setdefault((name, package.clean, alone), [0, []])
                group[0] += score
                group[1].append(deployment_id)
        for key in sorted(groups, key=lambda k: (-groups[k][0], k)):
            name, index, _ = key
            for deployment_id in groups[key][1]:
                if self.price(name, index) > self.slots - self.used:
                    continue
                if self.joins(deployment_id, {name: index}):
                    self.take(deployment_id, {name: index})

    def upgrades(self) -> list[dict]:
        return [{"deployment_id": deployment_id, "ecosystem": name[0], "package": name[1],
                 "version": self.catalog[name].releases[index].text}
                for deployment_id, bundle in self.chosen.items()
                for name, index in sorted(bundle.items())]


def _one(_name, _index) -> int:
    return 1


def plan(fleet: Fleet, day: int, slots: int) -> list[dict]:
    """Upgrades for `day` taking at most `slots` slots, keeping rules 3 and 4 as stage 3 gives
    them. Changes nothing."""
    if slots <= 0:
        return []
    planner = Planner(fleet, day, slots)
    planner.closing()
    planner.riders()
    planner.complete()
    planner.move_on()
    return planner.upgrades()
