"""Which upgrades to make on a day (spec §10): the starting policy of §14."""
from __future__ import annotations

import heapq

from .domain import EXPLOITED_FACTOR, OVERDUE_FACTOR, Fleet
from .versions import first_outside, format_version


def plan(fleet: Fleet, day: int, slots: int) -> list[dict]:
    """At most `slots` upgrades for `day`, keeping rules 3 and 4 of spec §1. Changes nothing.

    Open exposures that some newer release would close, on deployments whose windows include
    the day, are taken heaviest first (then by deployment_id, then advisory_id). Each gets an
    upgrade of its package, unless the plan has one already, to the oldest newer release
    outside every range of its advisory.

    So only the first such exposure of each deployment and package counts. A full fleet has
    tens of thousands of exposures and a few thousand such pairs, so those are found first
    and only they are ranked.
    """
    # advisory_id -> (package, severity with the exploited factor, ranges)
    advisories = {}
    for advisory_id, advisory in fleet.advisories.items():
        exploited = advisory.exploited_day is not None and advisory.exploited_day <= day
        advisories[advisory_id] = (
            advisory.package, advisory.severity * (EXPLOITED_FACTOR if exploited else 1),
            advisory.ranges)
    targets: dict = {}  # advisory_id -> {running version: target or None}

    ranked = []
    for deployment_id in fleet.deployment_ids:
        deployment = fleet.deployments[deployment_id]
        if not deployment.in_window(day):
            continue
        packages = deployment.packages
        best: dict = {}  # package -> (weight for criticality 1, advisory_id, target)
        for advisory_id, (_, fix_by) in deployment.exposures.items():
            package, heaviness, ranges = advisories[advisory_id]
            if day > fix_by:
                heaviness *= OVERDUE_FACTOR
            held = best.get(package)
            if held is not None and (heaviness < held[0] or
                                     (heaviness == held[0] and advisory_id > held[1])):
                continue
            running = packages[package]
            known = targets.get(advisory_id)
            if known is None:
                known = targets[advisory_id] = {}
            if running in known:
                target = known[running]
            else:
                target = known[running] = first_outside(fleet.releases[package], running,
                                                        ranges)
            if target is not None:
                best[package] = (heaviness, advisory_id, target)
        criticality = deployment.criticality
        for package, (heaviness, advisory_id, target) in best.items():
            ranked.append((-heaviness * criticality, deployment_id, advisory_id, package,
                           target))

    return [{"deployment_id": deployment_id, "package": package,
             "version": format_version(target)}
            for _, deployment_id, _, package, target in heapq.nsmallest(slots, ranked)]
