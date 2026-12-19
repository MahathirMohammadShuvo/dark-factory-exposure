"""Stage-3 requirements that no other test exercised (S3-W7), found by reading the stage-3
text against the tests of main 57ba233."""
from pathlib import Path

import pytest

import test_domain_service
from exposure.domain import Version
from exposure.versions import order
from test_domain_requires import advise, needs, release, scan
from test_domain_service import Running
from test_domain_support import FEED, OPS, SCANNER, Service, reset_body

STAGE_2 = Path(__file__).resolve().parents[2] / "stage-2"


def vias(rows: list) -> dict:
    return {row["package"]: row["via"] for row in rows}


def pairs(rows: list) -> list:
    return [(row["deployment_id"], row["advisory_id"]) for row in rows]


# ---- via ----------------------------------------------------------------------------------

def test_S3_R3_via_is_in_package_order_compared_as_strings():
    service = Service()
    release(service, "libz", "1.0.0")
    for name in ("b", "a2", "a10", "a-b", "ab"):
        release(service, name, "1.0.0", needs("libz"))
    advise(service, "A1", "libz")
    scan(service, "d1", libz="1.0.0", b="1.0.0", a2="1.0.0", a10="1.0.0", ab="1.0.0",
         **{"a-b": "1.0.0"})
    assert service.exposures()[0]["via"] == ["a-b", "a10", "a2", "ab", "b"]


def test_S3_R3_what_a_removed_top_level_package_required_stands_for_itself():
    service = Service()
    release(service, "libz", "1.0.0")
    release(service, "mid", "1.0.0", needs("libz"))
    release(service, "app", "1.0.0", needs("mid"), needs("x"))
    release(service, "x", "1.0.0", needs("y"))
    release(service, "y", "1.0.0", needs("x"))
    for package in ("libz", "mid", "x"):
        advise(service, f"A-{package}", package)
    scan(service, "d1", libz="1.0.0", mid="1.0.0", app="1.0.0", x="1.0.0", y="1.0.0")
    assert vias(service.exposures()) == {"libz": ["app"], "mid": ["app"], "x": ["app"]}
    scan(service, "d1", day=2, libz="1.0.0", mid="1.0.0", x="1.0.0", y="1.0.0")
    # mid is top-level now; x and y require each other and nothing reaches them.
    assert vias(service.exposures()) == {"libz": ["mid"], "mid": ["mid"], "x": []}
    assert [row["opened_day"] for row in service.exposures()] == [0, 0, 0]
    assert vias(service.exposures("?as_of=1")) == {"libz": ["app"], "mid": ["app"],
                                                   "x": ["app"]}


# ---- requirement texts --------------------------------------------------------------------

def test_S3_R1_bounds_written_another_way_are_kept_as_given_and_compared_by_order():
    service = Service()
    release(service, "libz", "1.0", ecosystem="heron")
    release(service, "libz", "2.0", ecosystem="heron")
    given = needs("libz", "0!1.0.0", "2.0.0.0")
    release(service, "app", "1.0", needs("libz"), ecosystem="heron")
    assert release(service, "app", "2.0", given, ecosystem="heron")["requires"] == [given]
    scan(service, "d3", ecosystem="heron", app="1.0", libz="1.0")
    fleet = service.fleet
    deployment = fleet.deployments["d3"]

    def heron(text: str) -> Version:
        return Version(order("heron", text), text)

    app, libz = ("heron", "app"), ("heron", "libz")
    # 1.0 is inside [0!1.0.0, 2.0.0.0); 2.0 is that upper bound written another way.
    assert fleet.upgrade_set_allowed(deployment, {app: heron("2.0.0")}, 0)
    assert not fleet.upgrade_set_allowed(
        deployment, {app: heron("2.0"), libz: heron("2.0")}, 0)


# ---- reading the past -----------------------------------------------------------------------

