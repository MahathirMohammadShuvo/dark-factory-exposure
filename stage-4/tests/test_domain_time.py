"""Stage 4 in the domain: amendments and withdrawals, flags with `since`, late scans, `known`,
and how accepted risk shows (D34 to D40)."""
import random
import time

import pytest

from exposure.domain import Fleet, Version
from exposure.versions import order
from test_domain_support import FEED, OPS, SCANNER, Service, reset_body


def libz(service: Service, day: int = 0, severity: int = 50) -> Service:
    """libz 1.0.0, 2.0.0 and 3.0.0; A1 covers below 2.0.0; d1 runs 1.0.0."""
    for version in ("1.0.0", "2.0.0", "3.0.0"):
        service.release(version, day=day)
    service.advise(ranges=[(None, "2.0.0")], severity=severity, day=day)
    service.scan("d1", day=day, libz="1.0.0")
    return service


def amend(service: Service, day: int, advisory_id: str = "A1", **change) -> dict:
    return service.ok(FEED, "POST", f"/advisories/{advisory_id}/amendments",
                      {"day": day, **change})["advisory"]


def withdraw(service: Service, day: int, advisory_id: str = "A1") -> dict:
    return service.ok(FEED, "POST", f"/advisories/{advisory_id}/withdrawal",
                      {"day": day})["advisory"]


def tick(service: Service, day: int) -> None:
    """Raise the highest accepted day."""
    service.release("1.0.0", package=f"tick{day}", day=day)


def one(service: Service, query: str = "") -> dict:
    [row] = service.exposures(query)
    return row


def accept(service: Service, day: int, until: int, deployment_id: str = "d1",
           advisory_id: str = "A1") -> None:
    service.ok(OPS, "POST", "/acceptances", {
        "deployment_id": deployment_id, "advisory_id": advisory_id, "until": until,
        "day": day})


# ---- amendments and withdrawals -----------------------------------------------------------

def test_S4_R1_an_amendment_gives_new_values_from_then_on():
    service = libz(Service())
    record = amend(service, 5, severity=95)
    assert (record["severity"], record["amended_day"], record["withdrawn_day"]) == (95, 5, None)
    assert record["ranges"] == [{"introduced": None, "fixed": "2.0.0"}]
    assert service.ok(OPS, "GET", "/advisories/A1")["advisory"] == record
    row = one(service)
    assert (row["opened_day"], row["fix_by"]) == (0, 7)
    assert service.summary()["risk"] == 3 * 95
    assert one(service, "?as_of=4")["fix_by"] == 90  # the severity that day

    record = amend(service, 8, ranges=[{"introduced": "1.5.0", "fixed": None}])
    assert (record["severity"], record["amended_day"]) == (95, 8)
    assert service.exposures() == []
    assert service.summary()["open_exposures"] == 0
    assert one(service, "?as_of=7")["advisory_id"] == "A1"
    amend(service, 9, ranges=[{"introduced": None, "fixed": None}])
    assert one(service)["opened_day"] == 9  # closed and held again: a new exposure


def test_S4_R1_a_range_amended_but_still_covering_keeps_the_exposure():
    service = libz(Service())
    amend(service, 3, ranges=[{"introduced": "1.0.0", "fixed": "3.0.0"}])
    assert one(service)["opened_day"] == 0
    service.scan("d2", day=3, libz="2.0.0")
    assert len(service.exposures()) == 2


def test_S4_R2_a_withdrawn_advisory_exposes_nothing_and_takes_no_more_changes():
    service = libz(Service())
    record = withdraw(service, 4)
    assert (record["withdrawn_day"], record["severity"]) == (4, 50)
    assert record["ranges"] == [{"introduced": None, "fixed": "2.0.0"}]
    assert service.exposures() == []
    assert service.summary()["risk"] == 0
    service.scan("d3", day=4, libz="1.0.0")
    assert service.exposures() == []
    assert one(service, "?as_of=3")["advisory_id"] == "A1"
    assert service.exposures("?as_of=4") == []
    for url, body in (("/advisories/A1/amendments", {"day": 4, "severity": 1}),
                      ("/advisories/A1/withdrawal", {"day": 4}),
                      ("/advisories/A1/exploited", {"day": 4})):
        assert service.refused(FEED, "POST", url, body) == (409, "withdrawn"), url


@pytest.mark.parametrize("body", [
    {"day": 1}, {"severity": 5}, {"day": 1, "severity": 101}, {"day": 1, "severity": None},
    {"day": 1, "ranges": []}, {"day": 1, "ranges": [{"introduced": "1.0"}]},
    {"day": 1, "ranges": [{"introduced": "2.0.0", "fixed": "1.0.0"}]},
    {"day": 1, "likelihood": 5}, {"day": 1, "severity": 5, "likelihood": 5},
])
def test_S4_R1_a_bad_amendment_is_refused(body):
    service = libz(Service())
    assert service.refused(FEED, "POST", "/advisories/A1/amendments", body) == (
        422, "validation_failed")


