"""Stage 3 in the domain: `requires` on releases (D24), `via` on exposures (D26) and what
rule 3 allows a plan to upgrade together (D27)."""
import itertools
import random

import pytest

from exposure.domain import Version
from exposure.versions import order
from test_domain_support import FEED, OPS, SCANNER, Service

EVERY_DAY = [0, 1, 2, 3, 4, 5, 6]


def needs(package: str, introduced: str | None = None, fixed: str | None = None) -> dict:
    return {"package": package, "range": {"introduced": introduced, "fixed": fixed}}


def release(service: Service, package: str, version: str, *requires, ecosystem: str = "wren",
            day: int = 0) -> dict:
    body = {"ecosystem": ecosystem, "package": package, "version": version, "day": day}
    if requires:
        body["requires"] = list(requires)
    return service.ok(FEED, "POST", "/releases", body)["release"]


def scan(service: Service, deployment_id: str, day: int = 0, ecosystem: str = "wren",
         **running) -> None:
    packages = [{"ecosystem": ecosystem, "package": p, "version": v}
                for p, v in running.items()]
    service.ok(SCANNER, "POST", f"/deployments/{deployment_id}/scans",
               {"day": day, "packages": packages})


def advise(service: Service, advisory_id: str, package: str, fixed: str | None = None,
           ecosystem: str = "wren") -> None:
    service.ok(FEED, "POST", "/advisories", {
        "advisory_id": advisory_id, "ecosystem": ecosystem, "package": package, "day": 0,
        "ranges": [{"introduced": None, "fixed": fixed}], "severity": 50, "likelihood": 1})


def vias(service: Service) -> dict:
    return {row["package"]: row["via"] for row in service.exposures("?limit=500")}


def one_deployment() -> Service:
    return Service(("d1", "t1", 3, EVERY_DAY))


# ---- requires on a release (D24) ----------------------------------------------------------

def test_S3_R1_a_release_record_shows_its_requirements_as_given():
    service = Service()
    wanted = [needs("libz", "1.2", "2.0"), needs("liba"), needs("libb", None, "1!0")]
    record = release(service, "app", "2.1", *wanted, ecosystem="heron", day=3)
    assert record == {"ecosystem": "heron", "package": "app", "version": "2.1", "day": 3,
                      "requires": wanted}
    assert release(service, "libz", "1.0.0", day=3)["requires"] == []
    assert service.ok(FEED, "POST", "/releases", {
        "package": "libz", "version": "1.0.0", "day": 3, "requires": []})["release"][
            "requires"] == []


def test_S3_R1_ten_requirements_are_accepted():
    service = Service()
    release(service, "app", "1.0.0", *[needs(f"lib{i}") for i in range(10)])


@pytest.mark.parametrize("requires", [
    None, {}, "libz", [None], ["libz"],
    [needs(f"lib{i}") for i in range(11)],
    [needs("app")],
    [needs("libz"), needs("libz", "1.0.0")],
    [{"package": "libz"}],
    [{"range": {"introduced": None, "fixed": None}}],
    [{**needs("libz"), "ecosystem": "wren"}],
    [{"package": "Libz", "range": {"introduced": None, "fixed": None}}],
    [{"package": "libz", "range": None}],
    [{"package": "libz", "range": {"introduced": None}}],
    [{"package": "libz", "range": {"introduced": None, "fixed": None, "x": 1}}],
    [needs("libz", "1.0")],
    [needs("libz", "2.0.0", "1.0.0")],
    [needs("libz", "1.0.0+a", "1.0.0+b")],
])
def test_S3_R1_a_bad_requires_is_refused(requires):
    body = {"ecosystem": "wren", "package": "app", "version": "1.0.0", "day": 0,
            "requires": requires}
    assert Service().refused(FEED, "POST", "/releases", body) == (422, "validation_failed")


def test_S3_R1_a_yank_takes_no_requires():
    service = Service()
    release(service, "libz", "1.0.0")
    body = {"ecosystem": "wren", "package": "libz", "version": "1.0.0", "day": 0,
            "requires": []}
    assert service.refused(FEED, "POST", "/yanks", body) == (422, "validation_failed")


# ---- top-level packages and via (D26) -----------------------------------------------------