def _past() -> Service:
    """d1 (t1) and d2 (t2) exposed in two ecosystems from day 1; d1 is clean from day 5."""
    service = Service()
    for ecosystem in ("wren", "plain"):
        release(service, "libz", "1.0.0", ecosystem=ecosystem)
        release(service, "libz", "2.0.0", ecosystem=ecosystem)
    for advisory_id, ecosystem in (("A1", "wren"), ("A2", "plain"), ("A3", "wren")):
        service.ok(FEED, "POST", "/advisories", {
            "advisory_id": advisory_id, "ecosystem": ecosystem, "package": "libz", "day": 0,
            "ranges": [{"introduced": None, "fixed": "2.0.0"}], "severity": 50,
            "likelihood": 1})
    for deployment_id in ("d1", "d2"):
        service.ok(SCANNER, "POST", f"/deployments/{deployment_id}/scans", {
            "day": 1, "packages": [
                {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
                {"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]})
    scan(service, "d1", day=5, libz="2.0.0")
    return service


def test_S3_R8_every_filter_applies_to_a_past_day_together():
    service = _past()
    query = "?as_of=4&ecosystem=wren&deployment_id=d1&after=d1/A1"
    assert pairs(service.exposures(query)) == [("d1", "A3")]
    assert pairs(service.exposures(query, token="token-t1")) == [("d1", "A3")]
    assert service.refused("token-t2", "GET", "/exposures" + query) == (404, "not_found")
    page = service.ok("token-t2", "GET", "/exposures?as_of=4&ecosystem=wren&limit=1")
    assert (pairs(page["exposures"]), page["has_more"]) == ([("d2", "A1")], True)
    assert service.exposures("?as_of=5&ecosystem=wren&deployment_id=d1") == []


def test_S3_R8_after_is_a_position_even_when_it_was_not_open_that_day():
    service = _past()
    # On day 5 d1 has nothing open: a cursor inside it still leads on to d2.
    assert pairs(service.exposures("?as_of=5&after=d1/A2")) == [
        ("d2", "A1"), ("d2", "A2"), ("d2", "A3")]
    # On day 0 nothing had been scanned at all.
    assert service.exposures("?as_of=0&after=d1/A1") == []


def test_S3_R8_the_highest_day_reads_as_the_fleet_does_now():
    service = _past()
    day = service.summary()["day"]
    assert service.ok(OPS, "GET", f"/summary?as_of={day}") == service.summary()
    for url in ("/exposures?", "/deployments/d1?", "/deployments/d2?"):
        assert service.ok(OPS, "GET", f"{url}as_of={day}") == service.ok(OPS, "GET", url)


def test_S3_R7_a_deployment_read_takes_as_of_and_no_other_parameter():
    service = _past()
    assert service.refused(OPS, "GET", "/deployments/d1?as_of=1&limit=2") == (
        422, "validation_failed")
    assert service.refused(OPS, "GET", "/deployments/d1?ecosystem=wren") == (
        422, "validation_failed")


# ---- through the running service -------------------------------------------------------------

@pytest.fixture
def running(tmp_path):
    service = Running(tmp_path)
    assert service.send("POST", "/_test/reset", body=reset_body())[0] == 204
    yield service
    service.kill()


def test_S3_R9_requirements_via_and_the_past_survive_a_kill_and_an_import(running):
    requires = [needs("libz", None, "2.0.0")]
    bodies = [{"ecosystem": "wren", "package": "libz", "version": "1.0.0", "day": 0},
              {"ecosystem": "wren", "package": "libz", "version": "2.0.0", "day": 0},
              {"ecosystem": "wren", "package": "app", "version": "1.0.0", "day": 0,
               "requires": requires}]
    first = [running.post("/releases", FEED, body, key=f"r{n}") for n, body in
             enumerate(bodies)]
    assert [status for status, _ in first] == [201, 201, 201]
    advisory = {"advisory_id": "A1", "ecosystem": "wren", "package": "libz", "severity": 80,
                "likelihood": 1, "ranges": [{"introduced": None, "fixed": "2.0.0"}], "day": 1}
    assert running.post("/advisories", FEED, advisory)[0] == 201
    running_set = [{"ecosystem": "wren", "package": name, "version": "1.0.0"}
                   for name in ("app", "libz")]
    body = {"day": 1, "packages": running_set}
    assert running.post("/deployments/d3/scans", SCANNER, body)[0] == 200
    body = {"day": 3, "packages": running_set[1:]}
    assert running.post("/deployments/d3/scans", SCANNER, body)[0] == 200

    def seen() -> list:
        return [running.send("GET", path, OPS) for path in (
            "/exposures?as_of=2", "/exposures", "/summary?as_of=2",
            "/deployments/d3?as_of=2")]

    before = seen()
    assert [row["via"] for row in before[0][1]["exposures"]] == [["app"]]
    assert [row["via"] for row in before[1][1]["exposures"]] == [["libz"]]
    for way in ("kill", "import"):
        if way == "kill":
            running.kill()
            running.start()
        else:
            document = running.send("GET", "/_test/export")[1]
            assert running.send("POST", "/_test/reset", body=reset_body())[0] == 204
            assert running.send("POST", "/_test/import", body=document)[0] == 204
        assert seen() == before, way
        assert running.post("/releases", FEED, bodies[2], key="r2") == first[2], way
    # What app 1.0.0 requires still holds a plan back: libz may not move while app runs it.
    again = {"day": 3, "packages": running_set}
    assert running.post("/deployments/d3/scans", SCANNER, again)[0] == 200
    status, answer = running.post("/plans", OPS, {"day": 3, "slots": 5})
    assert (status, answer["plan"]["upgrades"]) == (201, [])


def test_S3_R10_a_reset_after_an_import_starts_the_past_again(tmp_path, monkeypatch):
    """The floor belongs to the imported history, not to the service."""
    with monkeypatch.context() as patch:
        patch.setattr(test_domain_service, "STAGE", STAGE_2)
        old = Running(tmp_path / "two")
        try:
            assert old.send("POST", "/_test/reset", body=reset_body())[0] == 204
            body = {"package": "libz", "version": "1.0.0", "day": 6}
            assert old.post("/releases", FEED, body)[0] == 201
            status, document = old.send("GET", "/_test/export")
            assert status == 200
        finally:
            old.kill()
    service = Running(tmp_path / "three")
    try:
        assert service.send("POST", "/_test/import", body=document)[0] == 204
        assert service.send("GET", "/summary?as_of=5", OPS)[0] == 422
        assert service.send("GET", "/summary?as_of=6", OPS)[0] == 200
        assert service.send("POST", "/_test/reset", body=reset_body())[0] == 204
        status, answer = service.send("GET", "/summary?as_of=0", OPS)
        assert (status, answer["day"], answer["open_exposures"]) == (200, 0, 0)
        assert service.send("GET", "/summary?as_of=6", OPS)[0] == 422
        service.kill()
        service.start()
        assert service.send("GET", "/summary?as_of=0", OPS)[0] == 200
    finally:
        service.kill()
