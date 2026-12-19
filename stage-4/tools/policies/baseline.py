"""The stage-4 starting policy ("A starting policy" of stage-4.md: stage 3's, with every open
exposure accepted on the plan's day left off the list), written out here so the
baseline stays measurable whatever the service's planner does: §14 with versions in their
ecosystem's order, stage 2's slots, no frozen deployment and no yanked release, and an upgrade
added only when rule 3 allows it to join the plan.

It asks the service's own validator (`upgrade_set_allowed`) what rule 3 allows. Looking for the
set with the fewest upgrades uses the planner's search, `exposure.bundles`."""
from exposure.bundles import Site
from exposure.domain import weight
from exposure.planner import Catalog


def plan(fleet, day, slots):
    catalog = Catalog(fleet)
    ranked, chosen, sites = [], {}, {}
    for deployment in fleet.deployments_in_window(day):
        d = deployment.deployment_id
        chosen[d] = {}
        sites[d] = Site({name: catalog[name].index(release.key)
                         for name, release in deployment.packages.items()}, catalog)
        for advisory_id, (_, fix_by) in deployment.exposures.items():
            # Stage 4: what is accepted on the plan's day is left off the list.
            if fleet.acceptances.accepted_until(d, advisory_id, day) is not None:
                continue
            advisory = fleet.advisories[advisory_id]
            heaviness = weight(deployment.criticality, advisory.severity, advisory.exploited_day,
                               day, fix_by)
            ranked.append((-heaviness, d, advisory_id))
    ranked.sort()
    paid, used = set(), 0

    def cost(bundle):
        return sum(0 if n[0] != "plain" and (n, i) in paid else 1 for n, i in bundle.items())

    def take(d, bundle):
        nonlocal used
        used += cost(bundle)
        paid.update((n, i) for n, i in bundle.items() if n[0] != "plain")
        chosen[d].update(bundle)

    found_closers, found_sets = {}, {}     # both only save time

    def closers(d, advisory_id):
        if (d, advisory_id) not in found_closers:
            found_closers[d, advisory_id] = look_up(d, advisory_id)
        return found_closers[d, advisory_id]

    def look_up(d, advisory_id):
        advisory = fleet.advisories[advisory_id]
        package = catalog[advisory.package]
        bit = package.bit[advisory_id]
        return advisory.package, [i for i in package.usable
                                  if i > sites[d].running[advisory.package]
                                  and not package.masks[i] & bit]

    def allowed(d, bundle):
        upgrades = {n: catalog[n].releases[i] for n, i in {**chosen[d], **bundle}.items()}
        return fleet.upgrade_set_allowed(fleet.deployments[d], upgrades, day)

    while True:
        added = False
        for _, d, advisory_id in ranked:
            name, indexes = closers(d, advisory_id)
            if name in chosen[d]:
                continue
            for index in indexes:           # oldest first
                if cost({name: index}) <= slots - used and allowed(d, {name: index}):
                    take(d, {name: index})
                    added = True
                    break
        if added:
            continue
        for _, d, advisory_id in ranked:
            name, indexes = closers(d, advisory_id)
            if name in chosen[d]:
                continue
            best = None
            for index in indexes:
                if sites[d].free(name, index):   # alone it was refused, and nothing to mend
                    continue
                # which sets exist depends only on what this deployment already has
                asked = (d, name, index, len(chosen[d]))
                if asked not in found_sets:
                    found_sets[asked] = sites[d].solve({name: index}, chosen[d], 30,
                                                       lambda *_: 1)
                bundle = found_sets[asked]
                if bundle and cost(bundle) <= slots - used and \
                        (best is None or len(bundle) < len(best)):
                    best = bundle
                    if len(best) == 2:
                        break
            if best:
                take(d, best)
                added = True
                break
        if not added:
            break
    return [{"deployment_id": d, "ecosystem": n[0], "package": n[1],
             "version": catalog[n].releases[i].text}
            for d, bundle in chosen.items() for n, i in sorted(bundle.items())]