def test_S3_R3_via_names_the_top_level_packages_that_reach_the_package():
    service = one_deployment()
    release(service, "libz", "1.0.0")
    release(service, "mid", "1.0.0", needs("libz"))
    release(service, "worker", "1.0.0", needs("mid"))
    release(service, "api", "1.0.0", needs("libz", "9.0.0"))  # does not hold: still required
    release(service, "solo", "1.0.0", needs("absent"))  # not run: ignored
    for number, package in enumerate(("libz", "mid", "worker", "api", "solo")):
        advise(service, f"A{number}", package)
    scan(service, "d1", libz="1.0.0", mid="1.0.0", worker="1.0.0", api="1.0.0", solo="1.0.0")
    assert vias(service) == {"libz": ["api", "worker"], "mid": ["worker"],
                             "worker": ["worker"], "api": ["api"], "solo": ["solo"]}


def test_S3_R3_a_cycle_no_top_level_package_reaches_has_an_empty_via():
    service = one_deployment()
    release(service, "a", "1.0.0", needs("b"))
    release(service, "b", "1.0.0", needs("a"), needs("c"))
    release(service, "c", "1.0.0")
    release(service, "top", "1.0.0", needs("x"))
    release(service, "x", "1.0.0", needs("y"))
    release(service, "y", "1.0.0", needs("x"))
    for package in "abcxy":
        advise(service, f"A-{package}", package)
    scan(service, "d1", a="1.0.0", b="1.0.0", c="1.0.0", top="1.0.0", x="1.0.0", y="1.0.0")
    assert vias(service) == {"a": [], "b": [], "c": [], "x": ["top"], "y": ["top"]}


def test_S3_R3_via_follows_every_scan_and_the_exposure_stays_the_same():
    service = one_deployment()
    release(service, "libz", "1.0.0")
    release(service, "libz", "1.1.0")
    release(service, "api", "1.0.0", needs("libz"))
    release(service, "api", "2.0.0")
    advise(service, "A1", "libz")
    scan(service, "d1", libz="1.0.0", api="2.0.0")
    [first] = service.exposures()
    assert first["via"] == ["libz"]
    scan(service, "d1", day=3, libz="1.1.0", api="1.0.0")
    [second] = service.exposures()
    assert (second["via"], second["version"], second["opened_day"]) == (["api"], "1.1.0", 0)
    scan(service, "d1", day=4, libz="1.1.0")
    assert service.exposures()[0]["via"] == ["libz"]


def test_S3_R2_the_release_that_is_the_same_version_decides_what_is_required():
    """D25."""
    service = one_deployment()
    release(service, "libz", "1.0", ecosystem="heron")
    release(service, "api", "2.0", needs("libz"), ecosystem="heron")
    advise(service, "A1", "libz", ecosystem="heron")
    scan(service, "d1", ecosystem="heron", libz="1.0.0", api="2.0.0")
    assert vias(service) == {"libz": ["api"]}


