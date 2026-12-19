"""Stage 4 "Upgrades": a stage-3 export imports; responses repeat exactly; nothing amended,
withdrawn or accepted; scans before the document's highest day and `known` below it are refused.
Needs a running stage-3 service: --stage3-url or EXPOSURE_STAGE3_URL."""
import os

import httpx
import pytest

from cutil import FEED, OPS, SCANNER, Caller, do_reset, err, fleet_body, ok


@pytest.fixture
def stage3(request):
    url = request.config.getoption("--stage3-url") or os.environ.get("EXPOSURE_STAGE3_URL")
    if not url:
        pytest.skip("no stage-3 service: pass --stage3-url")
    with httpx.Client(base_url=url.rstrip("/"), timeout=10) as client:
        yield client


def test_stage3_export_imports_and_continues(stage3, svc):
    assert do_reset(stage3, fleet_body()).status_code == 204
    feed, scanner, ops = Caller(stage3, FEED), Caller(stage3, SCANNER), Caller(stage3, OPS)
    calls = []

    def call(caller, path, body, k, status):
        r = caller.post(path, body, key=k)
        assert r.status_code == status, (path, r.text)
        calls.append((caller.token, path, body, k, r.status_code, r.content))
    for v in ("1.0.0", "1.1.0", "2.0.0"):
        call(feed, "/releases", {"ecosystem": "wren", "package": "libz", "version": v, "day": 0}, f"r{v}", 201)
    call(feed, "/releases", {"ecosystem": "wren", "package": "app", "version": "1.0.0", "day": 0,
                             "requires": [{"package": "libz", "range": {"introduced": None, "fixed": "3.0.0"}}]}, "app", 201)
    call(feed, "/advisories", {"advisory_id": "A1", "ecosystem": "wren", "package": "libz",
                               "ranges": [{"introduced": None, "fixed": "1.1.0"}], "severity": 75,
                               "likelihood": 1, "day": 1}, "adv", 201)
    call(scanner, "/deployments/d3/scans", {"day": 2, "packages": [
        {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
        {"ecosystem": "wren", "package": "app", "version": "1.0.0"}]}, "scan", 200)
    call(feed, "/advisories/A1/exploited", {"day": 3}, "flag", 200)
    call(ops, "/plans", {"day": 6, "slots": 1}, "plan", 201)
    doc = stage3.get("/_test/export", timeout=10)
    assert doc.status_code == 200
    r = svc.http.post("/_test/import", content=doc.content, timeout=10, headers={"Content-Type": "application/json"})
    assert r.status_code == 204, r.text[:300]
    for token, path, body, k, status, content in calls:
        again = svc.caller(token).post(path, body, key=k)
        assert (again.status_code, again.content) == (status, content), (path, again.text, content)
    adv = ok(svc.ops.get("/advisories/A1"))["advisory"]
    assert (adv["amended_day"], adv["withdrawn_day"], adv["exploited_day"], adv["severity"]) == (None, None, 3, 75)
    (e,) = ok(svc.ops.get("/exposures"))["exposures"]
    assert (e["deployment_id"], e["via"], e["accepted_until"], e["exploited"]) == ("d3", ["app"], None, True)
    # the floor is the document's highest day (6): no scan before it, no `known` below it
    err(svc.scanner.post("/deployments/d1/scans", {"day": 5, "packages": []}), 409, "stale_time")
    ok(svc.scanner.post("/deployments/d1/scans", {"day": 6, "packages": []}))

    ok(svc.feed.post("/releases", {"package": "other", "version": "1.0.0", "day": 9}), 201)
    # a stage-3 document carries its history, so `as_of` may go below its highest day; only
    # `known` (and late scans) have the floor (stage 4 "Upgrades")
    assert ok(svc.ops.get("/summary", params={"as_of": 5}))["day"] == 5
    err(svc.ops.get("/summary", params={"as_of": 5, "known": 5}), 422, "validation_failed")
    err(svc.ops.get("/exposures", params={"as_of": 2, "known": 5}), 422, "validation_failed")
    ok(svc.ops.get("/summary", params={"as_of": 5, "known": 6}))
    ok(svc.ops.get("/summary", params={"as_of": 6, "known": 6}))
    err(svc.scanner.post("/deployments/d2/scans", {"day": 5, "packages": []}), 409, "stale_time")
    # the quarter continues with stage-4 requests
    got = ok(svc.feed.post("/advisories/A1/amendments", {"day": 9, "ranges": [{"introduced": None, "fixed": "2.0.0"}]}))
    assert got["advisory"]["amended_day"] == 9
    ok(svc.ops.post("/acceptances", {"deployment_id": "d3", "advisory_id": "A1", "until": 12, "day": 9}), 201)
    (e,) = ok(svc.ops.get("/exposures"))["exposures"]
    assert e["accepted_until"] == 12
    assert ok(svc.ops.get("/summary"))["risk"] == 0
    doc4 = svc.http.get("/_test/export", timeout=10)
    assert svc.http.post("/_test/import", content=doc4.content, timeout=10,
                         headers={"Content-Type": "application/json"}).status_code == 204
    err(svc.scanner.post("/deployments/d2/scans", {"day": 5, "packages": []}), 409, "stale_time")
    assert ok(svc.ops.get("/exposures"))["exposures"] == [e]
