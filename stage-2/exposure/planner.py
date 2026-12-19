"""Which upgrades to make on a day (spec §10, stage 2 "Plans"): the ones that take the most
risk off the fleet.

An upgrade is one package of one deployment moving to one release, and what a plan pays for is
slots: a `plain` upgrade has one to itself, while the upgrades of one `wren`, `heron` or `crane`
package to one release share one. So the plan ranks **groups**, each one slot with every upgrade
it pays for, and takes the best of them:

* **Release.** For each deployment and package, of the newer releases that are not yanked, the
  one that leaves the least weight behind; among equals one that fewer advisories cover, then the
  newest, so later advisories are less likely to reach it and more deployments share the slot.
* **Value.** The weight (§11) of the exposures the group's upgrades close, averaged over the
  next `LOOK_DAYS` days so that a fix-by day about to pass already counts, less the weight of any
  exposure a new release would open.
* **Waiting.** A deployment whose next window is days away keeps its risk until then. When a
  group is worth more than the last one a week of plans would reach, that difference counts again
  for the days its deployments would wait.
* **Riders.** Once a release is on the plan, every other deployment that may be upgraded today
  moves to it at no cost, unless that would open more weight than it closes.

Every group that closes an open exposure ranks above every group that closes none, so a plan
takes fewer than `slots` slots only when nothing else would close one (§1, rule 4). Slots still
free go to moving old versions, on the most critical deployments and most advised packages
first, to releases no advisory covers. A frozen deployment has no upgrade.

The plan is a function of the fleet and the day: no clock, no randomness, whole numbers only,
ties broken by package, release and deployment_id.
"""
from __future__ import annotations

import heapq
from bisect import bisect_left, bisect_right
from itertools import accumulate
from operator import and_, xor

from .domain import EXPLOITED_FACTOR, OVERDUE_FACTOR, Advisory, Fleet, Package, Version

LOOK_DAYS = 14      # days an exposure's weight is averaged over
WAIT_WEIGHT = 2     # what each further day of waiting for a window is worth
MOST_TRIED = 64     # releases compared for one upgrade before settling for the best so far
MOST_BEHIND = 4     # releases behind that still count towards moving an old version
LONGEST_WAIT = 14   # days a deployment can be waited for, windows and freezes together
OWN_SLOT = "plain"  # the ecosystem whose upgrades never share a slot


class Releases:
    """A package's releases, oldest first, and which of its advisories cover each. Advisory `i`
    of the package is bit `i` of a mask."""

    def __init__(self, releases: list[Version], advisories: list[Advisory], yanked: set[int]):
        self.releases = releases
        self.keys = [release.key for release in releases]
        self.advisories = advisories
        self.bit = {a.advisory_id: 1 << i for i, a in enumerate(advisories)}
        count = len(releases)
        toggles = [0] * (count + 1)
        for i, advisory in enumerate(advisories):
            for start, end in _covered(self.keys, advisory):
                toggles[start] ^= 1 << i
                toggles[end] ^= 1 << i
        masks = self.masks = list(accumulate(toggles[:count], xor))
        # common[i]: the advisories that cover every release from i on that may be a target.
        everything = (1 << len(advisories)) - 1
        usable = [everything if i in yanked else mask for i, mask in enumerate(masks)]
        self.common = list(accumulate(reversed(usable), and_))[::-1]
        # For each distinct mask the newest release that has it, newest first: releases that
        # the same advisories cover are interchangeable, and the newest is the one to take.
        newest: dict[int, int] = {}
        for index in range(count - 1, -1, -1):
            if index not in yanked:
                newest.setdefault(masks[index], index)
        self.targets = [(index, mask) for mask, index in newest.items()]
        self.clean = newest.get(0, -1)  # newest release that no advisory covers
        self.last = self.targets[0][0] if self.targets else -1  # newest that is not yanked


def _covered(keys: list[tuple], advisory: Advisory) -> list[list[int]]:
    """The index intervals [start, end) of `keys` inside any range, overlaps joined."""
    spans = sorted(
        (0 if low is None else bisect_left(keys, low.key),
         len(keys) if high is None else bisect_left(keys, high.key))
        for low, high in advisory.ranges)
    joined: list[list[int]] = []
    for start, end in spans:
        if joined and start <= joined[-1][1]:
            joined[-1][1] = max(joined[-1][1], end)
        else:
            joined.append([start, end])
    return joined


