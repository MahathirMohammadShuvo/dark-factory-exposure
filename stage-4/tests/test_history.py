"""Reading the past (S3-R7 to R9, D30), checked against a model that keeps a full copy of the
fleet at the end of every day."""
import copy
import random
import time
from dataclasses import dataclass
from typing import NamedTuple

import pytest

from exposure.domain import weight
from exposure.history import History


class Version(NamedTuple):
    text: str


class Exposure:
    def __init__(self, opened_day, fix_by, package=("plain", "p")):
        self.opened_day, self.fix_by, self.package = opened_day, fix_by, package


@dataclass
class Advisory:
    advisory_id: str
    package: tuple
    severity: int
    exploited_day: int | None = None


class Deployment:
    def __init__(self, deployment_id, team_id="t1"):
        self.deployment_id, self.team_id = deployment_id, team_id
        self.criticality, self.windows = 3, [0, 1]
        self.packages, self.exposures, self.via = {}, {}, {}
        self.last_scan_day = None

    @property
    def exposures_by_package(self):
        groups = {}
        for advisory_id, exposure in self.exposures.items():
            groups.setdefault(exposure.package, []).append(advisory_id)
        return groups


class World:
    """Random requests on random days, told to a `History` as the domain tells it."""

    def __init__(self, seed, deployments=6, packages=5):
        self.rng = random.Random(seed)
        self.packages = [("plain" if n % 2 else "wren", f"p{n}") for n in range(packages)]
        self.deployments = {d: Deployment(d) for d in
                            (f"d{n:03}" for n in range(deployments))}
        self.advisories: dict[str, Advisory] = {}
        self.affected: dict[str, set] = {}          # advisory -> versions it covers
        self.history = History()
        self.day = 0
        self.ends: dict[int, tuple] = {}            # day -> the fleet at its end
        for deployment in self.deployments.values():
            self.history.record(deployment, 0, self.advisories)

    def holds(self, deployment, advisory):
        running = deployment.packages.get(advisory.package)
        return running is not None and running.text in self.affected[advisory.advisory_id]

    def open(self, deployment, advisory):
        deployment.exposures = {**deployment.exposures, advisory.advisory_id: Exposure(
            self.day, self.day + 7, advisory.package)}

    def publish(self):
        advisory_id = f"A{len(self.advisories):04}"
        advisory = Advisory(advisory_id, self.rng.choice(self.packages),
                            self.rng.randrange(101))
        self.advisories[advisory_id] = advisory
        self.affected[advisory_id] = set(self.rng.sample("123456", 3))
        for deployment in self.deployments.values():
            if self.holds(deployment, advisory):
                self.open(deployment, advisory)
                self.history.opened(deployment, self.day, advisory)

    def scan(self):
        deployment = self.rng.choice(list(self.deployments.values()))
        chosen = self.rng.sample(self.packages, self.rng.randrange(len(self.packages) + 1))
        deployment.packages = {p: Version(self.rng.choice("123456")) for p in chosen}
        deployment.last_scan_day = self.day
        deployment.via = {p: sorted(self.rng.sample([q[1] for q in chosen],
                                                    self.rng.randrange(min(3, len(chosen)))))
                          for p in chosen}
        for advisory in self.advisories.values():
            if self.holds(deployment, advisory):
                if advisory.advisory_id not in deployment.exposures:
                    self.open(deployment, advisory)
            else:
                deployment.exposures = {a: e for a, e in deployment.exposures.items()
                                        if a != advisory.advisory_id}
        self.history.record(deployment, self.day, self.advisories)

    def change(self):
        deployment = self.rng.choice(list(self.deployments.values()))
        deployment.criticality = self.rng.randint(1, 5)
        deployment.windows = self.rng.sample(range(7), self.rng.randint(1, 3))
        self.history.record(deployment, self.day, self.advisories)

    def flag(self):
        fresh = [a for a in self.advisories.values() if a.exploited_day is None]
        if fresh:
            self.rng.choice(fresh).exploited_day = self.day

    def play(self, requests):
        for _ in range(requests):
            if self.rng.random() < 0.15:
                self.day += self.rng.choice((1, 1, 1, 3))
            self.rng.choice((self.publish, self.scan, self.scan, self.scan, self.change,
                             self.flag))()
            self.ends[self.day] = copy.deepcopy((self.deployments, self.advisories))

    def end_of(self, day):
        known = [d for d in self.ends if d <= day]
        if known:
            return self.ends[max(known)]
        return {d: Deployment(d) for d in self.deployments}, {}

    # ---- the brute-force answers ---------------------------------------------------------

    def rows(self, day):
        deployments, advisories = self.end_of(day)
        for deployment_id in sorted(deployments):
            deployment = deployments[deployment_id]
            for advisory_id in sorted(deployment.exposures):
                advisory, exposure = advisories[advisory_id], deployment.exposures[advisory_id]
                flagged = advisory.exploited_day
                yield {
                    "deployment_id": deployment_id, "advisory_id": advisory_id,
                    "ecosystem": advisory.package[0], "package": advisory.package[1],
                    "version": deployment.packages[advisory.package].text,
                    "via": list(deployment.via.get(advisory.package, ())),
                    "opened_day": exposure.opened_day, "fix_by": exposure.fix_by,
                    "exploited": flagged is not None and flagged <= day,
                    "overdue": day > exposure.fix_by}

    def summary(self, day):
        deployments, advisories = self.end_of(day)
        rows = list(self.rows(day))
        return {"day": day, "open_exposures": len(rows),
                "overdue": sum(r["overdue"] for r in rows),
                "exploited_open": sum(r["exploited"] for r in rows),
                "risk": sum(weight(deployments[r["deployment_id"]].criticality,
                                   advisories[r["advisory_id"]].severity,
                                   advisories[r["advisory_id"]].exploited_day, day,
                                   r["fix_by"]) for r in rows)}

    def deployment(self, deployment_id, day):
        deployment = self.end_of(day)[0][deployment_id]
        return {"deployment_id": deployment_id, "team_id": "t1",
                "criticality": deployment.criticality, "windows": deployment.windows,
                "packages": [{"ecosystem": e, "package": n, "version": v.text}
                             for (e, n), v in sorted(deployment.packages.items())],
                "last_scan_day": deployment.last_scan_day}


