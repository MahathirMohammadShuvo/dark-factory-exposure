"""Stage 3 "Upgrades": a stage-2 export imports; releases require nothing; responses repeat
exactly; the quarter continues; `as_of` below the document's highest day is 422.
Needs a running stage-2 service: --stage2-url or EXPOSURE_STAGE2_URL."""
import os

import httpx
import pytest

from cutil import FEED, OPS, SCANNER, Caller, do_reset, err, fleet_body, ok


@pytest.fixture
def stage2(request):
    url = request.config.getoption("--stage2-url") or os.environ.get("EXPOSURE_STAGE2_URL")
    if not url:
        pytest.skip("no stage-2 service: pass --stage2-url")
    with httpx.Client(base_url=url.rstrip("/"), timeout=10) as client:
        yield client


def test_stage2_export_imports_and_continues(stage2, svc):
    assert do_reset(stage2, fleet_body()).status_code == 204
    feed, scanner, ops, t1 = (Caller(stage2, FEED), Caller(stage2, SCANNER), Caller(stage2, OPS),
                              Caller(stage2, "tok-t1"))
    calls = []

    def call(caller, path, body, k, status):
        r = caller.post(path, body, key=k)
        assert r.status_code == status, (path, r.text)
        calls.append((caller.token, path, body, k, r.status_code, r.content))
    for v in ("1.0.0", "1.1.0", "2.0.0"):
        call(feed, "/releases", {"ecosystem": "wren", "package": "libz", "version": v, "day": 0}, f"r{v}", 201)
    call(feed, "/releases", {"ecosystem": "heron", "package": "libz", "version": "2.0", "day": 0}, "rh", 201)
    call(feed, "/advisories", {"advisory_id": "A1", "ecosystem": "wren", "package": "libz",
                               "ranges": [{"introduced": None, "fixed": "1.1.0"}], "severity": 95,
                               "likelihood": 1, "day": 1}, "adv", 201)
    call(scanner, "/deployments/d3/scans", {"day": 2, "packages": [
        {"ecosystem": "wren", "package": "libz", "version": "1.0.0+b1"},
        {"ecosystem": "heron", "package": "libz", "version": "2.0.0"}]}, "scan", 200)
    call(feed, "/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.1.0", "day": 2}, "yank", 200)
    call(t1, "/freezes", {"deployment_id": "d3", "from": 3, "until": 3, "day": 2}, "frz", 201)
    call(feed, "/releases", {"package": "x", "version": "1.0.0", "day": 2, "requires": []}, "s3body", 422)
    call(ops, "/plans", {"day": 4, "slots": 2}, "plan", 201)
    doc = stage2.get("/_test/export", timeout=10)
    assert doc.status_code == 200
    r = svc.http.post("/_test/import", content=doc.content, timeout=10, headers={"Content-Type": "application/json"})
    assert r.status_code == 204, r.text[:300]
    for token, path, body, k, status, content in calls:
        again = svc.caller(token).post(path, body, key=k)
        assert (again.status_code, again.content) == (status, content), (path, again.text, content)
    # history floor: the document's highest day is 4
    for path in ("/exposures", "/summary", "/deployments/d3"):
        err(svc.ops.get(path, params={"as_of": 3}), 422, "validation_failed")
        ok(svc.ops.get(path, params={"as_of": 4}))
    (e,) = ok(svc.ops.get("/exposures", params={"as_of": 4}))["exposures"]
    assert (e["deployment_id"], e["ecosystem"], e["version"], e["via"]) == ("d3", "wren", "1.0.0+b1", ["libz"])
    # the quarter continues, with stage-3 bodies now accepted
    got = ok(svc.feed.post("/releases", {"ecosystem": "wren", "package": "app", "version": "1.0.0", "day": 5,
                                         "requires": [{"package": "libz", "range": {"introduced": "2.0.0", "fixed": None}}]}), 201)
    assert got["release"]["requires"] == [{"package": "libz", "range": {"introduced": "2.0.0", "fixed": None}}]
    err(svc.feed.post("/releases", {"ecosystem": "wren", "package": "libz", "version": "2.0.0+x", "day": 5}),
        409, "already_released")
    err(svc.feed.post("/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.1.0", "day": 5}),
        409, "already_yanked")
    plan = ok(svc.ops.post("/plans", {"day": 7, "slots": 3}), 201)["plan"]
    assert [(u["deployment_id"], u["ecosystem"], u["version"]) for u in plan["upgrades"] if u["ecosystem"] == "wren"] \
        == [("d3", "wren", "2.0.0")]
    # a stage-3 export of that state imports again, floor included
    doc3 = svc.http.get("/_test/export", timeout=10)
    assert svc.http.post("/_test/import", content=doc3.content, timeout=10,
                         headers={"Content-Type": "application/json"}).status_code == 204
    err(svc.ops.get("/summary", params={"as_of": 3}), 422, "validation_failed")
    assert ok(svc.ops.get("/summary", params={"as_of": 7}))["day"] == 7
