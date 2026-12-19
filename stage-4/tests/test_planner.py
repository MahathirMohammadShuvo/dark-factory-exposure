"""The plan of a day: rules 3 and 4 of spec §1 with stage 2's slots, yanks and freezes, and what
the planner prefers."""
import itertools
import random
import time

from exposure.bundles import SEARCHED_IN_FULL
from exposure.domain import Fleet, Requirement, Version
from exposure import planner
from exposure.planner import plan
from exposure.versions import order
from test_domain_support import FEED, OPS, SCANNER, Service, reset_body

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


def release(service, ecosystem, package, version):
    service.ok(FEED, "POST", "/releases",
               {"ecosystem": ecosystem, "package": package, "version": version, "day": 0})


def advise(service, advisory_id, ecosystem, package, ranges, severity=75):
    service.ok(FEED, "POST", "/advisories", {
        "advisory_id": advisory_id, "ecosystem": ecosystem, "package": package,
        "ranges": [{"introduced": low, "fixed": high} for low, high in ranges],
        "severity": severity, "likelihood": 10, "day": 0})


def scan(service, deployment_id, *running):
    service.ok(SCANNER, "POST", f"/deployments/{deployment_id}/scans", {"day": 0, "packages": [
        {"ecosystem": e, "package": p, "version": v} for e, p, v in running]})


def upgrades_of(service, day, slots):
    return service.ok(OPS, "POST", "/plans", {"day": day, "slots": slots})["plan"]["upgrades"]


def slots_taken(upgrades) -> int:
    """Stage 2, "Plans": a plain upgrade takes a slot; the upgrades of one other package to one
    version share one."""
    shared = {(u["ecosystem"], u["package"], order(u["ecosystem"], u["version"]))
              for u in upgrades if u["ecosystem"] != "plain"}
    return len(shared) + sum(u["ecosystem"] == "plain" for u in upgrades)


THREE = (("d1", "t1", 3, [0]), ("d2", "t1", 3, [0]), ("d3", "t1", 3, [0]))


def one_package(ecosystem, versions=("1.0.0", "2.0.0"), deployments=THREE) -> Service:
    service = Service(*deployments)
    for version in versions:
        release(service, ecosystem, "libz", version)
    advise(service, "A1", ecosystem, "libz", [(None, versions[-1])])
    for deployment in service.fleet.deployment_ids:
        scan(service, deployment, (ecosystem, "libz", versions[0]))
    return service


def test_S2_R13_upgrades_to_one_release_share_a_slot():
    for ecosystem, newest in (("wren", "2.0.0"), ("heron", "2.0"), ("crane", "1.0-2")):
        service = one_package(ecosystem, ("1.0.0" if ecosystem == "wren" else "1.0", newest))
        upgrades = upgrades_of(service, 0, 1)
        assert [(u["deployment_id"], u["ecosystem"], u["version"]) for u in upgrades] == [
            (d, ecosystem, newest) for d in ("d1", "d2", "d3")]


def test_S2_R13_each_plain_upgrade_takes_its_own_slot():
    assert len(upgrades_of(one_package("plain"), 0, 2)) == 2


def test_S2_R15_a_yanked_release_is_never_the_target():
    service = one_package("heron", ("1.0", "2.0", "3.0"))
    service.ok(FEED, "POST", "/yanks",
               {"ecosystem": "heron", "package": "libz", "version": "3.0.0", "day": 0})
    # 3.0 is the only release outside the advisory, so nothing closes it any more.
    assert upgrades_of(service, 0, 5) == []


def test_S2_R17_a_frozen_deployment_has_no_upgrade():
    service = one_package("wren")
    service.ok(OPS, "POST", "/freezes", {"deployment_id": "d2", "from": 0, "until": 7, "day": 0})
    assert [u["deployment_id"] for u in upgrades_of(service, 0, 5)] == ["d1", "d3"]
    assert [u["deployment_id"] for u in upgrades_of(service, 7, 5)] == ["d1", "d3"]
    assert [u["deployment_id"] for u in upgrades_of(service, 14, 5)] == ["d1", "d2", "d3"]


def test_S2_R8_the_upgrade_names_the_release_as_it_was_released():
    service = one_package("heron", ("1.0", "2.0.0"))
    assert {u["version"] for u in upgrades_of(service, 0, 1)} == {"2.0.0"}


