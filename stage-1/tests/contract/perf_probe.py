"""Worst-case full-volume timing probe (reviewer tool, not a pytest file).

    python perf_probe.py http://127.0.0.1:18081

Loads §2's data volume so that every deployment is exposed to every advisory of every
package it runs (300 x 30 x 6 = 54,000 open exposures), then times single reads, a plan,
and 50 concurrent GET /summary and GET /exposures.
"""
import statistics
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx

FEED, SCANNER, OPS = "pf-feed", "pf-scan", "pf-ops"


def main(url: str) -> None:
    c = httpx.Client(base_url=url, timeout=30)

    def post(tok, path, body):
        r = c.post(path, json=body, headers={"Authorization": f"Bearer {tok}",
                                             "Idempotency-Key": uuid.uuid4().hex})
        assert r.status_code in (200, 201), (path, r.status_code, r.text[:200])
        return r

    teams = [{"team_id": f"team{i}", "token": f"pt{i}"} for i in range(20)]
    deps = [{"deployment_id": f"dep{i:03d}", "team_id": f"team{i % 20}",
             "criticality": 1 + i % 5, "windows": [i % 7]} for i in range(300)]
    t = time.monotonic()
    r = c.post("/_test/reset", json={"teams": teams, "deployments": deps, "feed_token": FEED,
                                     "scanner_token": SCANNER, "ops_token": OPS})
    assert r.status_code == 204, r.text
    print(f"reset 300 deployments: {time.monotonic() - t:.3f}s")
    t = time.monotonic()
    for p in range(100):
        for v in range(30):
            post(FEED, "/releases", {"package": f"p{p:03d}", "version": f"1.{v}.0", "day": 0})
    for i in range(600):
        post(FEED, "/advisories", {"advisory_id": f"ADV{i:04d}", "package": f"p{i % 100:03d}",
                                   "ranges": [{"introduced": None, "fixed": f"1.{29 - i % 3}.0"}],
                                   "severity": i % 101, "likelihood": 10, "day": 0})
    for i, d in enumerate(deps):
        pk = [{"package": f"p{(i + k * 3) % 100:03d}", "version": f"1.{(i + k) % 26}.0"}
              for k in range(30)]
        post(SCANNER, f"/deployments/{d['deployment_id']}/scans", {"day": 0, "packages": pk})
    print(f"load 3,000 releases, 600 advisories, 300 scans: {time.monotonic() - t:.1f}s")
    auth = {"Authorization": f"Bearer {OPS}"}

    def timed(method, path, **kw):
        t0 = time.monotonic()
        resp = c.request(method, path, headers={**auth, **kw.pop("headers", {})}, **kw)
        return time.monotonic() - t0, resp

    dt, r = timed("GET", "/summary")
    print(f"GET /summary: {dt:.3f}s  {r.json()}")
    dt, r = timed("GET", "/exposures", params={"limit": 500})
    print(f"GET /exposures limit=500: {dt:.3f}s")
    dt, r = timed("GET", "/exposures", params={"limit": 500, "after": "dep150/ADV0300"})
    print(f"GET /exposures after mid: {dt:.3f}s")
    for day in range(0, 3):
        dt, r = timed("POST", "/plans", json={"day": day, "slots": 1000},
                      headers={"Idempotency-Key": uuid.uuid4().hex})
        print(f"POST /plans day {day} slots 1000: {dt:.3f}s, {len(r.json()['plan']['upgrades'])} upgrades")

    def one(i):
        with httpx.Client(base_url=url, timeout=30) as own:
            path, params = (("/summary", None) if i % 2 == 0
                            else ("/exposures", {"limit": 500, "after": f"dep{i * 5:03d}/A"}))
            t0 = time.monotonic()
            resp = own.get(path, params=params, headers=auth)
            return time.monotonic() - t0, resp.status_code
    for label, n in (("50 concurrent GET /summary + /exposures", 50),):
        with ThreadPoolExecutor(n) as pool:
            got = list(pool.map(one, range(n)))
        times = sorted(x for x, _ in got)
        print(f"{label}: statuses {sorted(set(s for _, s in got))}, "
              f"median {statistics.median(times):.3f}s, p90 {times[int(0.9 * n)]:.3f}s, "
              f"max {times[-1]:.3f}s, over 1 s: {sum(x >= 1 for x in times)}/{n}")


if __name__ == "__main__":
    main(sys.argv[1])
