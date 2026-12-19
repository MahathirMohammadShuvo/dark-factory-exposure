"""Which upgrades to make on a day (spec §10): the ones that take the most risk off the fleet.

An upgrade is one package of one deployment moving to one release. The plan ranks the upgrades
open today and takes the first `slots` of them:

* **Value.** The weight (§11) of the exposures the upgrade closes, averaged over the next
  `LOOK_DAYS` days so that a fix-by day about to pass already counts, less the weight of any
  exposure the new release would open.
* **Release.** Of the newer releases, the one that leaves the least weight behind; among equals
  one that fewer advisories cover, then the newest, so later advisories are less likely to reach it.
* **Waiting.** A deployment whose next window is days away keeps its risk until then. When its
  upgrade is worth more than the last one a week of plans would reach, that difference counts
  again for every extra day of waiting.

Every upgrade that closes an open exposure ranks above every upgrade that closes none, so a plan
is short of `slots` only when nothing else would close one (§1, rule 4). Slots still free go to
moving old versions, on the most critical deployments and most advised packages first, to
releases no advisory covers.

The plan is a function of the fleet and the day: no clock, no randomness, whole numbers only,
ties broken by deployment_id and package.
"""
from __future__ import annotations

import heapq
from bisect import bisect_left, bisect_right
from itertools import accumulate
from operator import and_, xor

from .domain import EXPLOITED_FACTOR, OVERDUE_FACTOR, Advisory, Fleet
from .versions import Version, format_version

LOOK_DAYS = 14      # days an exposure's weight is averaged over
WAIT_WEIGHT = 2     # what each further day of waiting for a window is worth
MOST_TRIED = 64     # releases compared for one upgrade before settling for the best so far
MOST_BEHIND = 4     # releases behind that still count towards moving an old version


class Releases:
    """A package's releases, oldest first, and which of its advisories cover each. Advisory `i`
    of the package is bit `i` of a mask."""

    def __init__(self, releases: list[Version], advisories: list[Advisory]):
        self.releases = releases
        self.advisories = advisories
        self.bit = {a.advisory_id: 1 << i for i, a in enumerate(advisories)}
        count = len(releases)
        toggles = [0] * (count + 1)
        for i, advisory in enumerate(advisories):
            for start, end in _covered(releases, advisory):
                toggles[start] ^= 1 << i
                toggles[end] ^= 1 << i
        masks = list(accumulate(toggles[:count], xor))
        # common[i]: the advisories that cover every release from i on.
        self.common = list(accumulate(reversed(masks), and_))[::-1]
        # For each distinct mask the newest release that has it, newest first: releases that
        # the same advisories cover are interchangeable, and the newest is the one to take.
        newest: dict[int, int] = {}
        for index in range(count - 1, -1, -1):
            newest.setdefault(masks[index], index)
        self.targets = [(index, mask) for mask, index in newest.items()]
        self.clean = newest.get(0, -1)  # newest release that no advisory covers


def _covered(releases: list[Version], advisory: Advisory) -> list[list[int]]:
    """The index intervals [start, end) of `releases` inside any range, overlaps joined."""
    spans = sorted(
        (0 if low is None else bisect_left(releases, low),
         len(releases) if high is None else bisect_left(releases, high))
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
    """The value of the last upgrade that a week of plans, at last week's rate, would reach."""
    made = [len(fleet.plans[d]) for d in range(day - 7, day) if d in fleet.plans]
    reach = (sum(made) + slots) * 7 // (len(made) + 1)
    values = [sum(here.values()) for packages in weights.values() for here in packages.values()]
    if reach >= len(values):
        return 0
    return heapq.nlargest(reach + 1, values)[reach]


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


def plan(fleet: Fleet, day: int, slots: int) -> list[dict]:
    """At most `slots` upgrades for `day`, keeping rules 3 and 4 of spec §1. Changes nothing."""
    if slots <= 0:
        return []
    urgency = _urgency(fleet, day)
    weights = _open_weights(fleet, day, urgency)
    margin = _margin(fleet, day, slots, weights)
    known: dict[str, Releases] = {}
    closing: list = []
    moving: list = []
    for deployment_id in fleet.deployment_ids:
        deployment = fleet.deployments[deployment_id]
        if not deployment.in_window(day):
            continue
        wait = next(gap for gap in range(1, 8) if deployment.in_window(day + gap))
        criticality = deployment.criticality
        exposed = weights[deployment_id]
        for name, running in deployment.packages.items():
            releases = fleet.releases[name]
            if releases[-1] <= running:
                continue
            package = known.get(name)
            if package is None:
                package = known[name] = Releases(
                    releases, fleet.advisories_by_package.get(name, []))
            first = bisect_right(releases, running)
            mine = exposed.get(name)
            if mine:
                found = _best_release(package, first, mine, criticality, urgency)
                if found:
                    left, index = found
                    value = sum(mine.values()) - left
                    priority = value + WAIT_WEIGHT * max(0, value - margin) * (wait - 1)
                    closing.append((-priority, deployment_id, name, releases[index]))
            elif package.clean >= first:
                behind = min(MOST_BEHIND, len(releases) - first)
                score = criticality * (1 + len(package.advisories)) * behind
                moving.append((-score, deployment_id, name, releases[package.clean]))
    chosen = heapq.nsmallest(slots, closing)
    if len(chosen) < slots:
        chosen += heapq.nsmallest(slots - len(chosen), moving)
    return [{"deployment_id": deployment_id, "package": name, "version": format_version(version)}
            for _, deployment_id, name, version in chosen]
