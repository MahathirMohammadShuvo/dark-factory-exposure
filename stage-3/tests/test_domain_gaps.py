"""Stage-2 requirements that no other test exercised (S2-W7), found by reading the stage-2
text against the tests of main 068bc10. Each test quotes what it holds.

Plan tests here hold rules 3 and 4 only: which release a plan picks is the planner's business.
"""
import time

import pytest

from exposure.domain import Fleet, Version
from exposure.versions import order
from test_domain_ecosystems import advise, pairs, release, scan
from test_domain_service import Running
from test_domain_support import FEED, OPS, SCANNER, Service, reset_body

EVERY_DAY = [0, 1, 2, 3, 4, 5, 6]


def slots_taken(upgrades: list) -> int:
    """"the upgrades of one wren, heron or crane package to the same version take one slot
    together ... Each upgrade of a plain package takes a slot of its own"."""
    shared = {(u["ecosystem"], u["package"], order(u["ecosystem"], u["version"]))
              for u in upgrades if u["ecosystem"] != "plain"}
    return len(shared) + sum(u["ecosystem"] == "plain" for u in upgrades)


def make_plan(service: Service, day: int, slots: int) -> list:
    return service.ok(OPS, "POST", "/plans", {"day": day, "slots": slots})["plan"]["upgrades"]


# ---- ecosystems ---------------------------------------------------------------------------

def test_S2_R3_the_exploited_answer_and_the_advisory_record_carry_the_ecosystem():
    service = Service()
    advise(service, "crane", fixed="2.0")
    flagged = service.ok(FEED, "POST", "/advisories/A1/exploited", {"day": 1})["advisory"]
    assert (flagged["ecosystem"], flagged["package"]) == ("crane", "libz")
    assert service.ok(OPS, "GET", "/advisories/A1")["advisory"] == flagged


def test_S2_R2_an_advisory_may_come_before_any_release_of_its_ecosystem():
    """§7 "The package need not have a release yet", with bounds read in the ecosystem."""
    service = Service()
    release(service, "plain", "1.0.0")
    advise(service, "heron", introduced="1.0rc1", fixed="1!0")
    assert service.exposures() == []
    release(service, "heron", "1.0")
    scan(service, "d1", ("heron", "libz", "1.0"), ("plain", "libz", "1.0.0"))
    assert [(e["ecosystem"], e["version"]) for e in service.exposures()] == [("heron", "1.0")]


def test_S2_R5_after_is_a_position_and_the_filter_applies_beyond_it():
    service = Service()
    for ecosystem in ("plain", "wren"):
        release(service, ecosystem, "1.0.0")
    advise(service, "plain", "A2")
    advise(service, "wren", "A1")
    advise(service, "wren", "A3")
    for deployment_id in ("d1", "d2"):
        scan(service, deployment_id, ("plain", "libz", "1.0.0"), ("wren", "libz", "1.0.0"))
    # `after` names a plain exposure, which the wren list does not hold.
    page = service.ok(OPS, "GET", "/exposures?ecosystem=wren&after=d1/A2&limit=2")
    assert (pairs(page["exposures"]), page["has_more"]) == ([("d1", "A3"), ("d2", "A1")], True)
    assert service.exposures("?ecosystem=crane") == []
    assert service.refused(OPS, "GET", "/exposures?ecosystem=wren&deployment_id=d9") == (
        404, "not_found")
    # The query is checked before what it names is looked for (§4).
    assert service.refused(OPS, "GET", "/exposures?ecosystem=pip&deployment_id=d9") == (
        422, "validation_failed")


def test_S2_R2_a_scan_row_takes_no_field_but_the_three():
    body = {"day": 0, "packages": [
        {"ecosystem": "wren", "package": "libz", "version": "1.0.0", "arch": "x"}]}
    assert Service().refused(SCANNER, "POST", "/deployments/d1/scans",
                             body) == (422, "validation_failed")


