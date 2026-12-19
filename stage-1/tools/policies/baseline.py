"""The starting policy of spec §14, written out here so the baseline stays measurable after the
service's planner moves on."""


def plan(fleet, day, slots):
    ranked = []
    for deployment_id, deployment in fleet.deployments.items():
        if day % 7 not in deployment.windows:
            continue
        for advisory_id, (_, fix_by) in deployment.exposures.items():
            advisory = fleet.advisories[advisory_id]
            running = deployment.packages[advisory.package]
            target = next(
                (v for v in fleet.releases[advisory.package]
                 if v > running and not any((low is None or v >= low) and
                                            (high is None or v < high)
                                            for low, high in advisory.ranges)), None)
            if target is None:
                continue
            exploited = advisory.exploited_day is not None and advisory.exploited_day <= day
            weight = (deployment.criticality * advisory.severity * (10 if exploited else 1)
                      * (5 if day > fix_by else 1))
            ranked.append((-weight, deployment_id, advisory_id, advisory.package, target))
    upgrades, done = [], set()
    for _, deployment_id, _, package, target in sorted(ranked):
        if len(upgrades) >= slots:
            break
        if (deployment_id, package) not in done:
            done.add((deployment_id, package))
            upgrades.append({"deployment_id": deployment_id, "package": package,
                             "version": "%d.%d.%d" % target})
    return upgrades
