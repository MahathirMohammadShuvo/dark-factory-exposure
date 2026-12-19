"""The rules of spec §1 and §3–§11, through the route table."""
import copy
import random

import pytest

from exposure.core import ApiError, Caller
from exposure.domain import Fleet, weight
from exposure.routes import ROUTES
from test_domain_support import FEED, OPS, SCANNER, Service, reset_body


def with_libz(service: Service) -> Service:
    """libz 1.0.0 and 1.2.0 released, A1 published, d1 running 1.0.0."""
    service.release("1.0.0")
    service.release("1.2.0")
    service.advise()
    service.scan("d1", libz="1.0.0")
    return service


# ---- the route table ----------------------------------------------------------------------

def test_S1_R18_each_route_has_the_roles_and_key_rule_of_the_spec():
    table = {(r.method, r.pattern): (set(r.roles), r.idempotent) for r in ROUTES}
    assert table == {
        ("POST", "/tokens"): ({"ops"}, True),
        ("POST", "/releases"): ({"feed"}, True),
        ("POST", "/yanks"): ({"feed"}, True),
        ("POST", "/freezes"): ({"ops", "team"}, True),
        ("POST", "/advisories"): ({"feed"}, True),
        ("POST", "/advisories/{advisory_id}/exploited"): ({"feed"}, True),
        ("POST", "/advisories/{advisory_id}/amendments"): ({"feed"}, True),
        ("POST", "/advisories/{advisory_id}/withdrawal"): ({"feed"}, True),
        ("GET", "/advisories/{advisory_id}"): ({"ops"}, False),
        ("POST", "/deployments/{deployment_id}/scans"): ({"scanner"}, True),
        ("GET", "/deployments/{deployment_id}"): ({"ops", "team"}, False),
        ("POST", "/deployments/{deployment_id}/changes"): ({"ops"}, True),
        ("GET", "/exposures"): ({"ops", "team"}, False),
        ("POST", "/plans"): ({"ops"}, True),
        ("GET", "/summary"): ({"ops"}, False),
    }


# ---- reset (§4) ---------------------------------------------------------------------------

def test_S1_R17_reset_starts_empty_at_day_zero():
    service = Service()
    assert service.fleet.max_day == 0
    assert service.summary() == {"day": 0, "open_exposures": 0, "overdue": 0,
                                 "exploited_open": 0, "risk": 0}
    assert service.ok(OPS, "GET", "/deployments/d1")["deployment"] == {
        "deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0],
        "packages": [], "last_scan_day": None}


def _broken(change) -> dict:
    body = copy.deepcopy(reset_body())
    change(body)
    return body


@pytest.mark.parametrize("change", [
    lambda b: b.pop("ops_token"),
    lambda b: b.update(extra=1),
    lambda b: b.update(teams={}),
    lambda b: b["teams"][0].update(extra=1),
    lambda b: b["teams"][0].update(team_id="a/b"),
    lambda b: b["teams"][1].update(team_id="t1"),
    lambda b: b["teams"][1].update(token="token-t1"),
    lambda b: b.update(feed_token="token-t1"),
    lambda b: b.update(scanner_token=""),
    lambda b: b.update(ops_token=7),
    lambda b: b["deployments"][1].update(deployment_id="d1"),
    lambda b: b["deployments"][0].update(team_id="nobody"),
    lambda b: b["deployments"][0].update(criticality=0),
    lambda b: b["deployments"][0].update(criticality=6),
    lambda b: b["deployments"][0].update(criticality=True),
    lambda b: b["deployments"][0].update(criticality=3.0),
    lambda b: b["deployments"][0].update(windows=[]),
    lambda b: b["deployments"][0].update(windows=[7]),
    lambda b: b["deployments"][0].update(windows=[1, 1]),
    lambda b: b["deployments"][0].update(windows="0"),
    lambda b: b["deployments"][0].pop("windows"),
])
def test_S1_R17_an_invalid_reset_body_is_refused(change):
    with pytest.raises(ApiError) as refusal:
        Fleet.from_reset(_broken(change))
    assert (refusal.value.status, refusal.value.code) == (422, "validation_failed")