VERSIONS = {
    "plain": [f"1.{minor}.0" for minor in range(6)],
    "wren": ["1.0.0-alpha", "1.0.0-rc.1", "1.0.0", "1.1.0+b7", "1.2.0-beta.2", "1.2.0"],
    "heron": ["1.0.dev1", "1.0a1", "1.0", "1.0.post1", "1.1rc2", "1!0.1"],
    "crane": ["1.0~rc1-1", "1.0-1", "1.0-2", "1.0+dfsg1-1", "1.1-1", "1:0.1-1"],
}
PACKAGES = [("plain", "liba"), ("wren", "liba"), ("wren", "libb"), ("heron", "libc"),
            ("crane", "libd")]


def _random_service(seed: int) -> Service:
    rng = random.Random(seed)
    service = Service(*[(f"d{i:02}", "t1", rng.randint(1, 5),
                         sorted(rng.sample(EVERY_DAY, rng.randint(1, 3))))
                        for i in range(12)])
    for ecosystem, name in PACKAGES:
        for version in VERSIONS[ecosystem]:
            release(service, ecosystem, name, version)
    for number in range(24):
        ecosystem, name = rng.choice(PACKAGES)
        versions, ranges = VERSIONS[ecosystem], []
        for _ in range(rng.randint(1, 3)):
            low, high = sorted(rng.sample(range(6), 2))
            ranges.append((None if rng.random() < 0.2 else versions[low],
                           None if rng.random() < 0.2 else versions[high]))
        advise(service, f"A{number:02}", ecosystem, name, ranges, rng.randint(0, 100))
    for deployment_id in service.fleet.deployment_ids:
        scan(service, deployment_id, *[(e, p, rng.choice(VERSIONS[e]))
                                       for e, p in rng.sample(PACKAGES, rng.randint(0, 5))])
    for _ in range(rng.randint(0, 6)):
        ecosystem, name = rng.choice(PACKAGES)
        service.call(FEED, "POST", "/yanks", {
            "ecosystem": ecosystem, "package": name,
            "version": rng.choice(VERSIONS[ecosystem]), "day": 0})
    for _ in range(rng.randint(0, 4)):
        start = rng.randrange(7)
        service.ok(OPS, "POST", "/freezes", {
            "deployment_id": rng.choice(service.fleet.deployment_ids), "from": start,
            "until": start + rng.randrange(4), "day": 0})
    return service


def test_S2_R13_R15_R17_every_plan_is_allowed_and_is_short_only_when_nothing_would_close():
    for seed in range(400):
        service = _random_service(seed)
        fleet, day, slots = service.fleet, seed % 7, seed % 19
        upgrades = plan(fleet, day, slots)
        assert upgrades == plan(fleet, day, slots), seed
        done = {(u["deployment_id"], (u["ecosystem"], u["package"])) for u in upgrades}
        assert len(done) == len(upgrades) and slots_taken(upgrades) <= slots, seed
        for upgrade in upgrades:
            deployment = fleet.deployments[upgrade["deployment_id"]]
            package = (upgrade["ecosystem"], upgrade["package"])
            target = order(upgrade["ecosystem"], upgrade["version"])
            assert deployment.in_window(day) and not deployment.is_frozen(day), seed
            assert target > deployment.packages[package].key, seed
            assert fleet.released(package, target).text == upgrade["version"], seed
            assert not fleet.is_yanked(package, target), seed
        if slots_taken(upgrades) == slots:
            continue
        for deployment in fleet.deployments_in_window(day):
            for advisory_id in deployment.exposures:
                advisory = fleet.advisories[advisory_id]
                if (deployment.deployment_id, advisory.package) in done:
                    continue
                running = deployment.packages[advisory.package].key
                closers = [r.text for r in fleet.releases[advisory.package]
                           if r.key > running and not advisory.covers(r.key)
                           and not fleet.is_yanked(advisory.package, r.key)]
                assert not closers, (seed, deployment.deployment_id, advisory_id)


def _version(patch: int) -> Version:
    return Version(order("wren", f"1.0.{patch}"), f"1.0.{patch}")


