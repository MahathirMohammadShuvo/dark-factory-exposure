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
fits, so it is short only when there is none (rule 4).

**The time guard (D32).** The whole `POST /plans` must answer within 1 s (§2), and finding a
set can take exponential time, so the plan watches the clock:

* `RANKING_UNTIL` seconds after it was begun, the ranking searches for no new sets: what is left
  is ranked from upgrades that need nothing else and from sets already found.
* `RULE_4_UNTIL` seconds after it was begun, the rule-4 search stops searching tangles of more
  than `bundles.SEARCHED_IN_FULL` (8) packages tied by requirements. It still adds every upgrade
  that needs nothing else and every set already found that fits.
* `HARD_STOP` seconds after it was begun (D33), the plan stops adding upgrades altogether and
  answers with what it has, leaving the rest of the second for the answer to be written.

Deployments whose tangles are 8 packages or fewer are always searched to the end unless the hard
stop comes first. Past a limit, a set that the search had not reached can be missed, so a plan
may be short of its slots (rule 4) on a fleet far denser than the spec's examples; it is logged.

Slots still free go to moving old
versions, on the most critical deployments and most advised packages first, to releases no
advisory covers. Yanked releases are never targets and frozen deployments are left alone.

No randomness, ties broken by package, release and deployment_id. The clock only enters through
the time guard, which a fleet like the spec's examples never reaches; a plan once given is
recorded, so a replay does not make it again (D8).
"""
from __future__ import annotations

import gc
import heapq
import itertools
import sys
from time import perf_counter

from .bundles import SEARCHED_IN_FULL, Package, Site
from .domain import EXPLOITED_FACTOR, OVERDUE_FACTOR, Fleet
from .versions import order

LOOK_DAYS = 14      # days an exposure's weight is averaged over
WAIT_WEIGHT = 2     # what each further day of waiting for a window is worth
MOST_BEHIND = 4     # releases behind that still count towards moving an old version
MOST_TARGETS = 2    # releases of an exposed package weighed against each other
MOST_WEIGHED = 64   # releases of an exposed package looked at
LONGEST_WAIT = 14   # days a deployment can be waited for, windows and freezes together
LARGEST_BUNDLE = 30  # upgrades of one deployment looked for in one search
MOST_REFUSED = 4    # releases that no set can reach before an exposed package is left alone
ALLOWANCE = 800     # sets the ranking's searches look at between them
TOGETHER_ALLOWANCE = 3000  # and the joint searches before the exhaustive ones of rule 4
RANKING_UNTIL = 0.15    # seconds into a plan when the ranking stops
LEAST_RANKING = 0.04    # which it may go on for this long at least, however slow the machine
RULE_4_UNTIL = 0.22     # and when rule 4 stops searching large tangles (D32)
HARD_STOP = 0.45        # and when the plan stops adding upgrades altogether (D33)
MOST_RECALLED = 8       # sets remembered for a release, to try on other deployments
TRIED_WHEN_LATE = 2     # releases of a package tried against found sets once the time is up
TRUST_DAYS = 4          # how far back a team's last plan is looked for
TRUSTED = 100           # a team's chance of carrying an upgrade out is held in hundredths
OWN_SLOT = "plain"  # the ecosystem whose upgrades never share a slot
_cut_short = itertools.count(1)     # plans that a time limit has cut, since the start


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
        self.refused: set = set()   # searches that no set of upgrades answers
        self.solved: dict = {}      # searches and the set that answered each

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


def _trust(fleet: Fleet, day: int) -> dict:
    """team_id -> how likely, in hundredths, the team is to carry out an upgrade: the share of
    the latest plan's upgrades of its deployments that the scans now show (stage 4, "Upgrades
    that fail"). Counted with two successes to start from, so that a single failure, or a change
    reported late, says little; a team with no plan in `TRUST_DAYS` days is trusted again."""
    found: dict = {}
    for past in range(day - 1, day - 1 - TRUST_DAYS, -1):
        tally: dict = {}
        for upgrade in fleet.plans.get(past, ()):
            deployment = fleet.deployments[upgrade["deployment_id"]]
            team = deployment.team_id
            if team in found:
                continue
            running = deployment.packages.get((upgrade["ecosystem"], upgrade["package"]))
            count = tally.setdefault(team, [0, 0])
            count[1] += 1
            count[0] += (running is not None and
                         running.key >= order(upgrade["ecosystem"], upgrade["version"]))
        for team, (done, planned) in tally.items():
            found[team] = max(1, TRUSTED * (done + 2) // (planned + 2))
    return found


def _wait(deployment, day: int) -> int:
    """Days until a plan may upgrade the deployment again."""
    return next((gap for gap in range(1, LONGEST_WAIT)
                 if deployment.in_window(day + gap) and not deployment.is_frozen(day + gap)),
                LONGEST_WAIT)


class Planner:
    """One day's plan as it is being made."""

    def __init__(self, fleet: Fleet, day: int, slots: int):
        self.fleet, self.day, self.slots = fleet, day, slots
        self.begun = perf_counter()
        self.catalog = Catalog(fleet)
        self.urgency = {
            advisory_id: advisory.severity * (
                EXPLOITED_FACTOR
                if advisory.exploited_day is not None and advisory.exploited_day <= day else 1)
            for advisory_id, advisory in fleet.advisories.items()}
        self.trust = _trust(fleet, day)
        self.weights = self._weights()
        self.margin = self._margin()
        self.used = 0
        self.allowance = [ALLOWANCE]
        self.found: dict = {}        # searches already made, shared between deployments
        self.answers: dict = {}      # (package, release) -> sets found that hold it
        self.paid: set = set()       # (package, release index) of shared upgrades
        self.paid_of: dict = {}      # the same, package -> [release index]
        self.chosen: dict = {}       # deployment_id -> {package: release index}
        self.demands: dict = {}      # deployment_id -> {package: intervals chosen releases ask}
        self.sites: dict = {}        # deployment_id -> Site, made when first asked for
        self.open: dict = {}         # deployment_id -> Deployment, those that may be upgraded
        self.cut = False             # whether a time limit left something undone
        self.waits: dict = {}
        self.criticality: dict = {}
        # those likeliest to carry their upgrades out are served first
        for deployment in sorted(fleet.deployments_in_window(day),
                                 key=lambda d: -self.trust.get(d.team_id, TRUSTED)):
            deployment_id = deployment.deployment_id
            self.open[deployment_id] = deployment
            self.waits[deployment_id] = _wait(deployment, day)
            self.criticality[deployment_id] = (deployment.criticality
                                               * self.trust.get(deployment.team_id, TRUSTED))
            self.chosen[deployment_id] = {}
            self.demands[deployment_id] = {}
        self.stop_at = self.begun + HARD_STOP
        self.ranked_until = min(self.stop_at, max(self.begun + RANKING_UNTIL,
                                                  perf_counter() + LEAST_RANKING))

    def site(self, deployment_id: str) -> Site:
        found = self.sites.get(deployment_id)
        if found is None:
            packages = self.open[deployment_id].packages
            found = self.sites[deployment_id] = Site(
                {name: self.catalog[name].index(release.key)
                 for name, release in packages.items()}, self.catalog)
        return found

    def stopped(self) -> bool:
        """Whether the plan's time for adding upgrades is over (D33)."""
        if perf_counter() <= self.stop_at:
            return False
        self.cut = True
        return True

    # ---- what things are worth ---------------------------------------------------------

    def _weights(self) -> dict:
        """deployment_id -> {package: {advisory_id: weight over the next LOOK_DAYS days}}.

        This reads every open exposure of the fleet, so it does no more for each than it must:
        a full fleet has tens of thousands of them and the plan's time runs from before this.
        """
        day, urgency, trust = self.day, self.urgency, self.trust
        horizon = day + LOOK_DAYS - 1
        later = OVERDUE_FACTOR - 1
        # Stage 4: what is accepted on the plan's day weighs nothing until that runs out.
        accepted: dict = {}
        for deployment_id, advisory_id, until in self.fleet.acceptances.accepted_on(day):
            accepted.setdefault(deployment_id, {})[advisory_id] = until
        found = {}
        for deployment_id, deployment in self.fleet.deployments.items():
            packages: dict = {}
            criticality = deployment.criticality * trust.get(deployment.team_id, TRUSTED)
            for package, group in deployment.exposures_by_package.items():
                here = {}
                for advisory_id, (_, fix_by) in group.items():
                    value = criticality * urgency[advisory_id]
                    if fix_by >= horizon:
                        here[advisory_id] = value * LOOK_DAYS
                    else:
                        late = horizon - fix_by
                        here[advisory_id] = value * (
                            LOOK_DAYS + later * (late if late < LOOK_DAYS else LOOK_DAYS))
                packages[package] = here
            if deployment_id in accepted:
                self._leave_out(deployment, packages, accepted[deployment_id])
            found[deployment_id] = packages
        return found

    def _leave_out(self, deployment, packages: dict, accepted: dict) -> None:
        """Weigh a deployment's accepted exposures by the days left once that runs out; one
        accepted for as long as the plan looks ahead is not counted at all (rule 4 does not
        ask for it)."""
        criticality = (deployment.criticality
                       * self.trust.get(deployment.team_id, TRUSTED))
        horizon = self.day + LOOK_DAYS - 1
        for advisory_id, until in accepted.items():
            exposure = deployment.exposures.get(advisory_id)
            if exposure is None:
                continue
            package = self.fleet.advisories[advisory_id].package
            days = horizon - until
            if days <= 0:
                del packages[package][advisory_id]
                if not packages[package]:
                    del packages[package]
                continue
            late = min(days, max(0, horizon - exposure.fix_by))
            packages[package][advisory_id] = (
                criticality * self.urgency[advisory_id] * (days + (OVERDUE_FACTOR - 1) * late))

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
                          package.masks[self.site(deployment_id).running[name]],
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
        chosen, paid, catalog = self.chosen[deployment_id], self.paid, self.catalog
        for name, index in bundle.items():
            if name[0] == OWN_SLOT:
                self.used += 1
            elif (name, index) not in paid:
                self.used += 1
                paid.add((name, index))
                self.paid_of.setdefault(name, []).append(index)
            chosen[name] = index
            for required, start, end in catalog[name].needs(index, catalog):
                self.demands[deployment_id].setdefault(required, []).append((start, end))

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
        # What is already chosen holds together, so only what touches `more` needs a look.
        site, demands, catalog = self.site(deployment_id), self.demands[deployment_id], \
            self.catalog
        for name, index in more.items():
            if name in demands and any(
                    not start <= index < end for start, end in demands[name]):
                return None
            if site.free(name, index):
                continue
            for required, start, end in catalog[name].needs(index, catalog):
                there = more.get(required, have.get(required, site.running.get(required)))
                if there is None or not start <= there < end:
                    return None
            for holder in site.dependents.get(name, ()):
                if holder in more or holder in have:
                    continue
                for required, start, end in catalog[holder].needs(site.running[holder], catalog):
                    if required == name and not start <= index < end:
                        return None
        return more

    # ---- bundles that close something --------------------------------------------------

    def best_bundle(self, deployment_id: str, name) -> tuple[int, dict] | None:
        """(value, upgrades) of the best way, for each slot, to close something of `name`."""
        site, best = self.site(deployment_id), None
        package = self.catalog[name]
        mine = self.weights[deployment_id][name]
        clean = package.clean
        if clean > site.running[name] and site.free(name, clean):
            # Nothing covers it and nothing is in its way: no release does better.
            return sum(mine.values()), {name: clean}
        running = package.masks[site.running[name]]
        everything = sum(package.bit[advisory_id] for advisory_id in mine)
        ranked = []
        for index in site.options(name)[:MOST_WEIGHED]:
            then = package.masks[index]
            if everything & ~then:      # it closes something
                ranked.append((-self.worth(deployment_id, package, mine, running, then),
                               then.bit_count(), -index))
        ranked.sort()
        tried = refused = 0
        for worth, _, index in ranked:
            index = -index
            if site.free(name, index):
                bundle, value = {name: index}, -worth
            else:
                bundle = self.search(site, name, index)
                if bundle is None:
                    refused += 1
                    if refused >= MOST_REFUSED:
                        break
                    continue
                value = sum(self.gain(deployment_id, n, i) for n, i in bundle.items())
            score = value / len(bundle)
            if best is None or score > best[0]:
                best = (score, value, bundle)
            tried += 1
            if len(bundle) == 1 or tried >= MOST_TARGETS:
                break
        return best[1:] if best else None

    def late(self, seconds: float) -> bool:
        return perf_counter() > self.begun + seconds

    def remember(self, name, index: int, bundle: dict) -> None:
        known = self.answers.setdefault((name, index), [])
        if len(known) < MOST_RECALLED and bundle not in known:
            known.append(bundle)

    def search(self, site: Site, name, index: int) -> dict | None:
        """A smallest set of upgrades with `name` at `index`, on a deployment by itself. A set
        found for another deployment is taken when it holds here too, and deployments whose
        packages bound together run the same releases share a refusal."""
        running = site.running
        for bundle in self.answers.get((name, index), ()):
            if all(n in running and running[n] < i for n, i in bundle.items()) \
                    and site.violation(bundle) is None:
                return bundle
        if perf_counter() > self.ranked_until:
            return None
        key = (name, index, site.around(name))
        if key not in self.found:
            found = self.found[key] = site.solve({name: index}, {}, LARGEST_BUNDLE, _one,
                                                 self.allowance)
            if found is not None:
                self.remember(name, index, found)
        return self.found[key]

    def recall(self, deployment_id: str, name, index: int) -> dict | None:
        """What is left to add of a set already found, when it holds here and fits."""
        running = self.site(deployment_id).running
        for bundle in self.answers.get((name, index), ()):
            if all(n in running and running[n] < i for n, i in bundle.items()):
                more = self.joins(deployment_id, bundle)
                if more is not None and self.fits(more):
                    return more
        return None

    def closing(self) -> None:
        """Take bundles by value for each slot until none that closes anything fits."""
        groups: dict = {}       # (deployment for plain or "", upgrades) -> [value, wait, ids]
        for deployment_id in self.open:
            if perf_counter() > self.ranked_until:
                break       # what is left is filled, unranked, by `complete`
            site = self.site(deployment_id)
            moving: set = set()     # packages an earlier bundle of this deployment moves
            for name in self.weights[deployment_id]:
                if name not in site.running or name in moving:
                    continue
                found = self.best_bundle(deployment_id, name)
                if found is None:
                    continue
                value, bundle = found
                moving.update(bundle)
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
                if self.stopped():
                    return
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
        for deployment_id in self.open:
            if self.stopped():
                return
            site = self.site(deployment_id)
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

    def together(self) -> None:
        """While slots are left, mend all of a deployment's exposed packages in one search:
        one search does the work of many, and packages bound together move as one."""
        for deployment_id in self.open:
            if self.used >= self.slots or perf_counter() >= self.ranked_until:
                return
            site = self.site(deployment_id)
            have = self.chosen[deployment_id]
            asked = {}
            for name in self.weights[deployment_id]:
                if name in have or name not in site.running:
                    continue
                index = self.catalog[name].clean
                if index <= site.running[name]:
                    index = next((i for i in site.options(name)
                                  if self.closes(deployment_id, name, i)), None)
                if index is not None:
                    asked[name] = index
            if len(asked) > 1 and self.allowance[0] > 0:
                bundle = site.solve(asked, have, self.slots - self.used, self.price,
                                    self.allowance)
                if bundle is not None:
                    self.take(deployment_id, bundle)

    def complete(self) -> None:
        """Rule 4: while slots are left, add any set that would still close an exposure. The
        search is exhaustive, only sets that do not fit being passed over, until the time guard
        stops it for the large tangles (D32)."""
        added = True
        while added and self.used < self.slots:
            added = False
            for deployment_id in self.open:
                if self.stopped():
                    return
                site = self.site(deployment_id)
                have, demands = self.chosen[deployment_id], self.demands[deployment_id]
                for name, mine in self.weights[deployment_id].items():
                    if self.used >= self.slots:
                        return      # full: rule 4 asks for no more
                    if self.stopped():
                        return
                    if name in have or name not in site.running:
                        continue
                    if self.add_closing(deployment_id, site, name, mine, have, demands):
                        added = True

    def add_closing(self, deployment_id: str, site: Site, name, mine: dict, have: dict,
                    demands: dict) -> bool:
        """Put on the plan an upgrade, with whatever must move beside it, that closes an open
        exposure to `name`; False when none fits, or none was found in time."""
        package = self.catalog[name]
        exposed = 0
        for advisory_id in mine:
            exposed |= package.bit[advisory_id]
        closers = [i for i in site.candidates(name, self.paid_of)
                   if exposed & ~package.masks[i]
                   and not (name in demands
                            and any(not start <= i < end for start, end in demands[name]))]
        for index in closers:       # first what needs nothing else
            if site.free(name, index):
                bundle = self.joins(deployment_id, {name: index})
                if bundle and self.fits(bundle):
                    self.take(deployment_id, bundle)
                    return True
        late = self.late(RULE_4_UNTIL) and len(site.around(name)) > SEARCHED_IN_FULL
        self.cut = self.cut or late
        for index in closers[:TRIED_WHEN_LATE] if late else closers:
            if site.free(name, index):
                continue
            bundle = self.recall(deployment_id, name, index)
            if bundle is None and not (
                    self.late(RULE_4_UNTIL) and len(site.around(name)) > SEARCHED_IN_FULL):
                bundle = site.solve({name: index}, have, self.slots - self.used, self.price,
                                    paid=self.paid_of, exact=True,
                                    deadline=self.begun + RULE_4_UNTIL)
                if bundle is not None:
                    found = {**have, **bundle}
                    for moved, at in bundle.items():    # it answers for each release it moves
                        self.remember(moved, at, found)
            if bundle is not None:
                self.take(deployment_id, bundle)
                return True
        return False

    def move_on(self) -> None:
        """Spend slots still free on releases that no advisory covers."""
        groups: dict = {}       # (package, index, deployment for plain or "") -> [score, ids]
        for deployment_id in self.open:
            if self.stopped():
                break
            site = self.site(deployment_id)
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
                if self.stopped():
                    return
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
    # A plan allocates a great many short-lived objects and no reference cycles; collecting in
    # the middle of one only walks the whole fleet again and again while requests wait.
    collecting = gc.isenabled()
    gc.disable()
    try:
        return _plan(fleet, day, slots)
    finally:
        if collecting:
            gc.enable()


def _plan(fleet: Fleet, day: int, slots: int) -> list[dict]:
    planner = Planner(fleet, day, slots)
    planner.closing()
    planner.allowance = [TOGETHER_ALLOWANCE]
    planner.together()
    planner.complete()      # rule 4 before the upgrades that only lower the loss
    planner.riders()
    planner.move_on()
    planner.complete()      # what moving on has paid for may have made a set fit
    if planner.cut:
        print(f"plan for day {day}: cut at the time limit ({next(_cut_short)} since the start)",
              file=sys.stderr, flush=True)
    return planner.upgrades()