@pytest.mark.parametrize("body", [None, [], "x", 1])
def test_S1_R17_a_reset_body_that_is_not_an_object_is_refused(body):
    with pytest.raises(ApiError):
        Fleet.from_reset(body)


# ---- callers and tokens (§5) --------------------------------------------------------------

def test_S1_R18_tokens_name_their_callers():
    fleet = Service().fleet
    assert fleet.caller_for_token(FEED) == Caller("feed")
    assert fleet.caller_for_token("token-t2") == Caller("team", "t2")
    assert fleet.caller_for_token("nobody") is None


def test_S1_R19_another_teams_deployment_does_not_exist():
    service = Service()
    assert service.call("token-t1", "GET", "/deployments/d1")[0] == 200
    assert service.refused("token-t2", "GET", "/deployments/d1") == (404, "not_found")
    assert service.refused("token-t2", "GET", "/exposures?deployment_id=d1") == (404,
                                                                                 "not_found")


def test_S1_R20_a_new_token_replaces_the_old_one():
    service = Service()
    answer = service.ok(OPS, "POST", "/tokens", {"team_id": "t1", "token": "new", "day": 2})
    assert answer == {"token": {"team_id": "t1", "day": 2}}
    assert service.refused("token-t1", "GET", "/exposures") == (401, "unauthenticated")
    assert service.exposures(token="new") == []
    assert service.ok(OPS, "POST", "/tokens", {"role": "feed", "token": "f2", "day": 2}) == {
        "token": {"role": "feed", "day": 2}}
    assert service.fleet.caller_for_token("f2") == Caller("feed")
    assert service.fleet.caller_for_token(FEED) is None


@pytest.mark.parametrize("token", ["feed-token", "ops-token", "token-t1", "token-t2"])
def test_S1_R20_a_held_token_is_taken(token):
    service = Service()
    body = {"role": "scanner", "token": token, "day": 0}
    assert service.refused(OPS, "POST", "/tokens", body) == (409, "token_taken")


def test_S1_R20_a_token_held_before_is_still_taken():
    service = Service()
    service.ok(OPS, "POST", "/tokens", {"role": "feed", "token": "f2", "day": 0})
    for token in (FEED, "f2"):
        body = {"role": "feed", "token": token, "day": 0}
        assert service.refused(OPS, "POST", "/tokens", body) == (409, "token_taken")


@pytest.mark.parametrize("body", [
    {"token": "n", "day": 0},
    {"token": "n", "day": 0, "role": "feed", "team_id": "t1"},
    {"token": "n", "day": 0, "role": "ops"},
    {"token": "n", "day": 0, "role": None},
    {"token": "n", "day": 0, "team_id": None},
    {"token": "", "day": 0, "role": "feed"},
    {"token": "n", "role": "feed"},
    {"token": "n", "day": 0, "feed": True},
])
def test_S1_R20_a_token_request_names_exactly_one_caller(body):
    assert Service().refused(OPS, "POST", "/tokens", body) == (422, "validation_failed")


def test_S1_R20_an_unknown_team_is_not_found():
    body = {"team_id": "t9", "token": "n", "day": 0}
    assert Service().refused(OPS, "POST", "/tokens", body) == (404, "not_found")


# ---- releases and advisories (§6, §7) -----------------------------------------------------

def test_S1_R21_a_release_is_published_once():
    service = Service()
    body = {"package": "libz", "version": "1.2.0", "day": 3}
    status, answer = service.call(FEED, "POST", "/releases", body)
    assert (status, answer) == (201, {"release": {"ecosystem": "plain", **body,
                                                  "requires": []}})
    assert service.refused(FEED, "POST", "/releases", body) == (409, "already_released")


@pytest.mark.parametrize("body", [
    {"package": "Libz", "version": "1.0.0", "day": 0},
    {"package": "libz", "version": "1.0", "day": 0},
    {"package": "libz", "version": "1.0.0", "day": -1},
    {"package": "libz", "version": "1.0.0", "day": "0"},
    {"package": "libz", "version": "1.0.0", "day": 0.5},
    {"package": "libz", "version": "1.0.0"},
    {"package": "libz", "version": "1.0.0", "day": 0, "note": ""},
])
def test_S1_R15_a_bad_release_body_is_refused(body):
    assert Service().refused(FEED, "POST", "/releases", body) == (422, "validation_failed")