def _urgency(fleet: Fleet, day: int) -> dict:
    """advisory_id -> severity, with the exploited factor once it applies."""
    return {
        advisory_id: advisory.severity * (
            EXPLOITED_FACTOR
            if advisory.exploited_day is not None and advisory.exploited_day <= day else 1)
        for advisory_id, advisory in fleet.advisories.items()}


def _open_weights(fleet: Fleet, day: int, urgency: dict) -> dict:
    """deployment_id -> {package: {advisory_id: weight summed over the next LOOK_DAYS days}}."""
    horizon = day + LOOK_DAYS - 1
    found = {}
    for deployment_id, deployment in fleet.deployments.items():
        packages: dict = {}
        criticality = deployment.criticality
        for advisory_id, (_, fix_by) in deployment.exposures.items():
            late = min(LOOK_DAYS, max(0, horizon - fix_by))
            package = fleet.advisories[advisory_id].package
            packages.setdefault(package, {})[advisory_id] = (
                criticality * urgency[advisory_id]
                * (LOOK_DAYS + (OVERDUE_FACTOR - 1) * late))
        found[deployment_id] = packages
    return found


def _margin(fleet: Fleet, day: int, slots: int, weights: dict) -> int:
    """The value of the last group that a week of plans, at last week's rate, would reach."""
    made = [_taken(fleet.plans[d]) for d in range(day - 7, day) if d in fleet.plans]
    reach = (sum(made) + slots) * 7 // (len(made) + 1)
    values: dict = {}  # as if every deployment were open today, one release to a package
    for deployment_id, packages in weights.items():
        for name, here in packages.items():
            group = (name, deployment_id) if name[0] == OWN_SLOT else name
            values[group] = values.get(group, 0) + sum(here.values())
    if reach >= len(values):
        return 0
    return heapq.nlargest(reach + 1, values.values())[reach]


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


def _best_release(package: Releases, first: int, mine: dict, criticality: int,
                  urgency: dict) -> tuple[int, int] | None:
    """(weight left or opened, index) of the best release at or after `first` that closes one
    of `mine`, or None when none does."""
    bits = {package.bit[advisory_id]: weight for advisory_id, weight in mine.items()}
    open_mask = sum(bits)
    if not open_mask & ~package.common[first]:
        return None
    best = None
    for tried, (index, mask) in enumerate(package.targets):
        if index < first:
            break
        if not open_mask & ~mask:
            continue
        cost, rest = 0, mask
        while rest:
            bit = rest & -rest
            rest ^= bit
            weight = bits.get(bit)
            if weight is None:  # an exposure this release would open
                advisory = package.advisories[bit.bit_length() - 1]
                weight = criticality * urgency[advisory.advisory_id] * LOOK_DAYS
            cost += weight
        key = (cost, mask.bit_count())
        if best is None or key < best[0]:
            best = (key, index)
        if not mask or tried >= MOST_TRIED:
            break
    return (best[0][0], best[1]) if best else None


class Group:
    """One slot's worth of upgrades: a release, and the deployments that would move to it."""

    def __init__(self):
        self.value = 0      # what its upgrades close, or for one that only moves, its score
        self.waiting = 0    # value times the further days each deployment would wait
        self.members: list[str] = []

    def add(self, deployment_id: str, value: int, wait: int) -> None:
        self.value += value
        self.waiting += value * (wait - 1)
        self.members.append(deployment_id)

    def rank(self, margin: int) -> int:
        if self.value <= 0:
            return self.value
        return self.value + WAIT_WEIGHT * max(0, self.value - margin) * self.waiting // self.value


