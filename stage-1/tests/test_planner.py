"""The plan of a day: rules 3 and 4 of spec §1 and the starting policy of §14."""
import random
import time

from exposure.domain import Fleet, weight
from exposure.planner import plan
from exposure.versions import format_version, in_ranges, parse_version
from test_domain_support import Service, reset_body

EVERY_DAY = [0, 1, 2, 3, 4, 5, 6]


def test_S1_R37_the_heaviest_exposures_go_first_to_the_oldest_closing_release():
    service = Service(("d1", "t1", 1, [0]), ("d2", "t1", 5, [0]))
    for version in ("1.0.0", "1.1.0", "1.2.0", "1.3.0"):
        service.release(version)
    service.advise(ranges=[("1.0.0", "1.1.0")])
    service.scan("d1", libz="1.0.0")
    service.scan("d2", libz="1.0.0")
    assert service.plan() == [("d2", "libz", "1.1.0"), ("d1", "libz", "1.1.0")]


def test_S1_R37_a_tie_goes_to_the_lower_deployment_then_advisory():
    service = Service(("d2", "t1", 2, [0]), ("d10", "t1", 2, [0]))
    for version in ("1.0.0", "1.1.0", "1.2.0"):
        service.release(version)
    service.release("1.0.0", package="liba")
    service.release("2.0.0", package="liba")
    service.advise("b", package="liba", ranges=[(None, "2.0.0")])
    service.advise("a", ranges=[(None, "1.1.0")])
    service.scan("d2", libz="1.0.0", liba="1.0.0")
    service.scan("d10", libz="1.0.0", liba="1.0.0")
    assert service.plan() == [("d10", "libz", "1.1.0"), ("d10", "liba", "2.0.0"),
                              ("d2", "libz", "1.1.0"), ("d2", "liba", "2.0.0")]


def test_S1_R3_one_upgrade_per_deployment_and_package():
    service = Service(("d1", "t1", 3, [0]))
    for version in ("1.0.0", "1.1.0", "1.2.0"):
        service.release(version)
    service.advise("low", severity=10, ranges=[(None, "1.2.0")])
    service.advise("high", severity=99, ranges=[(None, "1.1.0")])
    service.scan("d1", libz="1.0.0")
    # The heavier advisory chooses the version.
    assert service.plan() == [("d1", "libz", "1.1.0")]


def test_S1_R3_only_windowed_deployments_and_releases_newer_than_the_running_one():
    service = Service(("d1", "t1", 3, [1]), ("d2", "t1", 3, [2]), ("d3", "t1", 3, [1]))
    for version in ("1.0.0", "2.0.0"):
        service.release(version)
    service.advise(ranges=[("2.0.0", None)])  # no newer release closes this one
    service.advise("A2", ranges=[(None, "2.0.0")])
    service.scan("d1", libz="1.0.0")
    service.scan("d2", libz="1.0.0")
    service.scan("d3", libz="2.0.0")
    # 8 mod 7 is 1: d2 is outside its window and d3 cannot be helped. The policy looks only at
    # the advisory it is closing, so d1 goes to 2.0.0 although A1 covers it.
    assert service.plan(day=8) == [("d1", "libz", "2.0.0")]


def _random_service(seed: int) -> Service:
    rng = random.Random(seed)
    service = Service(*[(f"d{i:02}", "t1", rng.randint(1, 5),
                         sorted(rng.sample(EVERY_DAY, rng.randint(1, 3))))
                        for i in range(12)])
    names = ["liba", "libb", "libc", "libd"]
    versions = [f"1.{minor}.0" for minor in range(6)]
    for name in names:
        for version in versions:
            service.release(version, package=name)
    for number in range(20):
        low, high = sorted(rng.sample(range(6), 2))
        service.advise(f"A{number:02}", package=rng.choice(names),
                       severity=rng.randint(0, 100),
                       ranges=[(versions[low], None if rng.random() < 0.2 else versions[high])])
    for deployment_id in service.fleet.deployment_ids:
        service.scan(deployment_id, **{name: rng.choice(versions)
                                       for name in rng.sample(names, rng.randint(0, 4))})
    return service


