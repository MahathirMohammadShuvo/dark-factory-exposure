"""§6–§11: releases, advisories, scans, deployments, changes, exposures, summary."""
import pytest

from cutil import do_reset, err, fleet_body, ok


def rel(svc, package, version, day=0):
    return ok(svc.feed.post("/releases", {"package": package, "version": version, "day": day}), 201)


def adv(svc, aid="A1", package="libz", ranges=(("1.0.0", "1.2.0"),), severity=75,
        likelihood=100, day=0, status=201):
    body = {"advisory_id": aid, "package": package,
            "ranges": [{"introduced": a, "fixed": b} for a, b in ranges],
            "severity": severity, "likelihood": likelihood, "day": day}
    return ok(svc.feed.post("/advisories", body), status)


def scan(svc, dep, day=0, **running):
    pk = [{"package": p, "version": v} for p, v in running.items()]
    return ok(svc.scanner.post(f"/deployments/{dep}/scans", {"day": day, "packages": pk}))


def exposures(caller, **params):
    got = ok(caller.get("/exposures", params=params or None))
    assert set(got) == {"exposures", "has_more"}
    return got["exposures"]


def pairs(caller, **params):
    return [(e["deployment_id"], e["advisory_id"]) for e in exposures(caller, **params)]


# ---- releases / advisories ----------------------------------------------------------------

def test_release_twice(svc):
    rel(svc, "libz", "1.0.0")
    err(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}),
        409, "already_released")
    rel(svc, "libq", "1.0.0")      # same version, other package is fine


def test_advisory_shape_and_dup(svc):
    got = adv(svc, day=3)
    assert got == {"advisory": {"advisory_id": "A1", "ecosystem": "plain", "package": "libz",
                                "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                                "severity": 75, "likelihood": 100,
                                "published_day": 3, "exploited_day": None,
                                "amended_day": None, "withdrawn_day": None}}
    err(svc.feed.post("/advisories", {"advisory_id": "A1", "package": "libq",
                                      "ranges": [{"introduced": None, "fixed": None}],
                                      "severity": 1, "likelihood": 1, "day": 3}),
        409, "already_exists")
    assert ok(svc.ops.get("/advisories/A1")) == got


def test_exploited(svc):
    adv(svc, day=2)
    got = ok(svc.feed.post("/advisories/A1/exploited", {"day": 9}))["advisory"]
    assert got["exploited_day"] == 9 and got["published_day"] == 2
    err(svc.feed.post("/advisories/A1/exploited", {"day": 10}), 409, "already_exploited")
    assert ok(svc.ops.get("/advisories/A1"))["advisory"]["exploited_day"] == 9
    err(svc.feed.post("/advisories/A2/exploited", {"day": 10}), 404, "not_found")
    err(svc.ops.get("/advisories/A2"), 404, "not_found")


# ---- scans and deployments ----------------------------------------------------------------

def test_deployment_record(svc):
    d = ok(svc.t1.get("/deployments/d1"))
    assert d == {"deployment": {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                                "windows": [0], "packages": [], "last_scan_day": None}}
    rel(svc, "zz", "1.0.0")
    rel(svc, "a-b", "2.0.0")
    rel(svc, "a", "1.0.0")
    got = scan(svc, "d1", 4, zz="1.0.0", **{"a-b": "2.0.0"}, a="1.0.0")["deployment"]
    assert [p["package"] for p in got["packages"]] == ["a", "a-b", "zz"]
    assert got["last_scan_day"] == 4
    assert ok(svc.ops.get("/deployments/d1")) == {"deployment": got}
    got = scan(svc, "d1", 5)["deployment"]
    assert got["packages"] == [] and got["last_scan_day"] == 5


def test_scan_unknown_release(svc):
    rel(svc, "libz", "1.0.0")
    err(svc.scanner.post("/deployments/d1/scans",
                         {"day": 0, "packages": [{"package": "libz", "version": "1.0.1"}]}),
        409, "unknown_release")
    err(svc.scanner.post("/deployments/d1/scans",
                         {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"},
                                                 {"package": "nope", "version": "1.0.0"}]}),
        409, "unknown_release")
    assert ok(svc.ops.get("/deployments/d1"))["deployment"]["last_scan_day"] is None