def test_S2_R8_a_filtered_page_is_fast_when_its_ecosystem_is_rare():
    """54,000 plain exposures and one wren one, the last in the list: the filter must not
    walk the others (§2 "Per-request timeout 1 s", 50 in flight)."""
    deployments = [(f"d{i:03}", "t1", 1, EVERY_DAY) for i in range(300)]
    fleet = Fleet.from_reset(reset_body(*deployments))

    def version(ecosystem: str, text: str) -> Version:
        return Version(order(ecosystem, text), text)

    one = version("plain", "1.0.0")
    for number in range(30):
        fleet.release(("plain", f"lib{number:02}"), one)
    fleet.release(("wren", "rare"), version("wren", "1.0.0"))
    for number in range(180):
        fleet.publish(f"A{number:03}", ("plain", f"lib{number % 30:02}"), ((None, None),),
                      50, 1, 0)
    fleet.publish("W", ("wren", "rare"), ((None, None),), 50, 1, 0)
    packages = {("plain", f"lib{number:02}"): one for number in range(30)}
    for deployment_id in fleet.deployment_ids:
        fleet.scan(deployment_id, packages, 0)
    fleet.scan("d299", {**packages, ("wren", "rare"): version("wren", "1.0.0")}, 0)
    started = time.perf_counter()
    for _ in range(50):
        rows, has_more = fleet.exposures_page(None, None, None, 50, "wren")
    assert time.perf_counter() - started < 0.25
    assert [(r["deployment_id"], r["advisory_id"]) for r in rows] == [("d299", "W")]
    assert has_more is False


# ---- plans: rules 3 and 4 in the stage-2 wording --------------------------------------------

def _two_heron_versions_and_a_crane_one() -> Service:
    """"Upgrades of heron libz to 2.0 on d1, d2 and d3 take one slot; an upgrade of heron libz
    to 2.1 on d4 takes a second, and one of crane libz to 2.0 a third." """
    service = Service(*[(f"d{i}", "t1", 3, [0]) for i in range(1, 5)])
    for version in ("1.0", "2.0", "2.1"):
        release(service, "heron", version)
    for version in ("1.0", "2.0"):
        release(service, "crane", version)
    advise(service, "heron", "H1", fixed="2.0")
    advise(service, "heron", "H2", introduced="2.0", fixed="2.1")
    advise(service, "crane", "C1", fixed="2.0")
    for deployment_id in ("d1", "d3"):
        scan(service, deployment_id, ("heron", "libz", "1.0"))
    scan(service, "d2", ("heron", "libz", "1.0"), ("crane", "libz", "1.0"))
    scan(service, "d4", ("heron", "libz", "2.0"))
    return service


def test_S2_R13_three_slots_hold_the_upgrades_of_two_heron_versions_and_a_crane_one():
    """Rule 4 binds only below `slots`: a plan of fewer than three slots must have every
    upgrade that closes something, and one of three slots may stop there."""
    upgrades = make_plan(_two_heron_versions_and_a_crane_one(), 0, 3)
    every = {("d1", "heron"), ("d2", "crane"), ("d2", "heron"), ("d3", "heron"), ("d4", "heron")}
    upgraded = {(u["deployment_id"], u["ecosystem"]) for u in upgrades}
    assert upgraded <= every and len(upgraded) == len(upgrades)
    assert slots_taken(upgrades) <= 3
    assert slots_taken(upgrades) == 3 or upgraded == every


@pytest.mark.parametrize("slots", [0, 1, 2])
def test_S2_R13_a_plan_never_takes_more_slots_than_it_has(slots):
    upgrades = make_plan(_two_heron_versions_and_a_crane_one(), 0, slots)
    assert slots_taken(upgrades) <= slots
    assert bool(upgrades) is (slots > 0)


