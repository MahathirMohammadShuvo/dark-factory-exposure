"""§12 retries, §13 state transfer, §2 restart, concurrency and volume."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from cutil import FEED, OPS, SCANNER, Caller, do_reset, err, fleet_body, ok

REL = {"package": "libz", "version": "1.0.0", "day": 0}


def test_repeat_success_returns_same_and_changes_nothing(svc):
    a = svc.feed.post("/releases", REL, key="k1")
    b = svc.feed.post("/releases", REL, key="k1")
    assert (a.status_code, a.json()) == (b.status_code, b.json()) == (201, {"release": {"ecosystem": "plain", **REL, "requires": []}})
    err(svc.feed.post("/releases", REL), 409, "already_released")


def test_repeat_of_refusal(svc):
    body = {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}
    err(svc.scanner.post("/deployments/d1/scans", body, key="s1"), 409, "unknown_release")
    ok(svc.feed.post("/releases", REL), 201)
    err(svc.scanner.post("/deployments/d1/scans", body, key="s1"), 409, "unknown_release")
    assert ok(svc.ops.get("/deployments/d1"))["deployment"]["last_scan_day"] is None
    ok(svc.scanner.post("/deployments/d1/scans", body, key="s2"))


def test_repeat_of_stale_refusal(svc):
    ok(svc.feed.post("/releases", {**REL, "day": 5}), 201)
    err(svc.feed.post("/releases", {"package": "libq", "version": "1.0.0", "day": 4}, key="q"),
        409, "stale_time")
    err(svc.feed.post("/releases", {"package": "libq", "version": "1.0.0", "day": 4}, key="q"),
        409, "stale_time")


def test_repeat_before_stale(svc):
    first = ok(svc.ops.post("/plans", {"day": 1, "slots": 2}, key="p1"), 201)
    ok(svc.feed.post("/releases", {**REL, "day": 9}), 201)
    assert ok(svc.ops.post("/plans", {"day": 1, "slots": 2}, key="p1"), 201) == first


def test_key_reuse_other_body_or_path(svc):
    ok(svc.feed.post("/releases", REL, key="k"), 201)
    err(svc.feed.post("/releases", {**REL, "version": "1.0.1"}, key="k"),
        409, "idempotency_key_reuse")
    err(svc.feed.post("/advisories", {"advisory_id": "A1", "package": "libz",
                                      "ranges": [{"introduced": None, "fixed": None}],
                                      "severity": 1, "likelihood": 1, "day": 0}, key="k"),
        409, "idempotency_key_reuse")
    err(svc.ops.get("/advisories/A1"), 404, "not_found")
    # the first response is still what a repeat gets
    assert ok(svc.feed.post("/releases", REL, key="k"), 201) == {"release": {"ecosystem": "plain", **REL, "requires": []}}


def test_same_body_different_key_order_is_same_body(svc):
    raw1 = b'{"package": "libz", "version": "1.0.0", "day": 0}'
    raw2 = b'{"day": 0,   "version": "1.0.0", "package": "libz"}'
    a = svc.feed.post("/releases", None, key="ko", raw=raw1)
    b = svc.feed.post("/releases", None, key="ko", raw=raw2)
    assert a.status_code == 201 and b.status_code == 201 and a.json() == b.json()


def test_keys_are_per_caller(svc):
    ok(svc.feed.post("/releases", REL, key="shared"), 201)
    ok(svc.scanner.post("/deployments/d1/scans",
                        {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]},
                        key="shared"))
    ok(svc.ops.post("/plans", {"day": 0, "slots": 1}, key="shared"), 201)


def test_keys_survive_token_rotation(svc):
    first = ok(svc.feed.post("/releases", REL, key="rot"), 201)
    ok(svc.ops.post("/tokens", {"role": "feed", "token": "feed-new", "day": 0}))
    again = svc.caller("feed-new").post("/releases", REL, key="rot")
    assert again.status_code == 201 and again.json() == first
    err(svc.caller("feed-new").post("/releases", {**REL, "version": "2.0.0"}, key="rot"),
        409, "idempotency_key_reuse")


def test_repeat_token_request(svc):
    a = ok(svc.ops.post("/tokens", {"team_id": "t1", "token": "n1", "day": 0}, key="tk"))
    b = ok(svc.ops.post("/tokens", {"team_id": "t1", "token": "n1", "day": 0}, key="tk"))
    assert a == b
    ok(svc.caller("n1").get("/deployments/d1"))


def test_repeat_exploited_and_change(svc):
    ok(svc.feed.post("/advisories", {"advisory_id": "A1", "package": "libz",
                                     "ranges": [{"introduced": None, "fixed": None}],
                                     "severity": 1, "likelihood": 1, "day": 0}), 201)
    a = ok(svc.feed.post("/advisories/A1/exploited", {"day": 1}, key="x"))
    assert ok(svc.feed.post("/advisories/A1/exploited", {"day": 1}, key="x")) == a
    c = ok(svc.ops.post("/deployments/d1/changes", {"day": 1, "criticality": 4}, key="c"))
    ok(svc.ops.post("/deployments/d1/changes", {"day": 1, "criticality": 2}))
    assert ok(svc.ops.post("/deployments/d1/changes", {"day": 1, "criticality": 4}, key="c")) == c
    assert ok(svc.ops.get("/deployments/d1"))["deployment"]["criticality"] == 2


def test_concurrent_same_key_one_effect(base_url, svc):
    ok(svc.feed.post("/releases", REL), 201)
    ok(svc.feed.post("/releases", {**REL, "version": "2.0.0"}), 201)
    ok(svc.feed.post("/advisories", {"advisory_id": "A1", "package": "libz",
                                     "ranges": [{"introduced": None, "fixed": "2.0.0"}],
                                     "severity": 99, "likelihood": 1, "day": 0}), 201)
    ok(svc.scanner.post("/deployments/d3/scans",
                        {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}))

    def one(_):
        with httpx.Client(base_url=base_url, timeout=5) as c:
            return c.post("/plans", json={"day": 1, "slots": 3},
                          headers={"Authorization": f"Bearer {OPS}", "Idempotency-Key": "same"})
    with ThreadPoolExecutor(20) as pool:
        got = list(pool.map(one, range(20)))
    assert {r.status_code for r in got} == {201}
    assert len({json.dumps(r.json(), sort_keys=True) for r in got}) == 1


def test_concurrent_distinct_keys_one_plan(base_url, svc):
    def one(i):
        with httpx.Client(base_url=base_url, timeout=5) as c:
            return c.post("/plans", json={"day": 2, "slots": 1},
                          headers={"Authorization": f"Bearer {OPS}", "Idempotency-Key": f"k{i}"})
    with ThreadPoolExecutor(20) as pool:
        got = [r.status_code for r in pool.map(one, range(20))]
    assert sorted(got) == [201] + [409] * 19


def test_concurrent_releases_all_land(base_url, svc):
    def one(i):
        with httpx.Client(base_url=base_url, timeout=5) as c:
            t = time.monotonic()
            r = c.post("/releases", json={"package": "libz", "version": f"1.0.{i}", "day": 0},
                       headers={"Authorization": f"Bearer {FEED}", "Idempotency-Key": f"r{i}"})
            return r.status_code, time.monotonic() - t
    with ThreadPoolExecutor(50) as pool:
        got = list(pool.map(one, range(50)))
    assert [s for s, _ in got] == [201] * 50
    assert max(t for _, t in got) < 1.0, max(t for _, t in got)
    for i in range(50):
        err(svc.feed.post("/releases", {"package": "libz", "version": f"1.0.{i}", "day": 0}),
            409, "already_released")


# ---- §13 transfer ------------------------------------------------------------------------

def populate(svc):
    for v in ("1.0.0", "1.1.0", "2.0.0"):
        ok(svc.feed.post("/releases", {"package": "libz", "version": v, "day": 0}), 201)
    ok(svc.feed.post("/advisories", {"advisory_id": "A1", "package": "libz",
                                     "ranges": [{"introduced": None, "fixed": "1.1.0"}],
                                     "severity": 95, "likelihood": 1, "day": 1}), 201)
    for d in ("d1", "d2", "d3"):
        ok(svc.scanner.post(f"/deployments/{d}/scans",
                            {"day": 2, "packages": [{"package": "libz", "version": "1.0.0"}]}))
    ok(svc.feed.post("/advisories/A1/exploited", {"day": 3}))
    ok(svc.ops.post("/deployments/d2/changes", {"day": 3, "criticality": 1}))
    ok(svc.ops.post("/tokens", {"team_id": "t1", "token": "t1-b", "day": 3}))
    ok(svc.ops.post("/tokens", {"role": "feed", "token": "feed-b", "day": 3}))
    plan = ok(svc.ops.post("/plans", {"day": 3, "slots": 2}, key="plan3"), 201)
    ok(svc.scanner.post("/deployments/d2/scans",
                        {"day": 12, "packages": [{"package": "libz", "version": "2.0.0"}]}))
    return plan


def observe(svc):
    t1 = svc.caller("t1-b")
    return {"summary": ok(svc.ops.get("/summary")),
            "exp": ok(svc.ops.get("/exposures", params={"limit": 500})),
            "deps": [ok(svc.ops.get(f"/deployments/{d}")) for d in ("d1", "d2", "d3")],
            "adv": ok(svc.ops.get("/advisories/A1")),
            "t1": ok(t1.get("/exposures"))}


def test_export_import_round_trip(svc):
    plan = populate(svc)
    before = observe(svc)
    doc = ok(svc.http.get("/_test/export", timeout=10))
    assert do_reset(svc.http, fleet_body()).status_code == 204
    r = svc.http.post("/_test/import", json=doc, timeout=10)
    assert r.status_code == 204, r.text
    assert observe(svc) == before
    # behaves as the exporter would
    assert ok(svc.ops.post("/plans", {"day": 3, "slots": 2}, key="plan3"), 201) == plan
    err(svc.ops.post("/plans", {"day": 12, "slots": 2}, key="plan3"), 409, "idempotency_key_reuse")
    err(svc.ops.post("/plans", {"day": 3, "slots": 1}), 409, "stale_time")
    err(svc.t1.get("/deployments/d1"), 401, "unauthenticated")
    err(svc.feed.post("/releases", {"package": "x", "version": "1.0.0", "day": 12}),
        401, "unauthenticated")
    err(svc.ops.post("/tokens", {"team_id": "t2", "token": FEED, "day": 12}), 409, "token_taken")
    err(svc.caller("feed-b").post("/releases", {"package": "libz", "version": "2.0.0",
                                                "day": 12}), 409, "already_released")
    err(svc.caller("feed-b").post("/advisories/A1/exploited", {"day": 12}),
        409, "already_exploited")
    ok(svc.ops.post("/plans", {"day": 12, "slots": 1}), 201)


@pytest.mark.parametrize("doc", [{}, [], {"format": "nope"}, None, "x", {"teams": []}])
def test_foreign_import_changes_nothing(svc, doc):
    populate(svc)
    before = observe(svc)
    err(svc.http.post("/_test/import", json=doc, timeout=10), 422, "validation_failed")
    assert observe(svc) == before


def test_tampered_import_changes_nothing(svc):
    """A document the service did not produce (its own export, edited) is refused."""
    populate(svc)
    before = observe(svc)
    doc = ok(svc.http.get("/_test/export", timeout=10))
    text = json.dumps(doc)
    assert "2.0.0" in text
    tampered = json.loads(text.replace("2.0.0", "2.0.9"))
    err(svc.http.post("/_test/import", json=tampered, timeout=10), 422, "validation_failed")
    err(svc.http.post("/_test/import", content=b"{not json", timeout=10,
                      headers={"Content-Type": "application/json"}), 422, "validation_failed")
    assert observe(svc) == before


# ---- §2 restart --------------------------------------------------------------------------

def test_state_survives_kill(svc, restart):
    plan = populate(svc)
    before = observe(svc)
    restart()
    assert observe(svc) == before
    assert ok(svc.ops.post("/plans", {"day": 3, "slots": 2}, key="plan3"), 201) == plan
    err(svc.ops.post("/plans", {"day": 3, "slots": 1}), 409, "stale_time")
    err(svc.t1.get("/deployments/d1"), 401, "unauthenticated")


def test_last_response_survives_kill(svc, restart):
    ok(svc.feed.post("/releases", REL, key="last"), 201)
    restart()
    err(svc.feed.post("/releases", REL), 409, "already_released")
    assert ok(svc.feed.post("/releases", REL, key="last"), 201) == {"release": {"ecosystem": "plain", **REL, "requires": []}}


# ---- §2 data volume ----------------------------------------------------------------------

def test_full_volume_latency(http):
    """20 teams, 300 deployments, 100 packages, 3,000 releases, 600 advisories, 30 packages
    each; every request well under 1 s."""
    teams = [{"team_id": f"team{i}", "token": f"vt{i}"} for i in range(20)]
    deps = [{"deployment_id": f"dep{i:03d}", "team_id": f"team{i % 20}",
             "criticality": 1 + i % 5, "windows": [i % 7, (i + 3) % 7]} for i in range(300)]
    t = time.monotonic()
    assert do_reset(http, {"teams": teams, "deployments": deps, "feed_token": FEED,
                           "scanner_token": SCANNER, "ops_token": OPS}).status_code == 204
    assert time.monotonic() - t < 10
    feed, scanner, ops = Caller(http, FEED), Caller(http, SCANNER), Caller(http, OPS)
    slow = []

    def timed(fn, *a, **k):
        t0 = time.monotonic()
        r = fn(*a, **k)
        slow.append((time.monotonic() - t0, a[0]))
        return r
    for p in range(100):
        for v in range(30):
            ok(timed(feed.post, "/releases", {"package": f"p{p:03d}", "version": f"1.{v}.0",
                                              "day": 0}), 201)
    for i in range(600):
        p = i % 100
        ok(timed(feed.post, "/advisories", {
            "advisory_id": f"ADV{i:04d}", "package": f"p{p:03d}",
            "ranges": [{"introduced": f"1.{i % 10}.0", "fixed": f"1.{10 + i % 15}.0"},
                       {"introduced": "1.27.0", "fixed": "1.28.0"}],
            "severity": i % 101, "likelihood": i % 1001, "day": 1}), 201)
    for i, d in enumerate(deps):
        pk = [{"package": f"p{(i + k * 3) % 100:03d}", "version": f"1.{(i + k) % 30}.0"}
              for k in range(30)]
        ok(timed(scanner.post, f"/deployments/{d['deployment_id']}/scans",
                 {"day": 2, "packages": pk}))
    total = ok(timed(ops.get, "/summary"))["open_exposures"]
    assert total > 1000
    for day in range(2, 9):
        plan = ok(timed(ops.post, "/plans", {"day": day, "slots": 1000}), 201)["plan"]
        assert len(plan["upgrades"]) > 0
    after = None
    for _ in range(3):
        page = ok(timed(ops.get, "/exposures", params={"limit": 500, **({"after": after} if after else {})}))
        last = page["exposures"][-1]
        after = f"{last['deployment_id']}/{last['advisory_id']}"
    ok(timed(ops.get, "/summary"))
    doc = timed(http.get, "/_test/export", timeout=10)
    assert doc.status_code == 200
    worst = max(slow)
    assert worst[0] < 1.0, f"slowest {worst}"