def test_unknown_deployment(svc):
    err(svc.ops.get("/deployments/nope"), 404, "not_found")
    err(svc.t1.get("/deployments/nope"), 404, "not_found")
    err(svc.ops.post("/deployments/nope/changes", {"day": 0, "criticality": 1}), 404, "not_found")


def test_change(svc):
    got = ok(svc.ops.post("/deployments/d1/changes", {"day": 2, "windows": [6, 1]}))["deployment"]
    assert got["criticality"] == 3 and sorted(got["windows"]) == [1, 6]
    got = ok(svc.ops.post("/deployments/d1/changes", {"day": 2, "criticality": 5}))["deployment"]
    assert got["criticality"] == 5 and sorted(got["windows"]) == [1, 6]
    assert ok(svc.t1.get("/deployments/d1"))["deployment"] == got


# ---- exposures -----------------------------------------------------------------------------

@pytest.mark.parametrize("severity,offset", [(100, 7), (90, 7), (89, 30), (70, 30), (69, 90),
                                             (40, 90), (39, 180), (0, 180)])
def test_fix_by(svc, severity, offset):
    rel(svc, "libz", "1.0.0")
    scan(svc, "d1", 0, libz="1.0.0")
    adv(svc, severity=severity, day=5)
    (e,) = exposures(svc.ops)
    assert e == {"deployment_id": "d1", "advisory_id": "A1", "ecosystem": "plain", "package": "libz",
                 "version": "1.0.0", "via": ["libz"], "opened_day": 5, "fix_by": 5 + offset,
                 "exploited": False, "overdue": False, "accepted_until": None}


@pytest.mark.parametrize("ranges,running,exposed", [
    ([("1.0.0", "1.2.0")], "1.0.0", True),
    ([("1.0.0", "1.2.0")], "1.1.9", True),
    ([("1.0.0", "1.2.0")], "1.2.0", False),
    ([("1.0.0", "1.2.0")], "0.9.9", False),
    ([(None, "1.2.0")], "0.0.0", True),
    ([("1.2.0", None)], "999.0.0", True),
    ([("1.2.0", None)], "1.1.99", False),
    ([(None, None)], "5.5.5", True),
    ([("1.9.0", "1.10.0")], "1.9.5", True),
    ([("1.9.0", "1.10.0")], "1.10.0", False),
    ([("1.0.0", "1.1.0"), ("2.0.0", "2.1.0")], "1.5.0", False),
    ([("1.0.0", "1.1.0"), ("2.0.0", "2.1.0")], "2.0.7", True),
    ([("1.2.10", "1.2.11")], "1.2.9", False),
])
def test_range_membership(svc, ranges, running, exposed):
    rel(svc, "libz", running)
    scan(svc, "d1", 0, libz=running)
    adv(svc, ranges=ranges)
    assert pairs(svc.ops) == ([("d1", "A1")] if exposed else [])


def test_other_package_not_exposed(svc):
    rel(svc, "libq", "1.0.0")
    scan(svc, "d1", 0, libq="1.0.0")
    adv(svc, package="libz", ranges=[(None, None)])
    assert pairs(svc.ops) == []


def test_lifecycle_open_continue_close_reopen(svc):
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        rel(svc, "libz", v)
    adv(svc, ranges=[("1.0.0", "1.2.0")], severity=50, day=0)        # +90
    scan(svc, "d1", 2, libz="1.0.0")
    (e,) = exposures(svc.ops)
    assert (e["opened_day"], e["fix_by"], e["version"]) == (2, 92, "1.0.0")
    scan(svc, "d1", 4, libz="1.1.0")                                 # still inside: same exposure
    (e,) = exposures(svc.ops)
    assert (e["opened_day"], e["fix_by"], e["version"]) == (2, 92, "1.1.0")
    scan(svc, "d1", 6, libz="1.2.0")                                 # closes
    assert exposures(svc.ops) == []
    scan(svc, "d1", 8, libz="1.0.0")                                 # new exposure
    (e,) = exposures(svc.ops)
    assert (e["opened_day"], e["fix_by"]) == (8, 98)
    scan(svc, "d1", 9)                                               # runs nothing: closed
    assert exposures(svc.ops) == []


