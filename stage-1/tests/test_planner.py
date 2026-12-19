"""The plan of a day: rules 3 and 4 of spec §1, and what the planner prefers."""
import random
import time

from exposure.domain import Fleet
from exposure.planner import plan
from exposure.versions import in_ranges, parse_version
from test_domain_support import Service, reset_body

EVERY_DAY = [0, 1, 2, 3, 4, 5, 6]


def libz(*versions, deployments=(("d1", "t1", 3, [0]),)) -> Service:
    service = Service(*deployments)
    for version in versions:
        service.release(version)
    return service


def test_S1_R33_the_upgrade_goes_to_the_newest_release_no_advisory_covers():
    service = libz("1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0")
    service.advise(ranges=[("1.0.0", "1.1.0")])
    service.advise("A2", ranges=[("1.4.0", None)])  # the newest release is exposed itself
    service.scan("d1", libz="1.0.0")
    assert service.plan() == [("d1", "libz", "1.3.0")]


def test_S1_R33_one_upgrade_closes_every_advisory_it_can():
    service = libz("1.0.0", "1.1.0", "1.2.0")
    service.advise("low", severity=10, ranges=[(None, "1.2.0")])
    service.advise("high", severity=99, ranges=[(None, "1.1.0")])
    service.scan("d1", libz="1.0.0")
    assert service.plan() == [("d1", "libz", "1.2.0")]


def test_S1_R33_an_exploited_exposure_goes_before_a_more_severe_one():
    service = Service(("d1", "t1", 3, [0]))
    for package in ("liba", "libb"):
        for version in ("1.0.0", "2.0.0"):
            service.release(version, package=package)
    service.advise("a", package="liba", severity=70, ranges=[(None, "2.0.0")])
    service.advise("b", package="libb", severity=40, ranges=[(None, "2.0.0")])
    service.scan("d1", liba="1.0.0", libb="1.0.0")
    assert service.plan(slots=1) == [("d1", "liba", "2.0.0")]
    service.flag("b", day=1)
    assert service.plan(day=7, slots=1) == [("d1", "libb", "2.0.0")]


def test_S1_R33_the_deployment_that_would_wait_longer_goes_first():
    service = libz("1.0.0", "2.0.0",
                   deployments=(("d1", "t1", 3, EVERY_DAY), ("d2", "t1", 3, [0])))
    service.advise(ranges=[(None, "2.0.0")])
    service.scan("d1", libz="1.0.0")
    service.scan("d2", libz="1.0.0")
    assert service.plan(slots=1) == [("d2", "libz", "2.0.0")]


def test_S1_R4_an_exposure_of_no_weight_is_still_closed():
    service = libz("1.0.0", "2.0.0")
    service.advise(severity=0, ranges=[(None, "2.0.0")])
    service.scan("d1", libz="1.0.0")
    assert service.plan() == [("d1", "libz", "2.0.0")]


def test_S1_R4_a_closing_upgrade_is_made_even_when_it_opens_a_heavier_exposure():
    service = libz("1.0.0", "2.0.0")
    service.advise("small", severity=5, ranges=[(None, "2.0.0")])
    service.advise("big", severity=100, ranges=[("2.0.0", None)])
    service.scan("d1", libz="1.0.0")
    assert service.plan() == [("d1", "libz", "2.0.0")]


def test_S1_R3_spare_slots_move_old_versions_only_to_releases_no_advisory_covers():
    service = Service(("d1", "t1", 3, [0]))
    for package in ("liba", "libb"):
        for version in ("1.0.0", "2.0.0"):
            service.release(version, package=package)
    service.advise("b", package="libb", ranges=[("2.0.0", None)])
    service.scan("d1", liba="1.0.0", libb="1.0.0")
    assert service.plan() == [("d1", "liba", "2.0.0")]
    assert service.plan(day=7, slots=0) == []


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
        ranges = []
        for _ in range(rng.randint(1, 3)):
            low, high = sorted(rng.sample(range(6), 2))
            ranges.append((None if rng.random() < 0.2 else versions[low],
                           None if rng.random() < 0.2 else versions[high]))
        service.advise(f"A{number:02}", package=rng.choice(names),
                       severity=rng.randint(0, 100), ranges=ranges)
    for deployment_id in service.fleet.deployment_ids:
        service.scan(deployment_id, **{name: rng.choice(versions)
                                       for name in rng.sample(names, rng.randint(0, 4))})
    return service


def test_S1_R3_R4_every_plan_is_allowed_and_is_short_only_when_nothing_would_close():
    for seed in range(300):
        service = _random_service(seed)
        fleet, day, slots = service.fleet, seed % 7, seed % 25
        upgrades = plan(fleet, day, slots)
        assert upgrades == plan(fleet, day, slots), seed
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


def _full_fleet(packages: int, releases: int, spread: int) -> Fleet:
    """300 deployments running 30 packages each and 600 advisories."""
    deployments = [(f"d{i:03}", "t1", 1 + i % 5, EVERY_DAY) for i in range(300)]
    fleet = Fleet.from_reset(reset_body(*deployments))
    names = [f"lib{i:03}" for i in range(packages)]
    for name in names:
        for patch in range(releases):
            fleet.release(name, (1, 0, patch))
    rng = random.Random(1)
    for deployment_id in fleet.deployment_ids:
        fleet.scan(deployment_id, {name: (1, 0, rng.randrange(5))
                                   for name in rng.sample(names, min(30, packages))}, 0)
    for number in range(600):
        low = rng.randrange(releases - 1)
        fleet.publish(f"A{number:03}", names[number % spread],
                      (((1, 0, low), (1, 0, rng.randrange(low + 1, releases))),),
                      number % 101, 100, 0)
    return fleet


def test_S1_R8_a_plan_at_full_data_volume_is_fast():
    fleet = _full_fleet(packages=100, releases=30, spread=100)
    started = time.perf_counter()
    upgrades = plan(fleet, 0, 1000)
    assert time.perf_counter() - started < 0.5
    assert len(upgrades) == 1000


def test_S1_R8_a_plan_stays_fast_when_releases_and_advisories_pile_on_a_few_packages():
    fleet = _full_fleet(packages=30, releases=100, spread=2)
    started = time.perf_counter()
    plan(fleet, 0, 1000)
    assert time.perf_counter() - started < 0.7