def _full_fleet(packages: int, releases: int, spread: int, ecosystem: str) -> Fleet:
    """300 deployments running 30 packages each and 600 advisories."""
    deployments = [(f"d{i:03}", "t1", 1 + i % 5, EVERY_DAY) for i in range(300)]
    fleet = Fleet.from_reset(reset_body(*deployments))
    names = [(ecosystem, f"lib{i:03}") for i in range(packages)]
    versions = [_version(patch) for patch in range(releases)]
    for name in names:
        for version in versions:
            fleet.release(name, version)
    rng = random.Random(1)
    for deployment_id in fleet.deployment_ids:
        fleet.scan(deployment_id, {name: versions[rng.randrange(5)]
                                   for name in rng.sample(names, min(30, packages))}, 0)
    for number in range(600):
        low = rng.randrange(releases - 1)
        fleet.publish(f"A{number:03}", names[number % spread],
                      ((versions[low], versions[rng.randrange(low + 1, releases)]),),
                      number % 101, 100, 0)
    return fleet


def test_S2_R8_a_plan_at_full_data_volume_is_fast():
    for ecosystem, expected in (("plain", 1000), ("wren", None)):
        fleet = _full_fleet(packages=100, releases=30, spread=100, ecosystem=ecosystem)
        started = time.perf_counter()
        upgrades = plan(fleet, 0, 1000)
        assert time.perf_counter() - started < 0.5
        assert expected is None or len(upgrades) == expected


def test_S2_R8_a_plan_stays_fast_when_releases_and_advisories_pile_on_a_few_packages():
    fleet = _full_fleet(packages=30, releases=100, spread=2, ecosystem="wren")
    started = time.perf_counter()
    plan(fleet, 0, 1000)
    assert time.perf_counter() - started < 0.7


def test_S2_R13_one_slot_goes_where_it_closes_the_most_across_deployments():
    service = Service(("d1", "t1", 5, [0]), ("d2", "t1", 3, [0]), ("d3", "t1", 3, [0]))
    for ecosystem in ("plain", "wren"):
        for version in ("1.0.0", "2.0.0"):
            release(service, ecosystem, "libz", version)
        advise(service, ecosystem, ecosystem, "libz", [(None, "2.0.0")], severity=50)
    scan(service, "d1", ("plain", "libz", "1.0.0"))
    scan(service, "d2", ("wren", "libz", "1.0.0"))
    scan(service, "d3", ("wren", "libz", "1.0.0"))
    # d1 is the most critical, but the wren release closes more for the same one slot.
    assert [u["deployment_id"] for u in upgrades_of(service, 0, 1)] == ["d2", "d3"]


def test_S2_R13_a_deployment_with_nothing_to_close_rides_on_a_release_already_paid_for():
    service = one_package("wren")
    scan(service, "d3", ("wren", "libz", "1.0.0"))
    release(service, "wren", "libz", "3.0.0")
    advise(service, "old", "wren", "libz", [("2.0.0", "3.0.0")], severity=10)
    scan(service, "d3", ("wren", "libz", "2.0.0"))
    upgrades = upgrades_of(service, 0, 1)
    assert [(u["deployment_id"], u["version"]) for u in upgrades] == [
        ("d1", "3.0.0"), ("d2", "3.0.0"), ("d3", "3.0.0")]


def test_S2_R13_no_free_ride_onto_a_release_that_opens_more_than_it_closes():
    service = Service(("d1", "t1", 3, [0]), ("d2", "t1", 3, [0]))
    for version in ("1.0.0", "1.5.0", "2.0.0"):
        release(service, "wren", "libz", version)
    advise(service, "small", "wren", "libz", [(None, "1.5.0")], severity=5)
    advise(service, "wide", "wren", "libz", [(None, "1.5.0")], severity=40)
    advise(service, "new", "wren", "libz", [("2.0.0", None)], severity=99)
    scan(service, "d1", ("wren", "libz", "1.0.0"))
    scan(service, "d2", ("wren", "libz", "1.5.0"))
    # 2.0.0 carries an advisory of its own: d1 takes the clean 1.5.0 and d2 stays where it is.
    assert [(u["deployment_id"], u["version"]) for u in upgrades_of(service, 0, 5)] == [
        ("d1", "1.5.0")]


# ---- stage 3: requirements (rule 3, third sentence, and rule 4 by sets) --------------------