def test_change_keeps_fix_by_and_criticality_moves_risk(svc):
    rel(svc, "libz", "1.0.0")
    scan(svc, "d1", 0, libz="1.0.0")
    adv(svc, severity=75, day=1)
    assert ok(svc.ops.get("/summary"))["risk"] == 3 * 75
    ok(svc.ops.post("/deployments/d1/changes", {"day": 3, "criticality": 5}))
    (e,) = exposures(svc.ops)
    assert e["fix_by"] == 31 and e["opened_day"] == 1
    assert ok(svc.ops.get("/summary"))["risk"] == 5 * 75


def test_overdue_and_summary(svc):
    rel(svc, "libz", "1.0.0")
    rel(svc, "libq", "1.0.0")
    scan(svc, "d1", 0, libz="1.0.0", libq="1.0.0")
    scan(svc, "d2", 0, libz="1.0.0")
    adv(svc, "A1", ranges=[(None, "2.0.0")], severity=95, day=0)    # fix_by 7
    adv(svc, "A2", package="libq", ranges=[(None, None)], severity=10, day=0)  # fix_by 180
    s = ok(svc.ops.get("/summary"))
    assert s == {"day": 0, "open_exposures": 3, "overdue": 0, "exploited_open": 0,
                 "risk": 3 * 95 + 5 * 95 + 3 * 10}
    rel(svc, "other", "1.0.0", day=7)
    assert ok(svc.ops.get("/summary"))["overdue"] == 0           # day 7 is not > fix_by 7
    rel(svc, "other", "1.0.1", day=8)
    s = ok(svc.ops.get("/summary"))
    assert s == {"day": 8, "open_exposures": 3, "overdue": 2, "exploited_open": 0,
                 "risk": 3 * 95 * 5 + 5 * 95 * 5 + 3 * 10}
    assert [e["overdue"] for e in exposures(svc.ops)] == [True, False, True]
    ok(svc.feed.post("/advisories/A2/exploited", {"day": 8}))
    s = ok(svc.ops.get("/summary"))
    assert s["exploited_open"] == 1 and s["risk"] == 3 * 95 * 5 + 5 * 95 * 5 + 3 * 10 * 10
    assert [e["exploited"] for e in exposures(svc.ops)] == [False, True, False]


def test_highest_day_rises_only_on_success(svc):
    rel(svc, "libz", "1.0.0", day=2)
    err(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 50}),
        409, "already_released")
    err(svc.feed.post("/releases", {"package": "libz", "version": "x", "day": 60}),
        422, "validation_failed")
    err(svc.scanner.post("/deployments/d1/scans",
                         {"day": 70, "packages": [{"package": "q", "version": "1.0.0"}]}),
        409, "unknown_release")
    assert ok(svc.ops.get("/summary"))["day"] == 2
    rel(svc, "libz", "1.0.1", day=2)          # equal day is not stale
    err(svc.feed.post("/releases", {"package": "libz", "version": "1.0.2", "day": 1}),
        409, "stale_time")
    rel(svc, "libz", "1.0.3", day=9)
    assert ok(svc.ops.get("/summary"))["day"] == 9


def test_stale_changes_nothing(svc):
    rel(svc, "libz", "1.0.0", day=5)
    err(svc.feed.post("/advisories", {"advisory_id": "A1", "package": "libz",
                                      "ranges": [{"introduced": None, "fixed": None}],
                                      "severity": 1, "likelihood": 1, "day": 4}),
        409, "stale_time")
    err(svc.ops.get("/advisories/A1"), 404, "not_found")
    err(svc.ops.post("/plans", {"day": 4, "slots": 1}), 409, "stale_time")
    ok(svc.ops.post("/plans", {"day": 5, "slots": 1}), 201)


def test_team_visibility_and_query(svc):
    rel(svc, "libz", "1.0.0")
    for d in ("d1", "d2", "d3"):
        scan(svc, d, 0, libz="1.0.0")
    adv(svc, "A2", ranges=[(None, None)])
    adv(svc, "A1", ranges=[(None, None)])
    assert pairs(svc.ops) == [("d1", "A1"), ("d1", "A2"), ("d2", "A1"), ("d2", "A2"),
                              ("d3", "A1"), ("d3", "A2")]
    assert pairs(svc.t1) == [("d1", "A1"), ("d1", "A2"), ("d3", "A1"), ("d3", "A2")]
    assert pairs(svc.t2) == [("d2", "A1"), ("d2", "A2")]
    assert pairs(svc.t1, deployment_id="d3") == [("d3", "A1"), ("d3", "A2")]
    err(svc.t1.get("/exposures", params={"deployment_id": "d2"}), 404, "not_found")
    err(svc.ops.get("/exposures", params={"deployment_id": "zz"}), 404, "not_found")