def test_S2_R13_one_name_in_two_ecosystems_is_two_upgrades_of_one_deployment():
    """Rule 3 "at most one upgrade per deployment and package", a package being its ecosystem
    and its name."""
    service = Service()
    for ecosystem in ("wren", "crane"):
        release(service, ecosystem, "1.0.0")
        release(service, ecosystem, "2.0.0")
        advise(service, ecosystem, f"A-{ecosystem}", fixed="2.0.0")
    scan(service, "d1", ("wren", "libz", "1.0.0"), ("crane", "libz", "1.0.0"))
    upgrades = make_plan(service, 0, 5)
    assert sorted((u["ecosystem"], u["version"]) for u in upgrades) == [
        ("crane", "2.0.0"), ("wren", "2.0.0")]


def test_S2_R7_the_running_version_written_another_way_is_not_newer():
    """Rule 3 "only to a released version newer than the one it runs" and "Every rule that
    compares versions uses this order"."""
    service = Service()
    release(service, "heron", "2.0")
    advise(service, "heron", fixed="3.0")
    scan(service, "d1", ("heron", "libz", "0!2.0.0"))
    assert len(service.exposures()) == 1
    assert make_plan(service, 0, 5) == []


def test_S2_R15_a_deployment_on_a_yanked_release_is_exposed_and_moved_off_it():
    service = Service()
    release(service, "wren", "1.0.0")
    release(service, "wren", "1.1.0")
    scan(service, "d1", ("wren", "libz", "1.0.0"))
    service.ok(FEED, "POST", "/yanks",
               {"ecosystem": "wren", "package": "libz", "version": "1.0.0", "day": 0})
    advise(service, "wren", fixed="1.1.0")
    assert len(service.exposures()) == 1
    assert [(u["deployment_id"], u["version"]) for u in make_plan(service, 0, 1)] == [
        ("d1", "1.1.0")]


# ---- yanks and freezes as requests --------------------------------------------------------

def test_S2_R16_a_yank_or_freeze_raises_the_highest_day_to_its_day_only():
    """§3 "The highest accepted day rises only with a 200 or 201 response"."""
    service = Service()
    release(service, "plain", "1.0.0")
    body = {"deployment_id": "d1", "from": 40, "until": 90, "day": 5}
    service.ok(OPS, "POST", "/freezes", body)
    assert service.summary()["day"] == 5
    service.ok(FEED, "POST", "/yanks", {"package": "libz", "version": "1.0.0", "day": 7})
    assert service.summary()["day"] == 7
    refused = {**body, "deployment_id": "d9", "day": 30}
    assert service.refused(OPS, "POST", "/freezes", refused) == (404, "not_found")
    assert service.refused(FEED, "POST", "/yanks", {
        "package": "libz", "version": "9.0.0", "day": 30}) == (409, "unknown_release")
    assert service.summary()["day"] == 7


def test_S2_R17_a_freeze_holds_back_plans_and_nothing_else():
    service = Service()
    release(service, "plain", "1.0.0")
    release(service, "plain", "2.0.0")
    advise(service, "plain", fixed="2.0.0")
    service.ok(OPS, "POST", "/freezes",
               {"deployment_id": "d3", "from": 0, "until": 9, "day": 0})
    scan(service, "d3", ("plain", "libz", "1.0.0"))
    changed = service.ok(OPS, "POST", "/deployments/d3/changes",
                         {"day": 0, "criticality": 5})["deployment"]
    assert changed["criticality"] == 5
    assert pairs(service.exposures()) == [("d3", "A1")]
    assert service.summary()["open_exposures"] == 1
    assert make_plan(service, 0, 5) == []
    assert [u["deployment_id"] for u in make_plan(service, 10, 5)] == ["d3"]


# ---- through the running service (§12, §13, D7) -----------------------------------------------

@pytest.fixture
def running(tmp_path):
    service = Running(tmp_path)
    assert service.send("POST", "/_test/reset", body=reset_body())[0] == 204
    yield service
    service.kill()


