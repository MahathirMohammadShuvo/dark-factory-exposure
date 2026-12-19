"""Stage 2 "Upgrades": a stage-1 export imports, packages are plain, responses repeat exactly,
and the quarter continues. Needs a running stage-1 service: --stage1-url or EXPOSURE_STAGE1_URL.
"""
import os

import httpx
import pytest

from cutil import FEED, OPS, SCANNER, Caller, do_reset, err, fleet_body, ok


@pytest.fixture
def stage1(request):
    url = request.config.getoption("--stage1-url") or os.environ.get("EXPOSURE_STAGE1_URL")
    if not url:
        pytest.skip("no stage-1 service: pass --stage1-url")
    with httpx.Client(base_url=url.rstrip("/"), timeout=10) as client:
        yield client


def test_stage1_export_imports_and_continues(stage1, svc):
    assert do_reset(stage1, fleet_body()).status_code == 204
    s1 = {"feed": Caller(stage1, FEED), "scanner": Caller(stage1, SCANNER), "ops": Caller(stage1, OPS)}
    first = {}
    for v in ("1.0.0", "1.1.0", "1.10.0"):
        first[v] = s1["feed"].post("/releases", {"package": "libz", "version": v, "day": 0}, key=f"r{v}")
        assert first[v].status_code == 201
    first["adv"] = s1["feed"].post("/advisories", {"advisory_id": "A1", "package": "libz",
                                                   "ranges": [{"introduced": None, "fixed": "1.10.0"}],
                                                   "severity": 95, "likelihood": 1, "day": 1}, key="adv")
    first["scan"] = s1["scanner"].post("/deployments/d3/scans", {"day": 2, "packages": [
        {"package": "libz", "version": "1.1.0"}]}, key="scan")
    first["refused"] = s1["scanner"].post("/deployments/d2/scans", {"day": 2, "packages": [
        {"package": "libq", "version": "1.0.0"}]}, key="refused")
    assert first["refused"].status_code == 409
    first["plan"] = s1["ops"].post("/plans", {"day": 3, "slots": 2}, key="plan")
    assert first["plan"].status_code == 201
    first["tok"] = s1["ops"].post("/tokens", {"team_id": "t1", "token": "t1-s1", "day": 3}, key="tok")
    doc = stage1.get("/_test/export", timeout=10)
    assert doc.status_code == 200
    # into the stage-2 service
    r = svc.http.post("/_test/import", content=doc.content, timeout=10,
                      headers={"Content-Type": "application/json"})
    assert r.status_code == 204, r.text[:300]
    # every completed response repeats exactly, byte for byte
    repeats = {
        "1.0.0": (svc.feed, "/releases", {"package": "libz", "version": "1.0.0", "day": 0}, "r1.0.0"),
        "adv": (svc.feed, "/advisories", {"advisory_id": "A1", "package": "libz",
                                          "ranges": [{"introduced": None, "fixed": "1.10.0"}],
                                          "severity": 95, "likelihood": 1, "day": 1}, "adv"),
        "scan": (svc.scanner, "/deployments/d3/scans", {"day": 2, "packages": [
            {"package": "libz", "version": "1.1.0"}]}, "scan"),
        "refused": (svc.scanner, "/deployments/d2/scans", {"day": 2, "packages": [
            {"package": "libq", "version": "1.0.0"}]}, "refused"),
        "plan": (svc.ops, "/plans", {"day": 3, "slots": 2}, "plan"),
        "tok": (svc.ops, "/tokens", {"team_id": "t1", "token": "t1-s1", "day": 3}, "tok"),
    }
    for name, (caller, path, body, k) in repeats.items():
        again = caller.post(path, body, key=k)
        assert again.status_code == first[name].status_code, name
        assert again.json() == first[name].json(), (name, again.text, first[name].text)
    # the state continues: plain packages, ecosystems in new records
    (e,) = ok(svc.ops.get("/exposures"))["exposures"]
    assert (e["deployment_id"], e["ecosystem"], e["package"], e["version"]) == ("d3", "plain", "libz", "1.1.0")
    assert ok(svc.ops.get("/exposures", params={"ecosystem": "plain"}))["exposures"] == [e]
    assert ok(svc.ops.get("/exposures", params={"ecosystem": "wren"}))["exposures"] == []
    dep = ok(svc.ops.get("/deployments/d3"))["deployment"]
    assert dep["packages"] == [{"ecosystem": "plain", "package": "libz", "version": "1.1.0"}]
    err(svc.feed.post("/releases", {"ecosystem": "plain", "package": "libz", "version": "1.1.0",
                                    "day": 3}), 409, "already_released")
    err(svc.ops.post("/plans", {"day": 3, "slots": 1}), 409, "already_planned")
    err(svc.feed.post("/releases", {"package": "libz", "version": "2.0.0", "day": 2}), 409, "stale_time")
    err(svc.t1.get("/deployments/d1"), 401, "unauthenticated")
    ok(svc.caller("t1-s1").get("/deployments/d1"))
    got = ok(svc.feed.post("/releases", {"package": "libz", "version": "2.0.0", "day": 4}), 201)
    assert got == {"release": {"ecosystem": "plain", "package": "libz", "version": "2.0.0", "day": 4, "requires": []}}
    ok(svc.feed.post("/yanks", {"package": "libz", "version": "1.10.0", "day": 4}))
    plan = ok(svc.ops.post("/plans", {"day": 4, "slots": 5}), 201)["plan"]
    assert [(u["deployment_id"], u["ecosystem"], u["version"]) for u in plan["upgrades"]] == \
        [("d3", "plain", "2.0.0")]
    # and a stage-2 export of that state imports into stage 2 again
    doc2 = svc.http.get("/_test/export", timeout=10)
    assert doc2.status_code == 200
    assert svc.http.post("/_test/import", content=doc2.content, timeout=10,
                         headers={"Content-Type": "application/json"}).status_code == 204
    assert ok(svc.ops.get("/exposures"))["exposures"] == [e]


def test_stage1_refusal_of_a_stage2_body_repeats_as_refused(stage1, svc):
    """A stage-1 refusal is repeated exactly as it was, even when stage 2 would now accept the
    same body (here an `ecosystem` field, unknown to stage 1)."""
    assert do_reset(stage1, fleet_body()).status_code == 204
    body = {"ecosystem": "plain", "package": "libz", "version": "1.0.0", "day": 0}
    first = Caller(stage1, FEED).post("/releases", body, key="eco")
    assert first.status_code == 422
    doc = stage1.get("/_test/export", timeout=10)
    r = svc.http.post("/_test/import", content=doc.content, timeout=10,
                      headers={"Content-Type": "application/json"})
    assert r.status_code == 204, r.text[:300]
    again = svc.feed.post("/releases", body, key="eco")
    assert (again.status_code, again.json()) == (422, first.json())
    # the same body under a fresh key is a stage-2 request, and stage 2 accepts it
    ok(svc.feed.post("/releases", body), 201)
    # a different body under the old key is still a reuse
    err(svc.feed.post("/releases", {**body, "version": "2.0.0"}, key="eco"),
        409, "idempotency_key_reuse")