ADVISORY = {"advisory_id": "A1", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
            "severity": 75, "likelihood": 120, "day": 3}


def test_S1_R22_an_advisory_is_published_before_its_package_has_a_release():
    service = Service()
    status, answer = service.call(FEED, "POST", "/advisories", ADVISORY)
    want = {key: value for key, value in ADVISORY.items() if key != "day"}
    assert (status, answer) == (201, {"advisory": {"ecosystem": "plain", **want,
                                                   "published_day": 3,
                                                   "exploited_day": None, "amended_day": None,
                                                   "withdrawn_day": None}})
    assert service.ok(OPS, "GET", "/advisories/A1") == answer
    assert service.refused(FEED, "POST", "/advisories", ADVISORY) == (409, "already_exists")


@pytest.mark.parametrize("change", [
    {"ranges": []},
    {"ranges": [{"introduced": None, "fixed": None}] * 11},
    {"ranges": [{"introduced": "1.0.0", "fixed": "1.0.0"}]},
    {"ranges": [{"introduced": "2.0.0", "fixed": "1.0.0"}]},
    {"ranges": [{"introduced": "1.0.0"}]},
    {"ranges": [{"introduced": "1.0.0", "fixed": "x"}]},
    {"ranges": [{"introduced": None, "fixed": None, "other": 1}]},
    {"ranges": ["1.0.0"]},
    {"severity": 101}, {"severity": -1}, {"severity": 7.5},
    {"likelihood": 1001}, {"likelihood": -1}, {"likelihood": None},
    {"advisory_id": "a/b"}, {"package": "lib_z"}, {"note": "x"},
])
def test_S1_R22_a_bad_advisory_is_refused(change):
    body = {**ADVISORY, **change}
    assert Service().refused(FEED, "POST", "/advisories", body) == (422, "validation_failed")


def test_S1_R22_the_limits_of_an_advisory_are_accepted():
    service = Service()
    service.advise("lowest", severity=0, likelihood=0, ranges=[(None, None)] * 10)
    service.advise("highest", severity=100, likelihood=1000)


def test_S1_R23_an_advisory_is_flagged_once():
    service = Service()
    service.advise()
    answer = service.ok(FEED, "POST", "/advisories/A1/exploited", {"day": 9})
    assert answer["advisory"]["exploited_day"] == 9
    assert service.refused(FEED, "POST", "/advisories/A1/exploited",
                           {"day": 9}) == (409, "already_exploited")
    assert service.refused(FEED, "POST", "/advisories/A2/exploited",
                           {"day": 9}) == (404, "not_found")
    assert service.refused(OPS, "GET", "/advisories/A2") == (404, "not_found")


# ---- scans, deployments and changes (§8) --------------------------------------------------