def test_S1_R4_fewer_upgrades_than_slots_only_when_nothing_else_would_close_an_exposure():
    for seed in range(60):
        service = _random_service(seed)
        fleet, day, slots = service.fleet, seed % 7, seed % 25
        upgrades = plan(fleet, day, slots)
        done = {(u["deployment_id"], u["package"]) for u in upgrades}
        assert len(upgrades) <= slots and len(done) == len(upgrades), seed
        for upgrade in upgrades:
            deployment = fleet.deployments[upgrade["deployment_id"]]
            target = parse_version(upgrade["version"])
            assert deployment.in_window(day), seed
            assert target > deployment.packages[upgrade["package"]], seed
            assert fleet.is_released(upgrade["package"], target), seed
        if len(upgrades) == slots:
            continue
        for row in service.exposures("?limit=500"):
            deployment = fleet.deployments[row["deployment_id"]]
            advisory = fleet.advisories[row["advisory_id"]]
            if not deployment.in_window(day) or (row["deployment_id"], row["package"]) in done:
                continue
            running = parse_version(row["version"])
            closers = [v for v in fleet.releases[row["package"]]
                       if v > running and not in_ranges(v, advisory.ranges)]
            assert not closers, (seed, row)


def test_S1_R8_a_plan_at_full_data_volume_is_fast():
    deployments = [(f"d{i:03}", "t1", 1 + i % 5, EVERY_DAY) for i in range(300)]
    fleet = Fleet.from_reset(reset_body(*deployments))
    names = [f"lib{i:03}" for i in range(100)]
    for name in names:
        for patch in range(30):
            fleet.release(name, (1, 0, patch))
    rng = random.Random(1)
    for number, deployment_id in enumerate(fleet.deployment_ids):
        fleet.scan(deployment_id, {name: (1, 0, rng.randrange(5))
                                   for name in rng.sample(names, 30)}, 0)
    started = time.perf_counter()
    for number in range(600):
        fleet.publish(f"A{number:03}", names[number % 100], (((1, 0, 0), (1, 0, 20)),),
                      number % 101, 100, 0)
    assert (time.perf_counter() - started) / 600 < 0.1
    started = time.perf_counter()
    upgrades = plan(fleet, 0, 1000)
    assert time.perf_counter() - started < 0.5
    assert len(upgrades) == 1000


def _policy_as_written(fleet: Fleet, day: int, slots: int) -> list[dict]:
    """The words of §14, step by step."""
    listed = []
    for deployment_id in fleet.deployment_ids:
        deployment = fleet.deployments[deployment_id]
        if day % 7 not in deployment.windows:
            continue
        for advisory_id, exposure in deployment.exposures.items():
            advisory = fleet.advisories[advisory_id]
            running = deployment.packages[advisory.package]
            closing = [v for v in fleet.releases[advisory.package]
                       if v > running and not in_ranges(v, advisory.ranges)]
            if closing:
                heaviness = weight(deployment.criticality, advisory.severity,
                                   advisory.exploited_day, day, exposure.fix_by)
                listed.append((-heaviness, deployment_id, advisory_id, advisory.package,
                               format_version(closing[0])))
    upgrades = []
    for _, deployment_id, _, package, version in sorted(listed):
        if len(upgrades) == slots:
            break
        if (deployment_id, package) not in {(u["deployment_id"], u["package"])
                                            for u in upgrades}:
            upgrades.append({"deployment_id": deployment_id, "package": package,
                             "version": version})
    return upgrades


def test_S1_R37_the_plan_is_the_starting_policy_as_written():
    for seed in range(60):
        service = _random_service(seed)
        rng = random.Random(seed)
        for advisory_id in rng.sample(sorted(service.fleet.advisories), 5):
            service.flag(advisory_id)
        for day in (0, 40, 200):  # before and after fix-by days pass
            slots = rng.randint(0, 30)
            assert plan(service.fleet, day, slots) == _policy_as_written(
                service.fleet, day, slots), (seed, day, slots)