def test_S2_R2_naming_plain_makes_another_body_under_the_same_key(running):
    """§12 "The same key with a different body ... is 409 idempotency_key_reuse"."""
    body = {"package": "libz", "version": "1.0.0", "day": 0}
    assert running.post("/releases", FEED, body, key="one")[0] == 201
    status, answer = running.post("/releases", FEED, {"ecosystem": "plain", **body}, key="one")
    assert (status, answer["error"]["code"]) == (409, "idempotency_key_reuse")


def test_S2_R16_each_caller_keeps_its_own_freeze_keys_and_a_refusal_is_repeated(running):
    body = {"deployment_id": "d1", "from": 1, "until": 2, "day": 0}
    assert running.post("/freezes", "token-t1", body, key="k")[0] == 201
    assert running.post("/freezes", OPS, {**body, "until": 3}, key="k")[0] == 201
    yank = {"ecosystem": "crane", "package": "libz", "version": "1.0", "day": 0}
    first = running.post("/yanks", FEED, yank, key="early")
    assert first[0] == 409
    release_body = {"ecosystem": "crane", "package": "libz", "version": "1.0", "day": 0}
    assert running.post("/releases", FEED, release_body)[0] == 201
    assert running.post("/yanks", FEED, yank, key="early") == first
    assert running.post("/yanks", FEED, yank)[0] == 200


def test_S2_R17_freezes_yanks_and_plan_texts_govern_after_a_restart_and_an_import(running):
    """§13 "After an import, the service behaves as the exporting one would have"."""
    for version in ("1.0", "2.0", "3.0"):
        body = {"ecosystem": "heron", "package": "libz", "version": version, "day": 0}
        assert running.post("/releases", FEED, body)[0] == 201
    advisory = {"advisory_id": "A1", "ecosystem": "heron", "package": "libz", "severity": 80,
                "likelihood": 1, "ranges": [{"introduced": None, "fixed": "2.0"}], "day": 0}
    assert running.post("/advisories", FEED, advisory)[0] == 201
    for deployment_id in ("d1", "d3"):
        body = {"day": 0, "packages": [
            {"ecosystem": "heron", "package": "libz", "version": "1.0"}]}
        assert running.post(f"/deployments/{deployment_id}/scans", SCANNER, body)[0] == 200
    yank = {"ecosystem": "heron", "package": "libz", "version": "2.0.0", "day": 0}
    assert running.post("/yanks", FEED, yank)[0] == 200
    freeze = {"deployment_id": "d1", "from": 0, "until": 7, "day": 0}
    assert running.post("/freezes", OPS, freeze)[0] == 201
    first = running.post("/plans", OPS, {"day": 0, "slots": 2}, key="day0")
    assert [(u["deployment_id"], u["version"]) for u in first[1]["plan"]["upgrades"]] == [
        ("d3", "3.0")]

    running.kill()
    running.start()
    assert running.post("/plans", OPS, {"day": 0, "slots": 2}, key="day0") == first
    status, document = running.send("GET", "/_test/export")
    assert status == 200
    assert running.send("POST", "/_test/reset", body=reset_body())[0] == 204
    assert running.send("POST", "/_test/import", body=document)[0] == 204
    assert running.post("/plans", OPS, {"day": 0, "slots": 2}, key="day0") == first
    # d1 is still frozen on day 7 and free on day 14; 2.0 is still yanked.
    for day, deployments in ((7, ["d3"]), (14, ["d1", "d3"])):
        upgrades = running.post("/plans", OPS, {"day": day, "slots": 2})[1]["plan"]["upgrades"]
        assert sorted((u["deployment_id"], u["version"]) for u in upgrades) == [
            (deployment_id, "3.0") for deployment_id in deployments], day


@pytest.mark.parametrize("path", ["/yanks", "/freezes"])
def test_S2_R14_the_new_paths_take_posts_only(running, path):
    """D7: "a method a path does not support, is 404 not_found"."""
    status, answer = running.send("GET", path, OPS)
    assert (status, answer["error"]["code"]) == (404, "not_found")