def test_S1_R24_a_scan_replaces_what_a_deployment_runs():
    service = Service()
    service.release("1.0.0")
    service.release("2.0.0", package="liba")
    record = service.scan("d1", day=4, libz="1.0.0", liba="2.0.0")
    assert record["packages"] == [
        {"ecosystem": "plain", "package": "liba", "version": "2.0.0"},
        {"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]
    assert record["last_scan_day"] == 4
    assert service.scan("d1", day=5)["packages"] == []
    assert service.ok(OPS, "GET", "/deployments/d1")["deployment"]["last_scan_day"] == 5


def test_S1_R24_a_refused_scan_changes_nothing():
    service = with_libz(Service())
    before = service.ok(OPS, "GET", "/deployments/d1")
    url = "/deployments/d1/scans"
    unknown = {"day": 7, "packages": [{"package": "libz", "version": "9.0.0"}]}
    assert service.refused(SCANNER, "POST", url, unknown) == (409, "unknown_release")
    twice = {"day": 7, "packages": [{"package": "libz", "version": "1.0.0"},
                                    {"package": "libz", "version": "1.2.0"}]}
    assert service.refused(SCANNER, "POST", url, twice) == (422, "validation_failed")
    assert service.ok(OPS, "GET", "/deployments/d1") == before
    assert service.fleet.max_day == 0 and len(service.exposures()) == 1


@pytest.mark.parametrize("body", [
    {"day": 0}, {"day": 0, "packages": {}}, {"day": 0, "packages": ["libz"]},
    {"day": 0, "packages": [{"package": "libz"}]},
    {"day": 0, "packages": [{"package": "libz", "version": "1.0.0", "x": 1}]},
])
def test_S1_R15_a_bad_scan_body_is_refused(body):
    assert Service().refused(SCANNER, "POST", "/deployments/d1/scans",
                             body) == (422, "validation_failed")


def test_S1_R24_an_unknown_deployment_is_not_found():
    body = {"day": 0, "packages": []}
    assert Service().refused(SCANNER, "POST", "/deployments/d9/scans",
                             body) == (404, "not_found")


def test_S1_R26_a_change_gives_new_values_and_keeps_the_fix_by_day():
    service = with_libz(Service())
    record = service.ok(OPS, "POST", "/deployments/d1/changes",
                        {"day": 20, "criticality": 5, "windows": [4, 1]})["deployment"]
    assert (record["criticality"], record["windows"]) == (5, [4, 1])
    assert service.exposures()[0]["fix_by"] == 30
    assert service.summary()["risk"] == 5 * 75
    record = service.ok(OPS, "POST", "/deployments/d1/changes",
                        {"day": 20, "windows": [2]})["deployment"]
    assert (record["criticality"], record["windows"]) == (5, [2])


@pytest.mark.parametrize("body", [
    {"day": 0}, {"day": 0, "criticality": 0}, {"day": 0, "criticality": None},
    {"day": 0, "windows": []}, {"day": 0, "windows": None}, {"criticality": 2},
    {"day": 0, "criticality": 2, "team_id": "t2"},
])
def test_S1_R26_a_bad_change_is_refused(body):
    assert Service().refused(OPS, "POST", "/deployments/d1/changes",
                             body) == (422, "validation_failed")


# ---- exposures (§1 rule 2, §9) ------------------------------------------------------------

def test_S1_R27_an_exposure_opens_by_scan_and_by_publication():
    service = Service()
    for version in ("1.0.0", "1.1.0", "1.2.0"):
        service.release(version)
    service.advise("early")
    service.scan("d1", day=2, libz="1.0.0")
    service.advise("late", day=5, ranges=[(None, "1.1.0")])
    assert [(e["advisory_id"], e["opened_day"]) for e in service.exposures()] == [
        ("early", 2), ("late", 5)]


def test_S1_R27_an_exposure_that_closes_and_holds_again_is_new():
    service = with_libz(Service())
    service.release("1.1.0")
    service.scan("d1", day=3, libz="1.1.0")  # still inside: the same exposure
    [same] = service.exposures()
    assert (same["version"], same["opened_day"], same["fix_by"]) == ("1.1.0", 0, 30)
    service.scan("d1", day=4, libz="1.2.0")
    assert service.exposures() == []
    service.scan("d1", day=6, libz="1.0.0")
    [again] = service.exposures()
    assert (again["opened_day"], again["fix_by"]) == (6, 36)


def test_S1_R2_exposed_exactly_while_the_running_version_is_in_a_range():
    service = Service()
    for version in ("1.0.0", "1.1.0", "2.0.0", "3.0.0"):
        service.release(version)
    service.advise(ranges=[("1.0.0", "1.1.0"), ("2.0.0", None)])
    for version, exposed in (("1.0.0", True), ("1.1.0", False), ("2.0.0", True),
                             ("3.0.0", True)):
        service.scan("d1", libz=version)
        assert bool(service.exposures()) is exposed, version


def test_S1_R27_removing_the_package_closes_it():
    service = with_libz(Service())
    service.scan("d1", day=1)
    assert service.exposures() == []
    service.advise("A2", day=1)
    assert service.exposures() == []


@pytest.mark.parametrize("severity,days", [(100, 7), (90, 7), (89, 30), (70, 30), (69, 90),
                                           (40, 90), (39, 180), (0, 180)])
def test_S1_R5_the_fix_by_day_follows_the_severity_at_opening(severity, days):
    service = Service()
    service.release("1.0.0")
    service.advise(severity=severity)
    service.scan("d1", day=2, libz="1.0.0")
    assert service.exposures()[0]["fix_by"] == 2 + days


def test_S1_R28_a_record_has_the_fields_of_the_spec():
    service = with_libz(Service())
    assert service.exposures() == [{
        "deployment_id": "d1", "advisory_id": "A1", "ecosystem": "plain", "package": "libz",
        "version": "1.0.0", "via": ["libz"],
        "opened_day": 0, "fix_by": 30, "exploited": False, "overdue": False,
        "accepted_until": None}]


def test_S1_R28_overdue_is_after_the_fix_by_day_of_the_highest_accepted_day():
    service = with_libz(Service())
    service.release("9.0.0", package="other", day=30)
    assert service.exposures()[0]["overdue"] is False
    service.release("9.0.1", package="other", day=31)
    assert service.exposures()[0]["overdue"] is True
    assert service.summary()["overdue"] == 1


def _many(service: Service) -> list[tuple[str, str]]:
    service.release("1.0.0")
    for advisory_id in ("b", "A", "a10", "a2"):
        service.advise(advisory_id)
    for deployment_id in ("d3", "d1", "d2"):
        service.scan(deployment_id, libz="1.0.0")
    return [(d, a) for d in ("d1", "d2", "d3") for a in ("A", "a10", "a2", "b")]


def _pairs(rows) -> list[tuple[str, str]]:
    return [(row["deployment_id"], row["advisory_id"]) for row in rows]


def test_S1_R29_exposures_are_listed_by_deployment_then_advisory_as_strings():
    service = Service()
    assert _many(service) == _pairs(service.exposures())


def test_S1_R29_limit_and_after_page_through_the_list():
    service = Service()
    want = _many(service)
    got, query = [], "?limit=5"
    while True:
        page = service.ok(OPS, "GET", "/exposures" + query)
        got += _pairs(page["exposures"])
        if not page["has_more"]:
            break
        query = f"?limit=5&after={got[-1][0]}/{got[-1][1]}"
    assert got == want
    assert service.ok(OPS, "GET", "/exposures?limit=12")["has_more"] is False
    assert service.ok(OPS, "GET", "/exposures?limit=11")["has_more"] is True
    # `after` need not name an open exposure, or a known deployment.
    assert _pairs(service.exposures("?after=d1/zz")) == want[4:]
    assert _pairs(service.exposures("?after=d0/a")) == want
    assert service.exposures("?after=d9/a") == []


def test_S1_R29_a_team_sees_its_own_and_the_filter_selects_one_deployment():
    service = Service()
    want = _many(service)
    assert _pairs(service.exposures(token="token-t1")) == [p for p in want if p[0] != "d2"]
    assert _pairs(service.exposures(token="token-t2")) == [p for p in want if p[0] == "d2"]
    assert _pairs(service.exposures("?deployment_id=d3")) == want[8:]
    assert _pairs(service.exposures("?deployment_id=d3&after=d3/a10")) == want[10:]
    assert service.exposures("?deployment_id=d1&after=d2/a") == []
    assert service.refused(OPS, "GET", "/exposures?deployment_id=d9") == (404, "not_found")
    assert service.refused(OPS, "GET", "/exposures?deployment_id=") == (404, "not_found")


def test_S1_R29_a_page_holds_100_unless_asked():
    service = Service()
    service.release("1.0.0")
    for number in range(101):
        service.advise(f"A{number:03}")
    service.scan("d1", libz="1.0.0")
    page = service.ok(OPS, "GET", "/exposures")
    assert len(page["exposures"]) == 100 and page["has_more"] is True
    assert len(service.exposures("?limit=500")) == 101


@pytest.mark.parametrize("query", [
    "?limit=0", "?limit=501", "?limit=-1", "?limit=x", "?limit=", "?limit=1.5", "?limit=+5",
    "?limit=999999999999999999999999", "?after=d1", "?after=d1/a/b", "?after=/a", "?after=",
    "?after=d1/a%20b", "?limit=1&limit=2", "?page=1"])
def test_S1_R29_a_bad_query_is_refused(query):
    assert Service().refused(OPS, "GET", "/exposures" + query) == (422, "validation_failed")


# ---- weights and the summary (§11) --------------------------------------------------------

def test_S1_R31_weight_multiplies_exploited_by_ten_and_overdue_by_five():
    assert weight(3, 75, None, 10, 30) == 225
    assert weight(3, 75, 10, 10, 30) == 2250
    assert weight(3, 75, 11, 10, 30) == 225
    assert weight(3, 75, None, 30, 30) == 225
    assert weight(3, 75, None, 31, 30) == 1125
    assert weight(3, 75, 0, 31, 30) == 11250


def test_S1_R32_the_summary_is_as_of_the_highest_accepted_day():
    service = with_libz(Service())
    service.advise("A2", severity=95)
    service.scan("d2", libz="1.0.0")
    service.flag("A1", day=8)
    assert service.summary() == {
        "day": 8, "open_exposures": 4, "overdue": 2, "exploited_open": 2,
        "risk": 3 * 75 * 10 + 3 * 95 * 5 + 5 * 75 * 10 + 5 * 95 * 5}


def test_S1_R10_a_stale_day_changes_nothing():
    service = with_libz(Service())
    service.release("3.0.0", day=5)
    body = {"package": "libz", "version": "4.0.0", "day": 4}
    assert service.refused(FEED, "POST", "/releases", body) == (409, "stale_time")
    service.release("4.0.0", day=5)


# ---- plans (§10) --------------------------------------------------------------------------

def test_S1_R30_one_plan_per_day_and_it_changes_nothing_that_runs():
    service = with_libz(Service())
    assert service.plan(day=0, slots=1) == [("d1", "libz", "1.2.0")]
    assert service.ok(OPS, "GET", "/deployments/d1")["deployment"]["packages"] == [
        {"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]
    assert len(service.exposures()) == 1
    assert service.refused(OPS, "POST", "/plans",
                           {"day": 0, "slots": 1}) == (409, "already_planned")
    assert service.plan(day=1, slots=1) == []  # d1's window is day 0 of the week


@pytest.mark.parametrize("body", [
    {"day": 0}, {"slots": 1}, {"day": 0, "slots": -1}, {"day": 0, "slots": 1001},
    {"day": 0, "slots": 1.0}, {"day": 0, "slots": 1, "x": 1},
])
def test_S1_R30_a_bad_plan_request_is_refused(body):
    assert Service().refused(OPS, "POST", "/plans", body) == (422, "validation_failed")


def test_S1_R30_no_slots_means_an_empty_plan_and_still_takes_the_day():
    service = with_libz(Service())
    assert service.plan(slots=0) == []
    assert service.refused(OPS, "POST", "/plans",
                           {"day": 0, "slots": 1000}) == (409, "already_planned")


def test_S1_R1_only_a_scan_changes_what_a_deployment_runs():
    service = with_libz(Service())
    service.plan()
    service.ok(OPS, "POST", "/deployments/d1/changes", {"day": 0, "criticality": 1})
    service.release("2.0.0")
    service.advise("A2")
    assert service.ok(OPS, "GET", "/deployments/d1")["deployment"]["packages"] == [
        {"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]


def test_S1_R36_a_replayed_plan_is_restored_not_decided_again():
    service = with_libz(Service())
    [route] = [r for r in ROUTES if r.pattern == "/plans"]
    given = {"deployment_id": "d1", "package": "libz", "version": "9.9.9"}
    args = route.parse({"day": 0, "slots": 1}, {})
    args["replay"] = {"plan": {"day": 0, "slots": 1, "upgrades": [given]}}
    status, answer = route.handle(service.fleet, Caller("ops"), {}, args)
    # A recorded stage-1 upgrade names no ecosystem: its package is plain.
    restored = {"ecosystem": "plain", **given}
    assert (status, answer["plan"]["upgrades"]) == (201, [restored])
    assert service.fleet.plans == {0: [restored]}


def test_S1_R32_the_summary_equals_the_sum_over_the_open_exposures():
    """Random scans, advisories, flags and criticality changes: the summary stays the sum of
    what is listed."""
    rng = random.Random(7)
    service = Service(*[(f"d{i}", "t1", rng.randint(1, 5), [0]) for i in range(6)])
    versions = ["1.0.0", "1.1.0", "1.2.0", "1.3.0"]
    for name in ("liba", "libb"):
        for version in versions:
            service.release(version, package=name)
    fleet, day, advisories = service.fleet, 0, []
    for step in range(600):
        day += rng.choice((0, 0, 0, 1, 9))
        action = rng.choice(("scan", "scan", "advise", "flag", "change", "release"))
        if action == "scan":
            names = rng.sample(["liba", "libb"], rng.randint(0, 2))
            service.scan(f"d{rng.randrange(6)}", day=day,
                         **{name: rng.choice(versions) for name in names})
        elif action == "advise":
            low, high = sorted(rng.sample(range(4), 2))
            advisories.append(f"A{step}")
            service.advise(f"A{step}", package=rng.choice(("liba", "libb")), day=day,
                           severity=rng.randint(0, 100), ranges=[(versions[low], versions[high])])
        elif action == "flag" and advisories:
            service.call(FEED, "POST", f"/advisories/{rng.choice(advisories)}/exploited",
                         {"day": day})
        elif action == "change":
            service.ok(OPS, "POST", f"/deployments/d{rng.randrange(6)}/changes",
                       {"day": day, "criticality": rng.randint(1, 5)})
        else:
            service.release(f"2.0.{step}", package="libc", day=day)
        rows, has_more = fleet.exposures_page(None, None, None, 500)
        assert not has_more
        # Rule 2, worked out from scratch: what is open is what is covered.
        assert [(row["deployment_id"], row["advisory_id"]) for row in rows] == sorted(
            (deployment_id, advisory.advisory_id)
            for deployment_id, deployment in fleet.deployments.items()
            for advisory in fleet.advisories.values()
            if advisory.package in deployment.packages
            and advisory.covers(deployment.packages[advisory.package].key)), step
        assert service.summary() == {
            "day": fleet.max_day,
            "open_exposures": len(rows),
            "overdue": sum(row["overdue"] for row in rows),
            "exploited_open": sum(row["exploited"] for row in rows),
            "risk": sum(weight(fleet.deployments[row["deployment_id"]].criticality,
                               fleet.advisories[row["advisory_id"]].severity,
                               fleet.advisories[row["advisory_id"]].exploited_day,
                               fleet.max_day, row["fix_by"]) for row in rows)}, step


def test_S1_R3_deployments_in_window_follows_changes():
    service = Service()
    fleet = service.fleet

    def ids(day):
        return [deployment.deployment_id for deployment in fleet.deployments_in_window(day)]

    assert (ids(0), ids(3), ids(8)) == (["d1", "d2", "d3"], ["d2", "d3"], ["d3"])
    service.ok(OPS, "POST", "/deployments/d1/changes", {"day": 0, "windows": [3]})
    assert (ids(0), ids(10)) == (["d2", "d3"], ["d1", "d2", "d3"])


def test_S1_R27_the_grouping_by_package_follows_the_open_exposures():
    service = with_libz(Service())
    service.release("1.0.0", package="liba")
    service.advise("A2")
    service.advise("B1", package="liba", ranges=[(None, None)])
    deployment = service.fleet.deployments["d1"]

    def groups():
        assert {ecosystem for ecosystem, _ in deployment.exposures_by_package} <= {"plain"}
        return {name: sorted(group) for (_, name), group in
                deployment.exposures_by_package.items()}

    service.scan("d1", libz="1.0.0", liba="1.0.0")
    assert groups() == {"libz": ["A1", "A2"], "liba": ["B1"]}
    assert deployment.exposures_by_package["plain", "libz"]["A1"] == deployment.exposures["A1"]
    service.scan("d1", liba="1.0.0")
    assert groups() == {"liba": ["B1"]}
    service.scan("d1")
    assert groups() == {}


def test_S1_R2_an_advisory_published_after_a_version_was_scanned_counts_for_the_next_scan():
    service = with_libz(Service())
    service.advise("A2")
    service.scan("d2", libz="1.0.0")
    assert [(e["deployment_id"], e["advisory_id"]) for e in service.exposures()] == [
        ("d1", "A1"), ("d1", "A2"), ("d2", "A1"), ("d2", "A2")]
