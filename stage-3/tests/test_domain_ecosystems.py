"""Stage 2 in the domain: packages in ecosystems, yanked releases and freezes."""
import random

import pytest

from exposure.versions import order
from test_domain_support import FEED, OPS, SCANNER, Service

ECOSYSTEMS = ("plain", "wren", "heron", "crane")


def release(service: Service, ecosystem: str, version: str, package: str = "libz",
            day: int = 0) -> dict:
    return service.ok(FEED, "POST", "/releases", {
        "ecosystem": ecosystem, "package": package, "version": version, "day": day})["release"]


def advise(service: Service, ecosystem: str, advisory_id: str = "A1", introduced=None,
           fixed=None, package: str = "libz", day: int = 0) -> dict:
    return service.ok(FEED, "POST", "/advisories", {
        "advisory_id": advisory_id, "ecosystem": ecosystem, "package": package,
        "ranges": [{"introduced": introduced, "fixed": fixed}],
        "severity": 75, "likelihood": 100, "day": day})["advisory"]


def scan(service: Service, deployment_id: str, *running, day: int = 0) -> dict:
    """`running` is (ecosystem, package, version) triples."""
    return service.ok(SCANNER, "POST", f"/deployments/{deployment_id}/scans", {
        "day": day, "packages": [{"ecosystem": e, "package": p, "version": v}
                                 for e, p, v in running]})["deployment"]


def pairs(rows) -> list:
    return [(row["deployment_id"], row["advisory_id"]) for row in rows]


# ---- ecosystems ---------------------------------------------------------------------------

def test_S2_R1_one_name_in_two_ecosystems_is_two_packages():
    service = Service()
    release(service, "wren", "1.0.0")
    release(service, "plain", "1.0.0")
    advise(service, "wren")
    scan(service, "d1", ("wren", "libz", "1.0.0"), ("plain", "libz", "1.0.0"))
    [row] = service.exposures()
    assert (row["advisory_id"], row["ecosystem"], row["package"]) == ("A1", "wren", "libz")
    advise(service, "plain", "A2")
    assert [(e["advisory_id"], e["ecosystem"]) for e in service.exposures()] == [
        ("A1", "wren"), ("A2", "plain")]


def test_S2_R2_without_the_field_a_package_is_plain():
    service = Service()
    answer = service.ok(FEED, "POST", "/releases",
                        {"package": "libz", "version": "1.0.0", "day": 0})
    assert answer["release"]["ecosystem"] == "plain"
    assert service.refused(FEED, "POST", "/releases", {
        "ecosystem": "plain", "package": "libz", "version": "1.0.0",
        "day": 0}) == (409, "already_released")


@pytest.mark.parametrize("ecosystem", ["pip", "Plain", "", None, 1, ["wren"], {}])
def test_S2_R2_any_other_ecosystem_is_refused_everywhere(ecosystem):
    service = Service()
    named = {"ecosystem": ecosystem, "package": "libz"}
    calls = [
        (FEED, "/releases", {**named, "version": "1.0.0", "day": 0}),
        (FEED, "/yanks", {**named, "version": "1.0.0", "day": 0}),
        (FEED, "/advisories", {**named, "advisory_id": "A1", "severity": 1, "likelihood": 1,
                               "ranges": [{"introduced": None, "fixed": None}], "day": 0}),
        (SCANNER, "/deployments/d1/scans",
         {"day": 0, "packages": [{**named, "version": "1.0.0"}]}),
    ]
    for token, url, body in calls:
        assert service.refused(token, "POST", url, body) == (422, "validation_failed"), url


def test_S2_R3_every_record_that_names_a_package_carries_its_ecosystem():
    service = Service()
    assert release(service, "heron", "2.0") == {
        "ecosystem": "heron", "package": "libz", "version": "2.0", "day": 0, "requires": []}
    assert advise(service, "heron")["ecosystem"] == "heron"
    record = scan(service, "d1", ("heron", "libz", "2.0"))
    assert record["packages"] == [{"ecosystem": "heron", "package": "libz", "version": "2.0"}]
    assert service.exposures()[0]["ecosystem"] == "heron"


def test_S2_R4_a_deployments_packages_are_in_ecosystem_then_name_order():
    service = Service()
    running = [("wren", "a", "1.0.0"), ("crane", "z", "1.0"), ("plain", "b", "1.0.0"),
               ("heron", "c", "1.0"), ("crane", "a", "1.0")]
    for ecosystem, package, version in running:
        release(service, ecosystem, version, package)
    record = scan(service, "d1", *running)
    assert [(p["ecosystem"], p["package"]) for p in record["packages"]] == [
        ("crane", "a"), ("crane", "z"), ("heron", "c"), ("plain", "b"), ("wren", "a")]