def test_S3_R3_one_name_in_two_ecosystems_keeps_its_own_requirements():
    service = one_deployment()
    release(service, "libz", "1.0.0")
    release(service, "api", "1.0.0", needs("libz"))
    release(service, "libz", "1.0.0", ecosystem="plain")
    advise(service, "A1", "libz")
    advise(service, "A2", "libz", ecosystem="plain")
    service.ok(SCANNER, "POST", "/deployments/d1/scans", {"day": 0, "packages": [
        {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
        {"ecosystem": "wren", "package": "api", "version": "1.0.0"},
        {"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]})
    assert [(row["ecosystem"], row["via"]) for row in service.exposures()] == [
        ("wren", ["api"]), ("plain", ["libz"])]


def _via_by_search(fleet, deployment) -> dict:
    """The words of the spec: walk from every top-level package."""
    running = deployment.packages
    edges = {p: [r.package for r in fleet.requirements(p, v.key) if r.package in running]
             for p, v in running.items()}
    tops = [p for p in running if not any(p in listed for listed in edges.values())]
    found = {p: set() for p in running}
    for top in tops:
        seen, stack = {top}, [top]
        while stack:
            package = stack.pop()
            found[package].add(top[1])
            for required in edges[package]:
                if required not in seen:
                    seen.add(required)
                    stack.append(required)
    return {p: sorted(names) for p, names in found.items()}


def test_S3_R3_via_agrees_with_a_search_on_random_requirement_graphs():
    rng = random.Random(5)
    for seed in range(150):
        service = one_deployment()
        names = [f"p{i}" for i in range(9)]
        rng.shuffle(names)
        for name in names:
            others = [n for n in names if n != name]
            release(service, name, "1.0.0",
                    *[needs(n) for n in rng.sample(others, rng.choice((0, 0, 1, 1, 2, 3)))])
        scan(service, "d1", **{name: "1.0.0" for name in rng.sample(names, rng.randint(0, 9))})
        deployment = service.fleet.deployments["d1"]
        assert deployment.via == _via_by_search(service.fleet, deployment), seed


# ---- what rule 3 allows together (D27) ----------------------------------------------------

def version(text: str) -> Version:
    return Version(order("wren", text), text)


def allowed(service: Service, day: int = 0, **upgrades) -> bool:
    fleet = service.fleet
    return fleet.upgrade_set_allowed(
        fleet.deployments["d1"],
        {("wren", name): version(text) for name, text in upgrades.items()}, day)


def the_spec_example() -> Service:
    """"a deployment runs libz, api and worker at 1.0.0. Both clients require libz below
    1.1.0 ..." """
    service = Service(("d1", "t1", 3, [0, 1]))
    release(service, "libz", "1.0.0")
    release(service, "libz", "1.1.0")
    release(service, "libz", "2.0.0")
    release(service, "api", "1.0.0", needs("libz", None, "1.1.0"))
    release(service, "api", "2.0.0", needs("libz", "1.1.0"))
    release(service, "worker", "1.0.0", needs("libz", None, "1.1.0"))
    release(service, "worker", "2.0.0", needs("libz", "1.1.0", "2.0.0"))
    advise(service, "A1", "libz", fixed="1.1.0")
    scan(service, "d1", libz="1.0.0", api="1.0.0", worker="1.0.0")
    return service


def test_S3_R4_the_spec_example_moves_both_clients_with_the_library():
    service = the_spec_example()
    every = {"libz": ("1.1.0", "2.0.0"), "api": ("2.0.0",), "worker": ("2.0.0",)}
    good = []
    for count in (1, 2, 3):
        for chosen in itertools.combinations(sorted(every), count):
            for texts in itertools.product(*(every[name] for name in chosen)):
                if allowed(service, **dict(zip(chosen, texts))):
                    good.append(dict(zip(chosen, texts)))
    assert good == [{"api": "2.0.0", "libz": "1.1.0", "worker": "2.0.0"}]


def test_S3_R4_window_freeze_release_yank_and_newer_still_hold():
    service = Service(("d1", "t1", 3, [0, 1]))
    for text in ("1.0.0", "2.0.0", "3.0.0"):
        release(service, "libz", text)
    scan(service, "d1", libz="2.0.0")
    assert allowed(service, libz="3.0.0") and allowed(service, day=1, libz="3.0.0")
    assert not allowed(service, day=2, libz="3.0.0")  # outside the window
    assert not allowed(service, libz="1.0.0")  # older
    assert not allowed(service, libz="2.0.0+build")  # the same version
    assert not allowed(service, libz="4.0.0")  # not released
    assert not allowed(service, liba="3.0.0")  # not run
    service.ok(OPS, "POST", "/freezes", {"deployment_id": "d1", "from": 1, "until": 1, "day": 0})
    assert not allowed(service, day=1, libz="3.0.0")
    service.ok(FEED, "POST", "/yanks",
               {"ecosystem": "wren", "package": "libz", "version": "3.0.0", "day": 0})
    assert not allowed(service, libz="3.0.0")


def test_S3_R4_a_requirement_on_a_package_not_run_does_not_hold():
    service = one_deployment()
    release(service, "api", "1.0.0")
    release(service, "api", "2.0.0", needs("libz"))
    scan(service, "d1", api="1.0.0")
    assert not allowed(service, api="2.0.0")


def test_S3_R4_requirements_among_packages_not_upgraded_are_not_checked():
    service = one_deployment()
    release(service, "libz", "1.0.0")
    release(service, "api", "1.0.0", needs("libz", "5.0.0"))  # already broken
    release(service, "other", "1.0.0")
    release(service, "other", "2.0.0")
    scan(service, "d1", libz="1.0.0", api="1.0.0", other="1.0.0")
    assert allowed(service, other="2.0.0")


def _rule_three(fleet, deployment, upgrades) -> bool:
    """D27 on the versions after the upgrades, without any index."""
    after = {**deployment.packages, **upgrades}
    for package in upgrades:
        for requirement in fleet.requirements(package, after[package].key):
            if requirement.package not in after or \
                    not requirement.holds(after[requirement.package].key):
                return False
        for other, running in after.items():
            for requirement in fleet.requirements(other, running.key):
                if requirement.package == package and \
                        not requirement.holds(after[package].key):
                    return False
    return True


def test_S3_R4_the_validator_agrees_with_rule_3_checked_in_full():
    rng = random.Random(9)
    names, texts = ["a", "b", "c", "d"], ["1.0.0", "2.0.0", "3.0.0"]
    for seed in range(60):
        service = one_deployment()
        for name in names:
            for text in texts:
                requires = []
                for other in rng.sample([n for n in names if n != name],
                                        rng.choice((0, 0, 1, 2))):
                    low, high = sorted(rng.sample([None, *texts, None], 2),
                                       key=lambda t: t or "")
                    if low is not None and low == high:
                        low = None
                    low, high = (None, high) if low is None else (low, high)
                    requires.append(needs(other, low, high))
                release(service, name, text, *requires)
        run = rng.sample(names, rng.randint(1, 4))
        scan(service, "d1", **{name: rng.choice(texts[:2]) for name in run})
        deployment = service.fleet.deployments["d1"]
        for _ in range(40):
            upgrades = {("wren", name): version(rng.choice(texts))
                        for name in rng.sample(run, rng.randint(1, len(run)))}
            newer = all(v.key > deployment.packages[p].key for p, v in upgrades.items())
            want = newer and _rule_three(service.fleet, deployment, upgrades)
            got = service.fleet.upgrade_set_allowed(deployment, upgrades, 0)
            assert got == want, (seed, upgrades)


@pytest.mark.parametrize("row", [
    {"package": ["libz"], "version": "1.0.0"},
    {"package": "libz", "version": {"v": 1}},
    {"package": "libz", "version": 1.0},
    {"ecosystem": ["wren"], "package": "libz", "version": "1.0.0"},
    {"ecosystem": None, "package": "libz", "version": "1.0.0"},
    {"ecosystem": "pip", "package": "libz", "version": "1.0.0"},
    {"package": "Libz", "version": "1.0.0"},
    {"package": "libz", "version": "1.0" * 100},
])
def test_S3_R1_a_bad_scan_row_is_refused_each_time_it_is_sent(row):
    service = one_deployment()
    for _ in range(2):  # a refused entry is not remembered as readable
        assert service.refused(SCANNER, "POST", "/deployments/d1/scans", {
            "day": 0, "packages": [row]}) == (422, "validation_failed")


def test_S3_R6_packages_and_via_are_replaced_and_never_edited_in_place():
    """D31: the history keeps the dicts it was given, so whatever is done to a deployment
    later must leave them as they were."""
    service = one_deployment()
    for package, texts in (("libz", ("1.0.0", "1.1.0")), ("liba", ("1.0.0",))):
        for text in texts:
            release(service, package, text)
    release(service, "api", "1.0.0", needs("libz"))
    release(service, "api", "2.0.0", needs("liba"))
    deployment = service.fleet.deployments["d1"]
    held = []

    def hold() -> None:
        held.append((deployment.packages, deployment.via, dict(deployment.packages),
                     {package: list(names) for package, names in deployment.via.items()}))

    hold()  # before the first scan
    for running in (dict(libz="1.0.0", api="1.0.0"),
                    dict(libz="1.1.0", api="1.0.0"),   # a version changes
                    dict(libz="1.1.0", api="2.0.0", liba="1.0.0"),  # via changes
                    dict(libz="1.1.0", api="2.0.0", liba="1.0.0"),  # nothing changes
                    dict(liba="1.0.0"),  # packages go
                    {}):
        scan(service, "d1", **running)
        hold()
    advise(service, "A1", "liba")
    scan(service, "d1", liba="1.0.0")
    hold()
    service.ok(OPS, "POST", "/deployments/d1/changes", {"day": 0, "criticality": 1})
    for number, (packages, via, packages_then, via_then) in enumerate(held):
        assert packages == packages_then, number
        assert via == via_then, number
