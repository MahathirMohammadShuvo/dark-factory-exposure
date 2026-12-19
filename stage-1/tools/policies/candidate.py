"""Candidate rules under research. Parameters come from the environment variable POLICY, as
`name=value,name=value`, so variants can be compared without editing."""
import heapq
import math
import os

PARAMS = {"alpha": 0.0,      # weight of the wait until the next window
          "look": 14,        # days over which an exposure's weight is averaged
          "newest": 1,       # 1: move to the best newest version; 0: to the oldest closer
          "prevent": 1,      # 1: use spare slots on upgrades that close nothing
          "likely": 1,       # weight of the chance that an advisory is exploited later
          "decay": 10,
          "future": 0.0,     # value of moving off old versions of often-advised packages
          "merge": 0,        # 1: one ranking for closing and other upgrades
          "beta": 0.0,       # weight of the wait for items above the week's marginal value
          "weeks": 1.0,      # how many days' capacity, in weeks, the margin is taken at
          "history": 0,      # 1: take the week's capacity from the last week's plans
          "late": 4}         # extra weight of the overdue days inside `look`


def params():
    out = dict(PARAMS)
    for part in filter(None, os.environ.get("POLICY", "").split(",")):
        name, value = part.split("=")
        out[name] = float(value)
    return out


P = params()


def covers(version, ranges):
    for low, high in ranges:
        if (low is None or version >= low) and (high is None or version < high):
            return True
    return False


def factor(advisory, day):
    """What exploitation multiplies an exposure's weight by, now or as expected."""
    if advisory.exploited_day is not None and advisory.exploited_day <= day:
        return 10.0
    chance = P["likely"] * advisory.likelihood / 1000
    left = math.exp(-(day - advisory.published_day) / P["decay"])
    return 1 + 9 * chance * left / (1 - chance + chance * left)


def plan(fleet, day, slots):
    if slots <= 0:
        return []
    look, extra, alpha = int(P["look"]), P["late"], P["alpha"]
    rates = {a: adv.severity * factor(adv, day) for a, adv in fleet.advisories.items()}
    seen = {}       # package -> {version: ids of the advisories that cover it}

    def holders(package, version):
        known = seen.setdefault(package, {})
        found = known.get(version)
        if found is None:
            found = known[version] = {a.advisory_id
                                      for a in fleet.advisories_by_package.get(package, ())
                                      if covers(version, a.ranges)}
        return found

    closing, spare = [], []
    margin = 0.0
    if P["beta"]:
        values = []
        for deployment in fleet.deployments.values():
            pairs = {}
            for advisory_id, (_, fix_by) in deployment.exposures.items():
                package = fleet.advisories[advisory_id].package
                late = min(look, max(0, day + look - 1 - fix_by))
                pairs[package] = pairs.get(package, 0.0) + (
                    deployment.criticality * rates[advisory_id] * (1 + extra * late / look))
            values += pairs.values()
        values.sort(reverse=True)
        k = int(slots * 6 * P["weeks"])
        if P["history"]:
            made = [len(fleet.plans[d]) for d in range(day - 7, day) if d in fleet.plans]
            if made:
                k = int((sum(made) + slots) * 7 / (len(made) + 1) * P["weeks"])
        margin = values[k] if k < len(values) else 0.0
    for deployment_id in fleet.deployment_ids:
        deployment = fleet.deployments[deployment_id]
        if day % 7 not in deployment.windows:
            continue
        wait = next(g for g in range(1, 8) if (day + g) % 7 in deployment.windows)
        gap = next(g for g in range(1, 8) if (day + g) % 7 in deployment.windows) ** alpha
        criticality = deployment.criticality
        mine = {}
        for advisory_id, (_, fix_by) in deployment.exposures.items():
            late = day + look - 1 - fix_by
            late = 0 if late <= 0 else look if late > look else late
            mine.setdefault(fleet.advisories[advisory_id].package, []).append(
                (advisory_id, criticality * rates[advisory_id] * (1 + extra * late / look)))
        for package, running in deployment.packages.items():
            releases = fleet.releases[package]
            if releases[-1] <= running:
                continue
            open_here = mine.get(package)
            behind = 0
            for version in reversed(releases):
                if version <= running or behind >= 4:
                    break
                behind += 1
            known = len(fleet.advisories_by_package.get(package, ()))
            ahead = P["future"] * criticality * known * behind
            if not open_here:
                (closing if P["merge"] else spare).append(
                    (-(ahead if P["merge"] else criticality * (1 + known) * behind) * gap,
                     deployment_id, package, releases[-1]))
                continue
            best = None
            for version in reversed(releases):
                if version <= running:
                    break
                holds = holders(package, version)
                left, held = 0.0, 0
                for advisory_id, value in open_here:
                    if advisory_id in holds:
                        left += value
                        held += 1
                if P["newest"]:
                    if best is None or (left, held, len(holds)) < best[:3]:
                        best = (left, held, len(holds), version)
                    if not holds:
                        break
                elif held < len(open_here):
                    best = (left, held, len(holds), version)
            if best and best[1] < len(open_here):
                value = sum(v for _, v in open_here) - best[0]
                index = (value + ahead) * gap + P["beta"] * max(0.0, value - margin) * (wait - 1)
                closing.append((-index, deployment_id, package, best[3]))
            else:
                known = len(fleet.advisories_by_package.get(package, ()))
                spare.append((-criticality * (1 + known) * gap, deployment_id, package,
                              best[3] if best else releases[-1]))
    chosen = heapq.nsmallest(slots, closing)
    if P["prevent"] and len(chosen) < slots:
        chosen += heapq.nsmallest(slots - len(chosen), spare)
    return [{"deployment_id": d, "package": p, "version": "%d.%d.%d" % v}
            for _, d, p, v in chosen]
