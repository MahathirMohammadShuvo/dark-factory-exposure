"""The stage-2 starting policy ("A starting policy" of stage-2.md), written out here so the
baseline stays measurable whatever the service's planner does: §14, with versions in their
ecosystem's order, slots counted as in "Plans", no frozen deployment and no yanked release."""
from exposure.domain import weight


def plan(fleet, day, slots):
    ranked = []
    for deployment_id in fleet.deployment_ids:
        deployment = fleet.deployments[deployment_id]
        if day % 7 not in deployment.windows or deployment.is_frozen(day):
            continue
        for advisory_id, (_, fix_by) in deployment.exposures.items():
            advisory = fleet.advisories[advisory_id]
            heaviness = weight(deployment.criticality, advisory.severity, advisory.exploited_day,
                               day, fix_by)
            ranked.append((-heaviness, deployment_id, advisory_id))
    upgrades, done, shared, used = [], set(), set(), 0
    for _, deployment_id, advisory_id in sorted(ranked):
        advisory = fleet.advisories[advisory_id]
        package = advisory.package
        if (deployment_id, package) in done:
            continue
        running = fleet.deployments[deployment_id].packages[package].key
        for release in fleet.releases[package]:  # oldest first
            if release.key <= running or advisory.covers(release.key) \
                    or fleet.is_yanked(package, release.key):
                continue
            free = package[0] != "plain" and (package, release.key) in shared
            if not free and used >= slots:
                continue
            used += not free
            shared.add((package, release.key))
            done.add((deployment_id, package))
            upgrades.append({"deployment_id": deployment_id, "ecosystem": package[0],
                             "package": package[1], "version": release.text})
            break
    return upgrades