def test_string_order(http):
    """Ids order as strings: 'D' < 'a', 'd10' < 'd9'."""
    deps = [{"deployment_id": i, "team_id": "t1", "criticality": 1, "windows": [0]}
            for i in ("d9", "d10", "a", "D", "d1.5", "d1_5", "d1:5", "d1-5")]
    assert do_reset(http, fleet_body(deps)).status_code == 204
    from cutil import Caller, FEED, OPS, SCANNER
    feed, scanner, ops = Caller(http, FEED), Caller(http, SCANNER), Caller(http, OPS)
    ok(feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}), 201)
    for d in deps:
        ok(scanner.post(f"/deployments/{d['deployment_id']}/scans",
                        {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}))
    for a in ("b", "B", "a10", "a9"):
        ok(feed.post("/advisories", {"advisory_id": a, "package": "libz",
                                     "ranges": [{"introduced": None, "fixed": None}],
                                     "severity": 1, "likelihood": 1, "day": 0}), 201)
    got = [(e["deployment_id"], e["advisory_id"]) for e in exposures(ops, limit=500)]
    want = sorted((d["deployment_id"], a) for d in deps for a in ("b", "B", "a10", "a9"))
    assert got == want


def test_pagination(svc):
    rel(svc, "libz", "1.0.0")
    for d in ("d1", "d2", "d3"):
        scan(svc, d, 0, libz="1.0.0")
    for i in range(5):
        adv(svc, f"A{i}", ranges=[(None, None)])
    every = pairs(svc.ops)
    assert len(every) == 15
    got = ok(svc.ops.get("/exposures", params={"limit": 4}))
    assert len(got["exposures"]) == 4 and got["has_more"] is True
    seen, after = [], None
    while True:
        params = {"limit": 4, **({"after": after} if after else {})}
        page = ok(svc.ops.get("/exposures", params=params))
        seen += [(e["deployment_id"], e["advisory_id"]) for e in page["exposures"]]
        if not page["has_more"]:
            break
        after = "/".join(seen[-1])
    assert seen == every
    exact = ok(svc.ops.get("/exposures", params={"limit": 15}))
    assert len(exact["exposures"]) == 15 and exact["has_more"] is False
    # after an id pair that is not itself an exposure
    assert pairs(svc.ops, after="d1/A2x") == every[3:]
    assert pairs(svc.ops, after="d2/zzz") == every[10:]
    assert pairs(svc.ops, after="d3/A4") == []
    assert pairs(svc.ops, deployment_id="d2", after="d2/A1") == [("d2", f"A{i}") for i in (2, 3, 4)]


def test_default_limit_is_100(http):
    deps = [{"deployment_id": f"d{i:03d}", "team_id": "t1", "criticality": 1, "windows": [0]}
            for i in range(60)]
    assert do_reset(http, fleet_body(deps)).status_code == 204
    from cutil import Caller, FEED, OPS, SCANNER
    feed, scanner, ops = Caller(http, FEED), Caller(http, SCANNER), Caller(http, OPS)
    ok(feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}), 201)
    for d in deps:
        ok(scanner.post(f"/deployments/{d['deployment_id']}/scans",
                        {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}))
    for a in ("A1", "A2"):
        ok(feed.post("/advisories", {"advisory_id": a, "package": "libz",
                                     "ranges": [{"introduced": None, "fixed": None}],
                                     "severity": 1, "likelihood": 1, "day": 0}), 201)
    page = ok(ops.get("/exposures"))
    assert len(page["exposures"]) == 100 and page["has_more"] is True
    page = ok(ops.get("/exposures", params={"limit": 500}))
    assert len(page["exposures"]) == 120 and page["has_more"] is False


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 501}, {"limit": "x"}, {"limit": ""},
                                    {"limit": "1.5"}, {"after": "d1"}, {"after": "d1/A1/x"},
                                    {"after": "/A1"}, {"after": "d1/"}, {"after": "d 1/A1"}])
def test_bad_query(svc, params):
    err(svc.ops.get("/exposures", params=params), 422, "validation_failed")