def needing(service, ecosystem, package, version, *requires):
    """Releases `package` `version`; `requires` are (package, introduced, fixed)."""
    service.ok(FEED, "POST", "/releases", {
        "ecosystem": ecosystem, "package": package, "version": version, "day": 0,
        "requires": [{"package": p, "range": {"introduced": low, "fixed": high}}
                     for p, low, high in requires]})


def the_spec_example(ecosystem="wren") -> Service:
    """Stage 3 "Plans": libz, api and worker at 1.0.0, and only all three together close the
    exposure."""
    service = Service(("d1", "t1", 3, EVERY_DAY))
    for version in ("1.0.0", "1.1.0", "2.0.0"):
        needing(service, ecosystem, "libz", version)
    needing(service, ecosystem, "api", "1.0.0", ("libz", None, "1.1.0"))
    needing(service, ecosystem, "api", "2.0.0", ("libz", "1.1.0", None))
    needing(service, ecosystem, "worker", "1.0.0", ("libz", None, "1.1.0"))
    needing(service, ecosystem, "worker", "2.0.0", ("libz", "1.1.0", "2.0.0"))
    advise(service, "A1", ecosystem, "libz", [(None, "1.1.0")])
    scan(service, "d1", (ecosystem, "libz", "1.0.0"), (ecosystem, "api", "1.0.0"),
         (ecosystem, "worker", "1.0.0"))
    return service


def test_S3_R6_three_slots_move_both_clients_and_the_library_together():
    for ecosystem in ("wren", "plain"):
        upgrades = upgrades_of(the_spec_example(ecosystem), 0, 3)
        assert {(u["package"], u["version"]) for u in upgrades} == {
            ("api", "2.0.0"), ("libz", "1.1.0"), ("worker", "2.0.0")}


def test_S3_R6_with_two_slots_no_set_fits_and_nothing_is_broken_to_fill_them():
    assert upgrades_of(the_spec_example(), 0, 2) == []


def _releases_of(fleet, package, running):
    return [r for r in fleet.releases[package]
            if r.key > running.key and not fleet.is_yanked(package, r.key)]


def _closing_set_exists(fleet, deployment, day, chosen, used, slots, paid, target) -> bool:
    """Every way of moving the deployment's other packages, tried one by one."""
    free = [p for p in deployment.packages if p not in chosen]
    choices = [[None] + _releases_of(fleet, p, deployment.packages[p]) for p in free]
    for combination in itertools.product(*choices):
        extra = {p: v for p, v in zip(free, combination) if v is not None}
        advisory = fleet.advisories[target]
        moved = extra.get(advisory.package)
        if moved is None or advisory.covers(moved.key):
            continue
        cost = sum(0 if p[0] != "plain" and (p, v.key) in paid else 1 for p, v in extra.items())
        if used + cost <= slots and fleet.upgrade_set_allowed(deployment, {**chosen, **extra},
                                                             day):
            return True
    return False


def _random_requiring_service(seed: int) -> Service:
    rng = random.Random(seed)
    ecosystem = rng.choice(("plain", "wren"))
    service = Service(*[(f"d{i}", "t1", rng.randint(1, 5),
                         sorted(rng.sample(EVERY_DAY, rng.randint(2, 7))))
                        for i in range(4)])
    names = ["liba", "libb", "libc", "libd"]
    versions = ["1.0.0", "1.1.0", "2.0.0", "3.0.0"]
    for name in names:
        for version in versions:
            wanted = []
            for other in rng.sample([n for n in names if n != name], rng.choice((0, 0, 1, 2))):
                low, high = sorted(rng.sample(range(4), 2))
                wanted.append((other, None if rng.random() < 0.5 else versions[low],
                               None if rng.random() < 0.4 else versions[high]))
            needing(service, ecosystem, name, version, *wanted)
    for number in range(6):
        low = rng.randrange(1, 4)
        advise(service, f"A{number}", ecosystem, rng.choice(names), [(None, versions[low])],
               rng.randint(0, 100))
    for deployment_id in service.fleet.deployment_ids:
        scan(service, deployment_id, *[(ecosystem, name, rng.choice(versions[:3]))
                                       for name in rng.sample(names, rng.randint(1, 4))])
    return service