def _worth_riding(package: Releases, first: int, index: int, criticality: int, mine: dict,
                  urgency: dict) -> bool:
    """Whether moving for free to the release at `index` leaves a deployment better off: it
    brings no advisory the running release (at `first` - 1) is not already under, or what it
    closes outweighs what it opens."""
    now, then = package.masks[first - 1], package.masks[index]
    opened = then & ~now
    if not opened:
        return True
    closed = sum(weight for advisory_id, weight in mine.items()
                 if not then & package.bit[advisory_id])
    cost = 0
    while opened:
        bit = opened & -opened
        opened ^= bit
        advisory = package.advisories[bit.bit_length() - 1]
        cost += criticality * urgency[advisory.advisory_id] * LOOK_DAYS
    return closed > cost


def _groups(fleet: Fleet, day: int, weights: dict, urgency: dict):
    """The groups open today, keyed (package, release index, the deployment that has the slot to
    itself or ""): those that close an open exposure, those that only move an old version on, the
    deployments of each shared package, and what is known of each package."""
    known: dict[Package, Releases] = {}
    closing: dict[tuple, Group] = {}
    moving: dict[tuple, Group] = {}
    running_on: dict[Package, list] = {}  # package -> (deployment_id, first newer release)
    for deployment in fleet.deployments_in_window(day):
        deployment_id = deployment.deployment_id
        wait = _wait(deployment, day)
        criticality = deployment.criticality
        exposed = weights[deployment_id]
        for name, running in deployment.packages.items():
            package = known.get(name)
            if package is None:
                releases = fleet.releases[name]
                package = known[name] = Releases(
                    releases, fleet.advisories_by_package.get(name, []),
                    {i for i, release in enumerate(releases)
                     if fleet.is_yanked(name, release.key)})
            first = bisect_right(package.keys, running.key)
            if package.last < first:
                continue
            alone = deployment_id if name[0] == OWN_SLOT else ""
            if not alone:
                running_on.setdefault(name, []).append((deployment_id, criticality, first))
            mine = exposed.get(name)
            if mine:
                found = _best_release(package, first, mine, criticality, urgency)
                if found:
                    left, index = found
                    group = closing.setdefault((name, index, alone), Group())
                    group.add(deployment_id, sum(mine.values()) - left, wait)
            elif package.clean >= first:
                behind = min(MOST_BEHIND, len(package.releases) - first)
                score = criticality * (1 + len(package.advisories)) * behind
                group = moving.setdefault((name, package.clean, alone), Group())
                group.add(deployment_id, score, 1)
    return closing, moving, running_on, known


def plan(fleet: Fleet, day: int, slots: int) -> list[dict]:
    """Upgrades for `day` taking at most `slots` slots, keeping rules 3 and 4 of spec §1 with
    the slot counting of stage 2. Changes nothing."""
    if slots <= 0:
        return []
    urgency = _urgency(fleet, day)
    weights = _open_weights(fleet, day, urgency)
    margin = _margin(fleet, day, slots, weights)
    closing, moving, running_on, known = _groups(fleet, day, weights, urgency)

    # Every closing group is offered before any other, so the plan is short of its slots only
    # when each of them is on it.
    chosen = heapq.nsmallest(slots, closing, key=lambda key: (-closing[key].rank(margin), key))
    if len(chosen) < slots:
        spare = (key for key in moving if key not in closing)
        chosen += heapq.nsmallest(slots - len(chosen), spare,
                                  key=lambda key: (-moving[key].value, key))

    upgrades: list[dict] = []
    done: set = set()

    def add(deployment_id: str, name: Package, index: int) -> None:
        done.add((deployment_id, name))
        upgrades.append({"deployment_id": deployment_id, "ecosystem": name[0],
                         "package": name[1], "version": known[name].releases[index].text})

    shared: dict[Package, list[int]] = {}  # package -> the releases already paid for
    for key in chosen:
        name, index, alone = key
        if not alone:
            shared.setdefault(name, []).append(index)
        for group in (closing.get(key), moving.get(key)):
            for deployment_id in group.members if group else ():
                add(deployment_id, name, index)
    for name, indices in shared.items():
        package = known[name]
        for deployment_id, criticality, first in running_on[name]:
            if (deployment_id, name) in done:
                continue
            for index in sorted(indices, reverse=True):
                if index >= first and _worth_riding(package, first, index, criticality,
                                                    weights[deployment_id].get(name, {}),
                                                    urgency):
                    add(deployment_id, name, index)
                    break
    return upgrades