@pytest.mark.parametrize("seed", range(8))
def test_S3_R8_R9_every_past_day_reads_as_it_ended(seed):
    world = World(seed)
    world.play(400)
    ids = sorted(world.deployments)
    for day in range(world.day + 1):
        assert world.history.summary_at(day) == world.summary(day), day
        every = list(world.rows(day))
        assert world.history.exposures_at(day, ids, None, 500) == (every, False), day
        for deployment_id in ids:
            assert world.history.deployment_at(deployment_id, day) \
                == world.deployment(deployment_id, day), (day, deployment_id)


@pytest.mark.parametrize("seed", range(4))
def test_S3_R8_paging_filters_and_scope_apply_to_the_past(seed):
    world = World(seed)
    world.play(500)
    rng = random.Random(seed)
    for _ in range(300):
        day = rng.randrange(world.day + 1)
        ids = sorted(rng.sample(sorted(world.deployments), rng.randrange(1, 7)))
        ecosystem = rng.choice((None, "plain", "wren", "heron"))
        limit = rng.randint(1, 7)
        after = None
        if rng.random() < 0.7:
            after = (rng.choice(sorted(world.deployments) + ["a", "d0025", "z"]),
                     rng.choice(sorted(world.advisories) + ["0", "A00005", "Z"]))
        matching = [r for r in world.rows(day)
                    if r["deployment_id"] in ids and ecosystem in (None, r["ecosystem"])
                    and (after is None or (r["deployment_id"], r["advisory_id"]) > after)]
        assert world.history.exposures_at(day, ids, after, limit, ecosystem) \
            == (matching[:limit], len(matching) > limit)


def test_S3_R8_a_day_ends_with_its_last_request():
    history, advisories = History(), {"A": Advisory("A", ("plain", "p"), 50)}
    deployment = Deployment("d")
    history.record(deployment, 0, advisories)
    for text in ("1", "2"):                     # opens and closes again within day 4
        deployment.packages = {("plain", "p"): Version(text)}
        deployment.exposures = {"A": Exposure(4, 94)} if text == "1" else {}
        deployment.last_scan_day = 4
        history.record(deployment, 4, advisories)
    assert history.exposures_at(4, ["d"], None, 10) == ([], False)
    assert history.deployment_at("d", 4)["packages"][0]["version"] == "2"
    assert history.deployment_at("d", 3)["packages"] == []
    assert history.deployment_at("d", 3)["last_scan_day"] is None


def test_S3_R8_reads_stay_quick_at_full_volume():
    """300 deployments of 30 packages, 600 advisories and 180 days of scans."""
    rng = random.Random(1)
    history = History()
    advisories = {f"A{n:04}": Advisory(f"A{n:04}", ("plain", f"p{n % 100}"), n % 101)
                  for n in range(600)}
    fleet = [Deployment(f"d{n:03}") for n in range(300)]
    for deployment in fleet:
        history.record(deployment, 0, advisories)

    def scan(deployment, day, names):
        deployment.packages = {("plain", name): Version(str(rng.randrange(30)))
                               for name in names}
        deployment.last_scan_day = day
        kept = {a: e for a, e in deployment.exposures.items() if rng.random() < 0.97}
        for advisory in advisories.values():
            if advisory.package in deployment.packages and advisory.advisory_id not in kept \
                    and rng.random() < 0.3:
                kept[advisory.advisory_id] = Exposure(day, day + 30, advisory.package)
        deployment.exposures = kept
        history.record(deployment, day, advisories)

    names = {d.deployment_id: [f"p{n}" for n in rng.sample(range(100), 30)] for d in fleet}
    for deployment in fleet:
        scan(deployment, 0, names[deployment.deployment_id])
    for day in range(1, 180):
        for deployment in rng.sample(fleet, 30):
            scan(deployment, day, names[deployment.deployment_id])
    ids = [d.deployment_id for d in fleet]
    for day in (0, 90, 179):
        for read in (lambda: history.summary_at(day),
                     lambda: history.exposures_at(day, ids, None, 500),
                     lambda: history.exposures_at(day, ids, ("d298", "A0000"), 500, "wren"),
                     lambda: history.deployment_at("d150", day)):
            began = time.perf_counter()
            read()
            assert time.perf_counter() - began < 0.3