def _four_of_each(service: Service) -> list:
    """d1, d2 and d3 each exposed once in every ecosystem, one of them twice in wren."""
    running = []
    for number, ecosystem in enumerate(ECOSYSTEMS):
        release(service, ecosystem, "1.0.0")
        advise(service, ecosystem, f"A{number}")
        running.append((ecosystem, "libz", "1.0.0"))
    advise(service, "wren", "A9")
    for deployment_id in ("d1", "d2", "d3"):
        scan(service, deployment_id, *running)
    return running


def test_S2_R5_the_ecosystem_filter_lists_only_that_ecosystem_and_pages_through_it():
    service = Service()
    _four_of_each(service)
    want = [("d1", "A1"), ("d1", "A9"), ("d2", "A1"), ("d2", "A9"), ("d3", "A1"), ("d3", "A9")]
    assert pairs(service.exposures("?ecosystem=wren")) == want
    page = service.ok(OPS, "GET", "/exposures?ecosystem=wren&limit=4")
    assert (pairs(page["exposures"]), page["has_more"]) == (want[:4], True)
    page = service.ok(OPS, "GET", "/exposures?ecosystem=wren&limit=4&after=d2/A9")
    assert (pairs(page["exposures"]), page["has_more"]) == (want[4:], False)
    assert service.ok(OPS, "GET", "/exposures?ecosystem=wren&limit=6")["has_more"] is False
    assert pairs(service.exposures("?ecosystem=crane&deployment_id=d2")) == [("d2", "A3")]
    assert pairs(service.exposures("?ecosystem=wren", token="token-t2")) == want[2:4]
    assert len(service.exposures()) == 15


@pytest.mark.parametrize("query", ["?ecosystem=", "?ecosystem=pip", "?ecosystem=Wren",
                                   "?ecosystem=wren&ecosystem=wren"])
def test_S2_R5_any_other_filter_value_is_refused(query):
    assert Service().refused(OPS, "GET", "/exposures" + query) == (422, "validation_failed")


def test_S2_R5_the_filter_follows_closing_and_reopening():
    service = Service()
    running = _four_of_each(service)
    scan(service, "d1", *[row for row in running if row[0] != "wren"])
    assert pairs(service.exposures("?ecosystem=wren&deployment_id=d1")) == []
    scan(service, "d1", *running)
    assert pairs(service.exposures("?ecosystem=wren&deployment_id=d1")) == [
        ("d1", "A1"), ("d1", "A9")]


# ---- versions in records and comparisons ---------------------------------------------------

@pytest.mark.parametrize("ecosystem,version", [
    ("plain", "1.0"), ("wren", "1.0"), ("wren", "1.0.0-01"), ("heron", "1.0.0.0.0.0"),
    ("crane", "a1"), ("heron", "1.0-1"), ("wren", "1.0.0+" + "a" * 60), ("crane", 1.0)])
def test_S2_R6_text_that_is_not_a_version_of_the_ecosystem_is_refused(ecosystem, version):
    body = {"ecosystem": ecosystem, "package": "libz", "version": version, "day": 0}
    assert Service().refused(FEED, "POST", "/releases", body) == (422, "validation_failed")


@pytest.mark.parametrize("ecosystem,released,again", [
    ("heron", "2.0", "2.0.0"), ("heron", "2.0", "0!2.0"), ("wren", "1.0.0", "1.0.0+b1"),
    ("crane", "1.0", "0:1.0-0")])
def test_S2_R7_the_same_version_written_another_way_is_the_same_release(ecosystem, released,
                                                                          again):
    service = Service()
    release(service, ecosystem, released)
    body = {"ecosystem": ecosystem, "package": "libz", "version": again, "day": 0}
    assert service.refused(FEED, "POST", "/releases", body) == (409, "already_released")
    record = scan(service, "d1", (ecosystem, "libz", again))
    assert record["packages"][0]["version"] == again  # as the scan wrote it
    answer = service.ok(FEED, "POST", "/yanks", body)
    assert answer["yank"]["version"] == released  # as it was released
    assert service.refused(FEED, "POST", "/yanks", {
        **body, "version": released}) == (409, "already_yanked")