def test_S4_R1_the_ranges_of_an_amendment_are_in_the_advisorys_ecosystem():
    service = Service()
    service.ok(FEED, "POST", "/advisories", {
        "advisory_id": "H", "ecosystem": "heron", "package": "libz", "severity": 1,
        "likelihood": 1, "ranges": [{"introduced": None, "fixed": "2.0"}], "day": 0})
    record = amend(service, 1, "H", ranges=[{"introduced": "1.0rc1", "fixed": "1!0"}])
    assert record["ranges"] == [{"introduced": "1.0rc1", "fixed": "1!0"}]
    assert service.refused(FEED, "POST", "/advisories/nope/amendments",
                           {"day": 1, "severity": 1}) == (404, "not_found")
    assert service.refused(FEED, "POST", "/advisories/H/amendments", {
        "day": 0, "ranges": [{"introduced": "1.0.x", "fixed": None}]}) == (
            422, "validation_failed")  # the body before the day
    assert service.refused(FEED, "POST", "/advisories/H/amendments",
                           {"day": 0, "severity": 1}) == (409, "stale_time")


# ---- exploits found late --------------------------------------------------------------------

def test_S4_R3_since_dates_the_exploitation_and_the_past_knows_it_from_the_flag_on():
    service = libz(Service(), day=2)
    tick(service, 20)
    record = service.ok(FEED, "POST", "/advisories/A1/exploited",
                        {"day": 30, "since": 10})["advisory"]
    assert record["exploited_day"] == 10
    assert one(service)["exploited"] is True
    assert one(service, "?as_of=9")["exploited"] is False
    assert one(service, "?as_of=10")["exploited"] is True
    assert one(service, "?as_of=10&known=29")["exploited"] is False
    assert one(service, "?as_of=10&known=30")["exploited"] is True
    assert service.ok(OPS, "GET", "/summary?as_of=10")["risk"] == 3 * 50 * 10
    assert service.ok(OPS, "GET", "/summary?as_of=10&known=29")["risk"] == 3 * 50


@pytest.mark.parametrize("since", [-1, 6, None, "1", 1.0, True])
def test_S4_R3_a_bad_since_is_refused(since):
    service = libz(Service())
    assert service.refused(FEED, "POST", "/advisories/A1/exploited",
                           {"day": 5, "since": since}) == (422, "validation_failed")


def test_S4_R3_since_before_publication_is_refused_after_the_other_states():
    service = libz(Service(), day=5)
    body = {"day": 6, "since": 4}
    assert service.refused(FEED, "POST", "/advisories/A1/exploited",
                           body) == (409, "before_publication")
    service.ok(FEED, "POST", "/advisories/A1/exploited", {"day": 6, "since": 5})
    assert service.refused(FEED, "POST", "/advisories/A1/exploited",
                           body) == (409, "already_exploited")


# ---- late scans ----------------------------------------------------------------------------

def test_S4_R7_a_scan_may_be_up_to_14_days_late_and_nothing_else_may_be():
    service = libz(Service())
    tick(service, 30)
    body = {"day": 15, "packages": []}
    assert service.refused(SCANNER, "POST", "/deployments/d1/scans",
                           body) == (409, "stale_time")
    service.ok(SCANNER, "POST", "/deployments/d1/scans", {**body, "day": 16})
    assert service.fleet.max_day == 30
    assert service.refused(FEED, "POST", "/advisories/A1/withdrawal",
                           {"day": 29}) == (409, "stale_time")
    service.fleet.import_floor = 20
    assert service.refused(SCANNER, "POST", "/deployments/d1/scans",
                           {**body, "day": 19}) == (409, "stale_time")


def test_S4_R6_a_late_scan_moves_the_opened_day_and_holds_until_the_next_scan():
    service = libz(Service())
    service.scan("d1", day=1, libz="2.0.0")
    tick(service, 10)
    service.scan("d1", day=12, libz="1.0.0")
    assert one(service)["opened_day"] == 12
    service.scan("d1", day=4, libz="1.0.0")  # late: it ran the old version from day 4
    row = one(service)
    assert (row["opened_day"], row["fix_by"]) == (4, 94)
    record = service.ok(OPS, "GET", "/deployments/d1")["deployment"]
    assert (record["last_scan_day"], record["packages"][0]["version"]) == (12, "1.0.0")
    assert service.exposures("?as_of=3") == []
    assert one(service, "?as_of=4")["opened_day"] == 4
    assert service.exposures("?as_of=4&known=11") == []  # nobody knew yet
    assert one(service, "?as_of=12")["opened_day"] == 4
    assert service.summary()["open_exposures"] == 1


def test_S4_R6_a_late_scan_after_the_last_one_changes_what_runs():
    service = libz(Service())
    tick(service, 10)
    service.scan("d1", day=3, libz="2.0.0")
    assert service.exposures() == []
    assert service.ok(OPS, "GET", "/deployments/d1")["deployment"]["last_scan_day"] == 3
    assert one(service, "?as_of=2")["version"] == "1.0.0"
    assert one(service, "?as_of=9&known=9")["version"] == "1.0.0"
    assert service.exposures("?as_of=9") == []