def test_S3_R5_R6_every_plan_keeps_requirements_and_is_short_only_when_no_set_would_close():
    for seed in range(600):
        service = _random_requiring_service(seed)
        fleet, day, slots = service.fleet, seed % 7, seed % 9
        upgrades = plan(fleet, day, slots)
        assert slots_taken(upgrades) <= slots, seed
        chosen: dict = {}
        for upgrade in upgrades:
            package = (upgrade["ecosystem"], upgrade["package"])
            release = fleet.released(package, order(upgrade["ecosystem"], upgrade["version"]))
            mine = chosen.setdefault(upgrade["deployment_id"], {})
            assert package not in mine, seed
            mine[package] = release
        for deployment_id, mine in chosen.items():
            assert fleet.upgrade_set_allowed(fleet.deployments[deployment_id], mine, day), seed
        used = slots_taken(upgrades)
        if used == slots:
            continue
        paid = {(p, v.key) for mine in chosen.values() for p, v in mine.items()}
        for deployment in fleet.deployments_in_window(day):
            mine = chosen.get(deployment.deployment_id, {})
            for advisory_id in deployment.exposures:
                if fleet.advisories[advisory_id].package in mine:
                    continue
                assert not _closing_set_exists(fleet, deployment, day, mine, used, slots, paid,
                                               advisory_id), (seed, deployment.deployment_id,
                                                              advisory_id)


def test_S3_R6_a_full_fleet_with_requirements_is_planned_in_time():
    """300 deployments of 30 packages, each release of a client requiring two libraries."""
    deployments = [(f"d{i:03}", "t1", 1 + i % 5, EVERY_DAY) for i in range(300)]
    fleet = Fleet.from_reset(reset_body(*deployments))
    versions = [_version(patch) for patch in range(20)]
    libraries = [("wren", f"lib{i:02}") for i in range(40)]
    clients = [("wren", f"app{i:02}") for i in range(60)]
    rng = random.Random(3)
    for name in libraries:
        for version in versions:
            fleet.release(name, version)
    wants = {}
    for name in clients:
        wants[name] = rng.sample(libraries, 2)
        for number, version in enumerate(versions):
            fleet.release(name, version, tuple(
                Requirement(library, versions[max(0, number - 3)],
                            versions[min(19, number + 4)]) for library in wants[name]))
    for deployment_id in fleet.deployment_ids:
        running = {name: versions[2] for name in rng.sample(clients, 10)}
        for name in list(running):
            for library in wants[name]:
                running[library] = versions[2]
        fleet.scan(deployment_id, running, 0)
    for number in range(600):
        fleet.publish(f"A{number:03}", libraries[number % 40],
                      ((None, versions[3 + number % 15]),), number % 101, 100, 0)
    started = time.perf_counter()
    plan(fleet, 0, 18)
    assert time.perf_counter() - started < 4  # a guard against blow-ups; see the container figures
    started = time.perf_counter()
    plan(fleet, 0, 1000)
    assert time.perf_counter() - started < 4  # a guard against blow-ups; see the container figures


def _tangle(size: int, satisfiable: bool, together: int | None = None) -> Service:
    """One deployment of `size` wren packages tied by requirements. The first `together` of them
    (all, unless said) form a chain in which `p<n>` requires `p<n-1>` at its own generation, so
    the exposed `p0` can only move when the whole chain does; the others accept any release of
    the chain's end. Without `satisfiable`, the chain's last package has no release to follow."""
    together = together or size
    service = Service(("d1", "t1", 3, EVERY_DAY))
    names = [f"p{n}" for n in range(size)]
    for number, name in enumerate(names):
        for generation in range(1, 4):
            if not satisfiable and number == together - 1 and generation > 1:
                continue
            if not number:
                wanted = ()
            elif number < together:
                wanted = ((names[number - 1], f"{generation}.0.0", f"{generation}.5.0"),)
            else:
                wanted = ((names[together - 1], None, None),)
            needing(service, "wren", name, f"{generation}.0.0", *wanted)
    advise(service, "A1", "wren", "p0", [(None, "2.0.0")])
    scan(service, "d1", *[("wren", name, "1.0.0") for name in names])
    return service


