"""Load and replay test at the full data volume of spec §2.

Fills a service over HTTP with a seeded 180-day quarter (20 teams, 300 deployments of 30
packages, 100 packages, 3,000 releases, 600 advisories, about 10,000 recorded requests) and
then times what the limits of §2 and §13 govern: every request (1 s), 50 requests in flight,
export (1 s), import (10 s) and a restart from a kill (60 s). It also checks that the state
and a recorded response are the same after the import and after the restart.

    python tools/load.py                      # build this stage, run it on 2 CPUs and 3 GiB
    python tools/load.py --url http://127.0.0.1:8080 [--container NAME]

Without `--container` there is no restart to time. Exits 1 if a limit is missed or a check
fails. Standard library only.
"""
from __future__ import annotations

import argparse
import gzip
import http.client
import json
import os
import random
import subprocess
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

TEAMS, DEPLOYMENTS, PACKAGES, VERSIONS, ADVISORIES = 20, 300, 100, 30, 600
PER_DEPLOYMENT = 30
EARLY_VERSIONS = 18           # releases of each package published on day 0
EARLY_ADVISORIES = 200        # advisories published on day 0
REQUEST_LIMIT, IMPORT_LIMIT, START_LIMIT = 1.0, 10.0, 60.0
OPS, FEED, SCANNER = "load-ops", "load-feed", "load-scanner"
CONTAINER = "exposure-load"
IMAGE = "exposure-load-image"


class Client:
    """One kept-alive connection per thread; every call is timed by kind."""

    def __init__(self, url: str):
        parts = urlsplit(url)
        self.host, self.port = parts.hostname, parts.port or 80
        self.local = threading.local()
        self.times: dict[str, list[float]] = defaultdict(list)
        self.keys = 0
        self.lock = threading.Lock()

    def call(self, kind: str, method: str, path: str, body=None, token: str | None = None,
             key: str | None = None, raw: bytes | None = None) -> tuple[int, bytes]:
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if key:
            headers["Idempotency-Key"] = key
        headers["Accept-Encoding"] = "gzip"      # as the usual HTTP clients do
        data = raw if raw is not None else None if body is None else json.dumps(body).encode()
        for attempt in (1, 2):
            connection = getattr(self.local, "connection", None)
            if connection is None:
                connection = http.client.HTTPConnection(self.host, self.port, timeout=120)
                self.local.connection = connection
            try:
                began = time.monotonic()
                connection.request(method, path, body=data, headers=headers)
                response = connection.getresponse()
                answer = response.read()
                if response.getheader("Content-Encoding") == "gzip":
                    answer = gzip.decompress(answer)
                if kind:
                    self.times[kind].append(time.monotonic() - began)
                return response.status, answer
            except (OSError, http.client.HTTPException):
                connection.close()
                self.local.connection = None
                if attempt == 2:
                    raise
        raise AssertionError("unreachable")

    def post(self, kind: str, path: str, body: dict, token: str, expect: int = 0,
             key: str | None = None) -> tuple[int, bytes]:
        with self.lock:
            self.keys += 1
            key = key or f"load-{self.keys}"
        status, answer = self.call(kind, "POST", path, body, token, key)
        if expect and status != expect:
            raise SystemExit(f"{path} {body} -> {status} {answer[:300]!r}, wanted {expect}")
        return status, answer

    def read(self, kind: str, path: str, token: str = OPS) -> dict:
        status, answer = self.call(kind, "GET", path, token=token)
        if status != 200:
            raise SystemExit(f"GET {path} -> {status} {answer[:300]!r}")
        return json.loads(answer)