def test_S2_R8_ranges_and_exposures_keep_the_text_they_were_given():
    service = Service()
    release(service, "heron", "1.0")
    advisory = advise(service, "heron", introduced="0!1", fixed="2.0.0")
    assert advisory["ranges"] == [{"introduced": "0!1", "fixed": "2.0.0"}]
    assert service.ok(OPS, "GET", "/advisories/A1")["advisory"]["ranges"] == advisory["ranges"]
    scan(service, "d1", ("heron", "libz", "1.0"))
    [first] = service.exposures()
    scan(service, "d1", ("heron", "libz", "1.0.0"), day=3)
    [second] = service.exposures()
    assert (second["version"], second["opened_day"], second["fix_by"]) == (
        "1.0.0", first["opened_day"], first["fix_by"])


@pytest.mark.parametrize("ecosystem,introduced,fixed", [
    ("heron", "2.0", "2.0.0"), ("wren", "1.0.0+a", "1.0.0+b"), ("crane", "1.0", "0:1.0-0"),
    ("wren", "1.0.0", "1.0.0-rc.1")])
def test_S2_R6_a_range_is_ordered_in_its_ecosystem(ecosystem, introduced, fixed):
    body = {"advisory_id": "A1", "ecosystem": ecosystem, "package": "libz", "severity": 1,
            "likelihood": 1, "ranges": [{"introduced": introduced, "fixed": fixed}], "day": 0}
    assert Service().refused(FEED, "POST", "/advisories", body) == (422, "validation_failed")


def test_S2_R19_one_scan_names_a_package_once_however_the_ecosystem_is_written():
    service = Service()
    release(service, "plain", "1.0.0")
    body = {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"},
                                   {"ecosystem": "plain", "package": "libz",
                                    "version": "1.0.0"}]}
    assert service.refused(SCANNER, "POST", "/deployments/d1/scans",
                           body) == (422, "validation_failed")


def test_S2_R2_exposures_match_the_ranges_in_each_ecosystems_order():
    """Random scans and advisories: what is open is exactly what is covered."""
    versions = {
        "plain": ["1.0.0", "1.9.0", "1.10.0"],
        "wren": ["1.0.0-alpha", "1.0.0-rc.1", "1.0.0", "1.1.0"],
        "heron": ["1.0.dev0", "1.0rc1", "1.0", "1.0.post1", "1!0.1"],
        "crane": ["1.0~rc1-1", "1.0", "1.0-1", "1.0+dfsg-1", "1:0.1"],
    }
    rng = random.Random(3)
    service = Service(*[(f"d{i}", "t1", 1 + i % 5, [0]) for i in range(5)])
    for ecosystem, texts in versions.items():
        for text in texts:
            release(service, ecosystem, text)
    fleet = service.fleet
    for step in range(200):
        ecosystem = rng.choice(ECOSYSTEMS)
        if rng.random() < 0.2:
            low, high = sorted(rng.sample(range(len(versions[ecosystem])), 2))
            advise(service, ecosystem, f"A{step}", versions[ecosystem][low],
                   versions[ecosystem][high])
        else:
            running = [(e, "libz", rng.choice(versions[e]))
                       for e in rng.sample(ECOSYSTEMS, rng.randint(0, 4))]
            scan(service, f"d{rng.randrange(5)}", *running)
        want = sorted(
            (deployment_id, advisory.advisory_id)
            for deployment_id, deployment in fleet.deployments.items()
            for advisory in fleet.advisories.values()
            for package, running in deployment.packages.items()
            if package == advisory.package and any(
                (low is None or order(package[0], low.text) <= order(package[0], running.text))
                and (high is None or
                     order(package[0], running.text) < order(package[0], high.text))
                for low, high in advisory.ranges))
        assert pairs(service.exposures("?limit=500")) == want, step
        assert service.summary()["open_exposures"] == len(want)


# ---- yanked releases -----------------------------------------------------------------------

def test_S2_R14_a_yank_names_a_released_version_once():
    service = Service()
    release(service, "heron", "2.0")
    body = {"ecosystem": "heron", "package": "libz", "version": "2.0.0", "day": 9}
    status, answer = service.call(FEED, "POST", "/yanks", body)
    assert (status, answer) == (200, {"yank": {**body, "version": "2.0"}})
    assert service.fleet.max_day == 9
    assert service.refused(FEED, "POST", "/yanks", body) == (409, "already_yanked")
    assert service.refused(FEED, "POST", "/yanks", {
        **body, "version": "3.0"}) == (409, "unknown_release")
    assert service.refused(FEED, "POST", "/yanks", {
        **body, "ecosystem": "plain", "version": "2.0.0"}) == (409, "unknown_release")