def test_S3_R6_D32_the_largest_tangle_searched_in_full_is_answered_exactly():
    size = SEARCHED_IN_FULL
    upgrades = upgrades_of(_tangle(size, satisfiable=True), 0, size)
    assert sorted(u["package"] for u in upgrades) == sorted(f"p{n}" for n in range(size))
    assert upgrades_of(_tangle(size, satisfiable=True), 0, size - 1) == []
    assert upgrades_of(_tangle(size, satisfiable=False), 0, size) == []


def test_S3_R6_a_set_of_three_or_four_is_found_among_ten_tied_packages():
    for together in (3, 4):
        upgrades = upgrades_of(_tangle(10, True, together), 0, together)
        closing = {u["package"] for u in upgrades}
        assert closing == {f"p{n}" for n in range(together)}, together


def test_S3_R6_D32_a_tangle_beyond_it_is_still_answered_within_the_time_limit():
    size = 3 * SEARCHED_IN_FULL
    assert len(upgrades_of(_tangle(size, satisfiable=True), 0, size)) == size


def test_S3_R6_D33_a_plan_stops_at_the_hard_limit_keeps_rule_3_and_says_so(capsys):
    fleet = _tangle(10, True).fleet
    limit, planner.HARD_STOP = planner.HARD_STOP, -1.0      # as if no time were left at all
    try:
        assert plan(fleet, 0, 10) == []
    finally:
        planner.HARD_STOP = limit
    assert "cut at the time limit" in capsys.readouterr().err
    assert len(plan(fleet, 0, 10)) == 10
    assert "cut at the time limit" not in capsys.readouterr().err


# ---- stage 4: accepted risk, withdrawals and upgrades that fail --------------------------

def two_exposures(deployments=(("d1", "t1", 3, EVERY_DAY),)) -> Service:
    service = Service(*deployments)
    for package in ("liba", "libb"):
        for version in ("1.0.0", "2.0.0"):
            release(service, "plain", package, version)
    advise(service, "heavy", "plain", "liba", [(None, "2.0.0")], severity=80)
    advise(service, "light", "plain", "libb", [(None, "2.0.0")], severity=20)
    for deployment_id in service.fleet.deployment_ids:
        scan(service, deployment_id, ("plain", "liba", "1.0.0"), ("plain", "libb", "1.0.0"))
    return service


def test_S4_R11_an_accepted_exposure_does_not_take_the_slot():
    service = two_exposures()
    assert [u["package"] for u in upgrades_of(service, 0, 1)] == ["liba"]
    service.fleet.acceptances.add("d1", "heavy", 0, 40)
    assert [u["package"] for u in upgrades_of(service, 7, 1)] == ["libb"]
    # Once the acceptance has run out, it counts again.
    assert [u["package"] for u in upgrades_of(service, 41, 1)] == ["liba"]


def test_S4_R2_a_withdrawn_advisory_is_no_longer_planned_for():
    service = two_exposures()
    service.ok(FEED, "POST", "/advisories/heavy/withdrawal", {"day": 0})
    assert [u["package"] for u in upgrades_of(service, 0, 1)] == ["libb"]


def test_S4_R12_a_team_whose_upgrades_do_not_show_waits_behind_one_whose_do():
    deployments = tuple((f"d{i}", "t1" if i < 4 else "t2", 5 if i < 4 else 3, EVERY_DAY)
                        for i in range(8))
    service = two_exposures(deployments)
    assert {u["deployment_id"] for u in upgrades_of(service, 0, 4)} == {"d0", "d1", "d2", "d3"}
    # t1 carries none of them out; t2 has not been asked yet, and is served before t1 now.
    assert {u["deployment_id"] for u in upgrades_of(service, 1, 4)} == {"d4", "d5", "d6", "d7"}


def test_S4_R12_a_team_that_carried_its_upgrades_out_keeps_its_place():
    deployments = (("d0", "t1", 5, EVERY_DAY), ("d1", "t2", 3, EVERY_DAY))
    service = two_exposures(deployments)
    assert [u["deployment_id"] for u in upgrades_of(service, 0, 1)] == ["d0"]
    scan(service, "d0", ("plain", "liba", "2.0.0"), ("plain", "libb", "1.0.0"))
    assert [(u["deployment_id"], u["package"]) for u in upgrades_of(service, 1, 1)] == [
        ("d1", "liba")]