class Quarter:
    """A seeded quarter, played as the feed, the scanner and ops would."""

    def __init__(self, client: Client, seed: int, days: int, scans_per_day: int):
        self.client = client
        self.rng = random.Random(seed)
        self.days, self.scans_per_day = days, scans_per_day
        self.deployments = [f"d{n:03}" for n in range(1, DEPLOYMENTS + 1)]
        self.packages = [f"pkg-{n:03}" for n in range(PACKAGES)]
        self.released = dict.fromkeys(self.packages, 0)     # how many versions are out
        self.running: dict[str, dict[str, int]] = {}        # deployment -> package -> index
        self.advisories: list[str] = []
        self.flagged: set[str] = set()
        self.team_tokens = {f"t{n:02}": f"load-t{n:02}" for n in range(1, TEAMS + 1)}

    @staticmethod
    def version(index: int) -> str:
        return f"1.{index}.0"

    def reset_body(self) -> dict:
        rng = self.rng
        return {
            "teams": [{"team_id": team, "token": f"load-{team}"} for team in self.team_tokens],
            "deployments": [{"deployment_id": d, "team_id": f"t{n % TEAMS + 1:02}",
                             "criticality": rng.randint(1, 5),
                             "windows": sorted(rng.sample(range(7), rng.choice((1, 2, 7))))}
                            for n, d in enumerate(self.deployments)],
            "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}

    def release(self, package: str, day: int) -> None:
        self.client.post("release", "/releases",
                         {"package": package, "version": self.version(self.released[package]),
                          "day": day}, FEED, 201)
        self.released[package] += 1

    def advise(self, day: int) -> None:
        rng = self.rng
        advisory_id = f"A-{len(self.advisories) + 1:04}"
        ranges, low = [], 0
        for _ in range(rng.choice((1, 1, 1, 2, 3))):
            high = low + rng.randint(1, 14)
            ranges.append({"introduced": self.version(low) if low else None,
                           "fixed": self.version(high)})
            low = high + rng.randint(1, 4)
        self.client.post("advisory", "/advisories",
                         {"advisory_id": advisory_id,
                          "package": self.packages[len(self.advisories) % PACKAGES],
                          "ranges": ranges, "severity": rng.randint(0, 100),
                          "likelihood": rng.randint(0, 1000), "day": day}, FEED, 201)
        self.advisories.append(advisory_id)

    def scan(self, deployment: str, day: int) -> None:
        packages = [{"package": p, "version": self.version(i)}
                    for p, i in sorted(self.running[deployment].items())]
        self.client.post("scan", f"/deployments/{deployment}/scans",
                         {"day": day, "packages": packages}, SCANNER, 200)

    def play(self) -> None:
        rng = self.rng
        status, answer = self.client.call("reset", "POST", "/_test/reset", self.reset_body())
        if status != 204:
            raise SystemExit(f"reset -> {status} {answer[:300]!r}")
        for package in self.packages:
            for _ in range(EARLY_VERSIONS):
                self.release(package, 0)
        for _ in range(EARLY_ADVISORIES):
            self.advise(0)
        for deployment in self.deployments:
            self.running[deployment] = {
                p: rng.randrange(EARLY_VERSIONS)
                for p in rng.sample(self.packages, PER_DEPLOYMENT)}
            self.scan(deployment, 0)

        later_days = range(1, self.days)
        releases = defaultdict(list)
        for package in self.packages:
            for day in sorted(rng.choices(later_days, k=VERSIONS - EARLY_VERSIONS)):
                releases[day].append(package)
        advisories = defaultdict(int)
        for day in rng.choices(later_days, k=ADVISORIES - EARLY_ADVISORIES):
            advisories[day] += 1

        for day in range(self.days):
            for package in releases[day]:
                self.release(package, day)
            for _ in range(advisories[day]):
                self.advise(day)
            if day % 2 == 0 and len(self.flagged) < len(self.advisories):
                advisory_id = rng.choice([a for a in self.advisories if a not in self.flagged])
                self.client.post("exploited", f"/advisories/{advisory_id}/exploited",
                                 {"day": day}, FEED, 200)
                self.flagged.add(advisory_id)
            if day % 2 == 1:
                self.client.post("change", f"/deployments/{rng.choice(self.deployments)}/changes",
                                 {"day": day, "criticality": rng.randint(1, 5)}, OPS, 200)
            if day % 9 == 4:
                team = f"t{day % TEAMS + 1:02}"
                self.team_tokens[team] = f"load-{team}-{day}"
                self.client.post("token", "/tokens",
                                 {"team_id": team, "token": self.team_tokens[team], "day": day},
                                 OPS, 200)
            self.patch(day)
            if day % 3 == 0:          # refusals are recorded too
                self.client.post("refusal", "/releases",
                                 {"package": self.packages[0], "version": "1.0.0", "day": day},
                                 FEED, 409)

    def patch(self, day: int) -> None:
        """The day's plan, the scans reporting it, and the teams' own deployments."""
        rng = self.rng
        _, answer = self.client.post("plan", "/plans",
                                     {"day": day, "slots": 36 if day % 7 < 5 else 12}, OPS, 201)
        changed = []
        for upgrade in json.loads(answer)["plan"]["upgrades"]:
            running = self.running[upgrade["deployment_id"]]
            running[upgrade["package"]] = int(upgrade["version"].split(".")[1])
            changed.append(upgrade["deployment_id"])
        changed = sorted(set(changed))[:self.scans_per_day]
        others = rng.sample([d for d in self.deployments if d not in changed],
                            max(0, self.scans_per_day - len(changed)))
        for deployment in others:
            running = self.running[deployment]
            package = rng.choice(sorted(running))
            running[package] = rng.randrange(self.released[package])
        for deployment in changed + others:
            self.scan(deployment, day)


def observe(client: Client, quarter: Quarter) -> tuple:
    """What must be the same after an import or a restart."""
    rows, after = [], ""
    while True:
        page = client.read("exposures page", f"/exposures?limit=500{after}")
        rows.extend(page["exposures"])
        if not page["has_more"]:
            break
        last = page["exposures"][-1]
        after = f"&after={last['deployment_id']}/{last['advisory_id']}"
    return (client.read("summary", "/summary"), rows,
            [client.read("deployment", f"/deployments/{d}") for d in quarter.deployments[::10]])


def read_load(client: Client, quarter: Quarter) -> None:
    for turn in range(20):
        client.read("summary", "/summary")
        client.read("exposures page", "/exposures?limit=500")
        client.read("team exposures", "/exposures", quarter.team_tokens[f"t{1 + turn % 3:02}"])
        client.read("deployment", f"/deployments/{quarter.deployments[turn]}")
        client.read("advisory", f"/advisories/{quarter.advisories[turn]}")


def in_flight(client: Client, quarter: Quarter, day: int) -> None:
    """50 callers at once, each mixing reads with scans and feed writes."""

    def caller(number: int) -> None:
        rng = random.Random(number)
        for turn in range(10):
            deployment = quarter.deployments[(number * 6 + turn) % DEPLOYMENTS]
            kind = turn % 4
            if kind == 0:
                packages = [{"package": p, "version": quarter.version(i)}
                            for p, i in sorted(quarter.running[deployment].items())]
                client.post("50: scan", f"/deployments/{deployment}/scans",
                            {"day": day, "packages": packages}, SCANNER, 200)
            elif kind == 1:
                client.read("50: summary", "/summary")
            elif kind == 2:
                client.read("50: exposures", f"/exposures?limit=100&deployment_id={deployment}")
            else:
                client.post("50: release", "/releases",
                            {"package": f"burst-{number}", "version": f"{rng.randrange(9)}.{turn}.0",
                             "day": day}, FEED, 201)

    with ThreadPoolExecutor(50) as pool:
        list(pool.map(caller, range(50)))


def wait_healthy(client: Client, limit: float = START_LIMIT) -> float:
    began = time.monotonic()
    while True:
        try:
            if client.call("", "GET", "/health")[0] == 200:
                return time.monotonic() - began
        except (OSError, http.client.HTTPException):
            pass
        if time.monotonic() - began > 3 * limit:
            raise SystemExit("the service did not become healthy")
        time.sleep(0.1)


def latencies(client: Client) -> list[str]:
    """Print the time of every kind of request; return the kinds that broke the 1 s limit."""
    slow = []
    print(f"\n{'request':<18}{'count':>7}{'p50 ms':>9}{'p99 ms':>9}{'max ms':>9}")
    for kind, times in sorted(client.times.items()):
        if kind in ("import", "reset"):
            continue
        ordered = sorted(times)
        print(f"{kind:<18}{len(ordered):>7}{ordered[len(ordered) // 2] * 1000:>9.1f}"
              f"{ordered[int(len(ordered) * 0.99)] * 1000:>9.1f}{ordered[-1] * 1000:>9.1f}")
        if ordered[-1] > REQUEST_LIMIT:
            slow.append(f"a {kind} request took {ordered[-1]:.2f} s")
    return slow


def docker(*arguments: str) -> str:
    return subprocess.run(("docker",) + arguments, check=True, capture_output=True,
                          text=True).stdout.strip()


def run(client: Client, options, container: str | None) -> list[str]:
    """Play the quarter and time the limits; return what missed."""
    missed: list[str] = []

    def timed(label: str, seconds: float, limit: float) -> None:
        print(f"{label}: {seconds:.2f} s (limit {limit:g} s)")
        if seconds > limit:
            missed.append(f"{label} took {seconds:.2f} s")

    def check(label: str, holds: bool) -> None:
        print(f"{label}: {'yes' if holds else 'NO'}")
        if not holds:
            missed.append(f"not {label}")

    quarter = Quarter(client, options.seed, options.days, options.scans_per_day)
    began = time.monotonic()
    quarter.play()
    print(f"filled {options.days} days with {client.keys} recorded requests "
          f"in {time.monotonic() - began:.0f} s", flush=True)
    day = options.days - 1
    read_load(client, quarter)
    in_flight(client, quarter, day)

    first_key, first_body = "load-first", {"package": "late", "version": "1.0.0", "day": day}
    first = client.post("release", "/releases", first_body, FEED, 201, key=first_key)
    seen = observe(client, quarter)
    print(f"state: {len(seen[1])} open exposures")

    began = time.monotonic()
    status, document = client.call("export", "GET", "/_test/export")
    export_seconds = time.monotonic() - began
    if status != 200:
        raise SystemExit(f"export -> {status}")
    print(f"export: {len(json.loads(document)['entries'])} entries, {len(document) / 1e6:.1f} MB")
    timed("export", export_seconds, REQUEST_LIMIT)
    if options.save:
        with open(options.save, "wb") as file:
            file.write(document)

    status, _ = client.call("reset", "POST", "/_test/reset", quarter.reset_body())
    check("reset accepted", status == 204)
    began = time.monotonic()
    status, answer = client.call("import", "POST", "/_test/import", raw=document)
    timed("import", time.monotonic() - began, IMPORT_LIMIT)
    check("import accepted", status == 204)
    check("same state after import", observe(client, quarter) == seen)
    check("same response to the repeated key after import",
          client.post("repeat", "/releases", first_body, FEED, key=first_key) == first)

    if container:
        docker("kill", container)
        began = time.monotonic()
        docker("start", container)
        wait_healthy(client)
        timed("restart after a kill, to healthy", time.monotonic() - began, START_LIMIT)
        check("same state after restart", observe(client, quarter) == seen)
        check("same response to the repeated key after restart",
              client.post("repeat", "/releases", first_body, FEED, key=first_key) == first)
        print("memory:", docker("stats", "--no-stream", "--format", "{{.MemUsage}}", container))

    missed.extend(latencies(client))
    timed("\nreset (slowest)", max(client.times["reset"]), IMPORT_LIMIT)
    return missed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--url", help="a running service; without it, build and run one")
    parser.add_argument("--container", help="with --url: the container to kill and start")
    parser.add_argument("--stage", default=os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), help="the folder to build")
    parser.add_argument("--port", type=int, default=18120)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--days", type=int, default=180)
    parser.add_argument("--scans-per-day", type=int, default=30)
    parser.add_argument("--save", help="keep the export document in this file")
    options = parser.parse_args()

    if options.url:
        client = Client(options.url)
        wait_healthy(client)
        missed = run(client, options, options.container)
    else:
        docker("build", "-q", "-t", IMAGE, options.stage)
        client = Client(f"http://127.0.0.1:{options.port}")
        try:
            docker("run", "-d", "--name", CONTAINER, "--cpus", "2", "--memory", "3g",
                   "-e", f"PORT={options.port}", "-p", f"{options.port}:{options.port}", IMAGE)
            print(f"first start, to healthy: {wait_healthy(client):.2f} s")
            missed = run(client, options, CONTAINER)
        finally:
            subprocess.run(["docker", "rm", "-f", "-v", CONTAINER], capture_output=True,
                           check=False)
            subprocess.run(["docker", "rmi", IMAGE], capture_output=True, check=False)
    print("\nMISSED: " + "; ".join(missed) if missed else "\nall limits and checks met")
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