def test_S4_R6_scans_of_one_day_take_the_order_they_were_accepted_in():
    service = libz(Service())
    tick(service, 6)
    service.scan("d1", day=3, libz="2.0.0")
    service.scan("d1", day=3, libz="1.0.0")
    assert one(service)["opened_day"] == 3  # closed and open again within day 3


# ---- known ---------------------------------------------------------------------------------

@pytest.mark.parametrize("query", [
    "known=5", "as_of=5&known=4", "as_of=5&known=11", "as_of=5&known=x", "as_of=5&known=",
    "as_of=5&known=-1", "as_of=5&known=5&known=5", "as_of=11&known=11"])
def test_S4_R9_known_is_from_as_of_to_the_highest_day(query):
    service = libz(Service())
    tick(service, 10)
    for url in ("/summary", "/exposures"):
        assert service.refused(OPS, "GET", f"{url}?{query}") == (422, "validation_failed")


def test_S4_R9_known_is_not_before_an_imports_floor_and_deployments_take_none():
    service = libz(Service())
    tick(service, 10)
    service.fleet.import_floor = 7
    assert service.refused(OPS, "GET", "/summary?as_of=2&known=6") == (422,
                                                                       "validation_failed")
    assert service.call(OPS, "GET", "/summary?as_of=2&known=7")[0] == 200
    assert service.call(OPS, "GET", "/summary?as_of=2")[0] == 200
    assert service.refused(OPS, "GET", "/deployments/d1?as_of=2&known=7") == (
        422, "validation_failed")


# ---- accepted risk as it shows --------------------------------------------------------------

def test_S4_R12_an_accepted_exposure_is_not_overdue_and_weighs_nothing():
    service = libz(Service(), severity=95)
    tick(service, 10)
    assert one(service)["overdue"] is True
    accept(service, 10, 20)
    row = one(service)
    assert (row["accepted_until"], row["overdue"]) == (20, False)
    assert service.summary() == {"day": 10, "open_exposures": 1, "overdue": 0,
                                 "exploited_open": 0, "risk": 0}
    assert one(service, "?as_of=9")["accepted_until"] is None
    assert service.ok(OPS, "GET", "/summary?as_of=9")["risk"] == 3 * 95 * 5
    assert service.ok(OPS, "GET", "/summary?as_of=10")["risk"] == 0
    tick(service, 20)
    assert service.summary()["risk"] == 0
    tick(service, 21)
    assert (one(service)["accepted_until"], service.summary()["risk"]) == (None, 3 * 95 * 5)


def test_S4_R12_an_acceptance_also_covers_a_later_exposure_of_the_pair():
    service = libz(Service())
    accept(service, 0, 30)
    service.scan("d1", day=1, libz="2.0.0")
    service.scan("d1", day=2, libz="1.0.0")
    assert one(service)["accepted_until"] == 30
    assert service.summary()["risk"] == 0


# ---- speed at full volume -------------------------------------------------------------------

def test_S4_R14_reads_stay_quick_at_full_volume_with_late_scans_and_amendments():
    """300 deployments of 30 packages with six advisories each (54,000 exposures), a late
    scan for each, 100 amendments: §2 allows 1 s with 50 requests in flight."""
    deployments = [(f"d{i:03}", "t1", 1 + i % 5, [0, 1, 2, 3, 4, 5, 6]) for i in range(300)]
    fleet = Fleet.from_reset(reset_body(*deployments))

    def version(text: str) -> Version:
        return Version(order("plain", text), text)

    names = [("plain", f"lib{i:03}") for i in range(100)]
    for name in names:
        for patch in range(3):
            fleet.release(name, version(f"1.0.{patch}"))
    for number in range(600):
        fleet.publish(f"A{number:03}", names[number % 100], ((None, version("1.0.2")),),
                      number % 101, 100, 0)
    rng = random.Random(1)
    runs = {d: rng.sample(names, 30) for d in fleet.deployment_ids}
    for deployment_id in fleet.deployment_ids:
        fleet.scan(deployment_id, {p: version("1.0.0") for p in runs[deployment_id]}, 0)
    fleet.max_day = 20
    started = time.perf_counter()
    for deployment_id in fleet.deployment_ids:
        fleet.scan(deployment_id, {p: version("1.0.1") for p in runs[deployment_id]}, 10)
    for number in range(100):
        fleet.amend(f"A{number:03}", None, 95, 20)
    assert time.perf_counter() - started < 20  # all 400 writes, far inside 1 s each
    assert fleet.summary()["open_exposures"] == 54000
    for read in (lambda: fleet.summary_at(15), lambda: fleet.summary_at(5, 12),
                 fleet.summary,
                 lambda: fleet.exposures_at(5, 12, None, None, ("d150", "A300"), 500),
                 lambda: fleet.exposures_page(None, None, ("d150", "A300"), 500)):
        started = time.perf_counter()
        read()
        assert time.perf_counter() - started < 0.3
