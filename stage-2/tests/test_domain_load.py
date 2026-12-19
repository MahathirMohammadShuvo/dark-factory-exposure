"""Response times at the full data volume of spec §2, with 50 requests in flight.

Heavy, so it only runs when asked. Point it at a running container to hold the limits against
the judged resources:

    LOAD_BASE_URL=http://127.0.0.1:8080 python -m pytest -q -s tests/test_domain_load.py

or set LOAD_LOCAL=1 to start the service from this folder. Either way it resets the service.
Every deployment patches every day and runs 30 packages that each have six open advisories,
which is about 54,000 open exposures: more than any plan can skip.
"""
import itertools
import json
import os
import random
import re
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_domain_service import Running
from test_domain_support import FEED, OPS, SCANNER, reset_body

pytestmark = pytest.mark.skipif(
    not (os.environ.get("LOAD_BASE_URL") or os.environ.get("LOAD_LOCAL")),
    reason="set LOAD_BASE_URL or LOAD_LOCAL to run the load test")

LIMIT = 1.0  # spec §2, seconds
IN_FLIGHT = 50
KEYS = itertools.count()


class Client:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def send(self, method: str, path: str, token: str | None = None, body=None) -> float:
        """Make the request, check it succeeded, and return the seconds it took."""
        headers = {"Idempotency-Key": f"load-{time.time_ns()}-{next(KEYS)}"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data, headers, method=method)
        started = time.perf_counter()
        with urllib.request.urlopen(request, timeout=30) as response:
            response.read()
        return time.perf_counter() - started


def fill(client: Client) -> None:
    """300 deployments, 20 teams, 100 packages, 3,000 releases, 600 advisories."""
    teams = [f"t{i}" for i in range(20)]
    deployments = [(f"d{i:03}", teams[i % 20], 1 + i % 5, [0, 1, 2, 3, 4, 5, 6])
                   for i in range(300)]
    client.send("POST", "/_test/reset", body=reset_body(*deployments, teams=teams))
    names = [f"lib{i:03}" for i in range(100)]
    rng = random.Random(1)
    with ThreadPoolExecutor(20) as pool:
        list(pool.map(lambda pair: client.send("POST", "/releases", FEED, {
            "package": pair[0], "version": f"1.0.{pair[1]}", "day": 0}),
                      itertools.product(names, range(30))))
        scans = [(f"d{i:03}", [{"package": name, "version": f"1.0.{rng.randrange(5)}"}
                               for name in rng.sample(names, 30)]) for i in range(300)]
        list(pool.map(lambda scan: client.send(
            "POST", f"/deployments/{scan[0]}/scans", SCANNER,
            {"day": 0, "packages": scan[1]}), scans))
        list(pool.map(lambda n: client.send("POST", "/advisories", FEED, {
            "advisory_id": f"A{n:03}", "package": names[n % 100],
            "ranges": [{"introduced": "1.0.0", "fixed": "1.0.20"}],
            "severity": n % 101, "likelihood": 100, "day": 0}), range(600)))


def burst(client: Client, calls: list) -> dict[str, float]:
    """Send `calls` with 50 in flight; the slowest time of each kind of request."""
    def timed(call) -> tuple[str, float]:
        kind = f"{call[0]} {re.sub(r'/[dA][0-9]+/', '/{id}/', call[1])}"
        return kind, client.send(*call)

    with ThreadPoolExecutor(IN_FLIGHT) as pool:
        times = list(pool.map(timed, calls))
    slowest: dict[str, float] = {}
    for kind, seconds in times:
        slowest[kind] = max(seconds, slowest.get(kind, 0.0))
    return slowest


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    base = os.environ.get("LOAD_BASE_URL")
    running = None if base else Running(tmp_path_factory.mktemp("load"))
    client = Client(base or running.base)
    started = time.perf_counter()
    fill(client)
    print(f"\nfilled in {time.perf_counter() - started:.1f} s")
    yield client
    if running:
        running.kill()


def report(name: str, slowest: dict[str, float]) -> None:
    for kind, seconds in sorted(slowest.items()):
        print(f"{name}: slowest {kind} {seconds:.3f} s")
    assert max(slowest.values()) < LIMIT


READS = [("GET", "/summary", OPS), ("GET", "/exposures?limit=500", OPS),
         ("GET", "/exposures", "token-t7"),
         ("GET", "/exposures?limit=500&after=d250/A000", OPS), ("GET", "/summary", OPS)]


def test_S1_R8_fifty_concurrent_reads_each_answer_within_a_second(client):
    report("50 in flight", burst(client, READS * 40))


def test_S1_R8_a_plan_and_the_reads_queued_behind_it_answer_within_a_second(client):
    for day in (1, 2, 3):
        calls = [("POST", "/plans", OPS, {"day": day, "slots": 1000})] + READS * 10
        report(f"with the plan of day {day}", burst(client, calls))


def test_S1_R8_writes_among_the_reads_answer_within_a_second(client):
    writes = [("POST", f"/deployments/d{i:03}/changes", OPS,
               {"day": 3, "criticality": 1 + i % 5}) for i in range(25)]
    writes += [("POST", "/advisories/A%03d/exploited" % i, FEED, {"day": 3}) for i in range(25)]
    calls = [call for pair in zip(writes, itertools.cycle(READS)) for call in pair]
    report("reads and writes", burst(client, calls))