@pytest.mark.parametrize("body", [
    {"package": "libz", "version": "1.0", "day": 0},
    {"package": "libz", "day": 0},
    {"package": "libz", "version": "1.0.0"},
    {"package": "libz", "version": "1.0.0", "day": 0, "reason": "bad"},
])
def test_S2_R14_a_bad_yank_is_refused(body):
    assert Service().refused(FEED, "POST", "/yanks", body) == (422, "validation_failed")


def test_S2_R15_a_yanked_release_can_still_be_scanned_and_stays_released():
    service = Service()
    release(service, "wren", "1.0.0")
    release(service, "wren", "1.1.0")
    advise(service, "wren", fixed="1.1.0")
    scan(service, "d1", ("wren", "libz", "1.0.0"))
    service.ok(FEED, "POST", "/yanks", {"ecosystem": "wren", "package": "libz",
                                        "version": "1.0.0", "day": 0})
    assert len(service.exposures()) == 1
    scan(service, "d2", ("wren", "libz", "1.0.0"))
    assert len(service.exposures()) == 2
    fleet, package = service.fleet, ("wren", "libz")
    assert [v.text for v in fleet.releases[package]] == ["1.0.0", "1.1.0"]
    assert fleet.is_yanked(package, order("wren", "1.0.0"))
    assert not fleet.is_yanked(package, order("wren", "1.1.0"))


def test_S2_R15_releases_are_kept_in_their_ecosystems_order():
    service = Service()
    for text in ("1!0.1", "1.0", "1.0rc1", "1.0.post1", "1.0.dev0"):
        release(service, "heron", text)
    assert [v.text for v in service.fleet.releases["heron", "libz"]] == [
        "1.0.dev0", "1.0rc1", "1.0", "1.0.post1", "1!0.1"]


# ---- freezes -------------------------------------------------------------------------------

def freeze(service: Service, token: str, deployment_id: str = "d1", start: int = 12,
           until: int = 15, day: int = 10):
    body = {"deployment_id": deployment_id, "from": start, "until": until, "day": day}
    return service.call(token, "POST", "/freezes", body)


def test_S2_R16_a_team_freezes_its_own_and_ops_any():
    service = Service()
    status, answer = freeze(service, "token-t1")
    assert (status, answer) == (201, {"freeze": {
        "deployment_id": "d1", "from": 12, "until": 15, "day": 10}})
    assert freeze(service, OPS, "d2")[0] == 201
    assert freeze(service, "token-t2")[1]["error"]["code"] == "not_found"
    assert freeze(service, OPS, "d9")[1]["error"]["code"] == "not_found"
    assert freeze(service, FEED)[0] == 403
    assert freeze(service, SCANNER)[0] == 403
    assert freeze(service, OPS, day=9, start=9)[1]["error"]["code"] == "stale_time"
    # The day is checked before the deployment is looked for.
    assert freeze(service, OPS, "d9", start=9, day=9)[1]["error"]["code"] == "stale_time"


@pytest.mark.parametrize("change", [
    {"from": 9}, {"until": 11}, {"from": -1}, {"until": None}, {"from": 12.0},
    {"day": -1}, {"deployment_id": "a/b"}, {"deployment_id": 1}, {"reason": "x"},
])
def test_S2_R16_a_bad_freeze_is_refused(change):
    body = {"deployment_id": "d9", "from": 12, "until": 15, "day": 10, **change}
    assert Service().refused(OPS, "POST", "/freezes", body) == (422, "validation_failed")


def test_S2_R16_a_freeze_of_one_day_that_is_today_is_accepted():
    assert freeze(Service(), OPS, start=10, until=10, day=10)[0] == 201


def test_S2_R17_a_frozen_deployment_is_left_out_on_every_day_of_each_freeze():
    service = Service()
    freeze(service, OPS, "d3", 12, 15, 0)
    freeze(service, OPS, "d3", 20, 20, 0)
    deployment = service.fleet.deployments["d3"]
    assert [day for day in range(10, 23) if deployment.is_frozen(day)] == [12, 13, 14, 15, 20]
    # d3 patches every day; day 14 is also d1's and d2's day of the week.
    in_window = {day: [d.deployment_id for d in service.fleet.deployments_in_window(day)]
                 for day in (11, 12, 14, 16)}
    assert in_window == {11: ["d3"], 12: [], 14: ["d1", "d2"], 16: ["d3"]}
