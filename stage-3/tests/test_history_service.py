"""`as_of` through the whole service: what a past day reads must be exactly what the service
showed when that day ended (S3-R7 to R9), after a restart and an import too."""
import json
import random

import pytest

from exposure.domain import Fleet
from exposure.journal import Journal
from exposure.routes import ROUTES
from exposure.server import App

PACKAGES = ["app", "api", "lib", "core", "log"]
VERSIONS = ["1.0.0", "1.1.0", "1.2.0", "2.0.0"]
DEPLOYMENTS = ["d1", "d2", "d3", "d4"]


class Driver:
    def __init__(self, path, seed):
        self.path, self.rng = path, random.Random(seed)
        self.app = App(ROUTES, Fleet.from_reset, Journal(str(path)))
        self.day, self.keys, self.released, self.advisories = 0, 0, set(), 0
        self.ends: dict[int, tuple] = {}
        reset = {"teams": [{"team_id": "t1", "token": "t1"}, {"team_id": "t2", "token": "t2"}],
                 "deployments": [{"deployment_id": d, "team_id": f"t{n % 2 + 1}",
                                  "criticality": 1 + n, "windows": [0, 1, 2, 3, 4, 5, 6]}
                                 for n, d in enumerate(DEPLOYMENTS)],
                 "feed_token": "feed", "scanner_token": "scanner", "ops_token": "ops"}
        assert self.send("/_test/reset", None, reset)[0] == 204

    def send(self, path, token, body):
        self.keys += 1
        reply = self.app.dispatch("POST", path, token and f"Bearer {token}", f"k{self.keys}",
                                  json.dumps(body).encode())
        return reply.status, reply.body

    def get(self, path, token="ops"):
        reply = self.app.dispatch("GET", path, f"Bearer {token}", None, b"")
        return reply.status, json.loads(reply.body)

    def reads(self, as_of=None):
        """Everything that can be read of the fleet, now or as of a day."""
        suffix = "" if as_of is None else f"as_of={as_of}"
        rows, after = [], ""
        while True:
            status, page = self.get(f"/exposures?limit=7&{suffix}{after}")
            assert status == 200, page
            rows += page["exposures"]
            if not page["has_more"]:
                break
            after = f"&after={rows[-1]['deployment_id']}/{rows[-1]['advisory_id']}"
        summary = self.get(f"/summary?{suffix}")[1]
        deployments = [self.get(f"/deployments/{d}?{suffix}")[1] for d in DEPLOYMENTS]
        team = self.get(f"/exposures?limit=500&{suffix}", "t2")[1]
        wren = self.get(f"/exposures?limit=500&ecosystem=wren&{suffix}")[1]
        return rows, summary, deployments, team, wren

    # ---- random requests -----------------------------------------------------------------

    def version_range(self):
        low, high = sorted(self.rng.sample(range(len(VERSIONS)), 2))
        return {"introduced": self.rng.choice((None, VERSIONS[low])), "fixed": VERSIONS[high]}

    def release(self):
        ecosystem = self.rng.choice(("plain", "wren"))
        package, version = self.rng.choice(PACKAGES), self.rng.choice(VERSIONS)
        others = [p for p in PACKAGES if p != package]
        requires = [{"package": p, "range": self.version_range()}
                    for p in self.rng.sample(others, self.rng.choice((0, 0, 1, 2)))]
        if self.send("/releases", "feed", {"ecosystem": ecosystem, "package": package,
                                           "version": version, "day": self.day,
                                           "requires": requires})[0] == 201:
            self.released.add((ecosystem, package, version))

    def advise(self):
        self.advisories += 1
        assert self.send("/advisories", "feed", {
            "advisory_id": f"A{self.advisories:03}",
            "ecosystem": self.rng.choice(("plain", "wren")),
            "package": self.rng.choice(PACKAGES), "ranges": [self.version_range()],
            "severity": self.rng.randrange(101), "likelihood": 5, "day": self.day})[0] == 201

    def scan(self):
        chosen: dict = {}
        for ecosystem, package, version in self.rng.sample(sorted(self.released),
                                                           min(6, len(self.released))):
            chosen[ecosystem, package] = version
        packages = [{"ecosystem": e, "package": p, "version": v}
                    for (e, p), v in chosen.items()]
        deployment = self.rng.choice(DEPLOYMENTS)
        assert self.send(f"/deployments/{deployment}/scans", "scanner",
                         {"day": self.day, "packages": packages})[0] == 200

    def change(self):
        deployment = self.rng.choice(DEPLOYMENTS)
        body = {"day": self.day, "criticality": self.rng.randint(1, 5)}
        if self.rng.random() < 0.5:
            body["windows"] = self.rng.sample(range(7), 3)
        assert self.send(f"/deployments/{deployment}/changes", "ops", body)[0] == 200

    def flag(self):
        if self.advisories:
            advisory = f"A{self.rng.randint(1, self.advisories):03}"
            self.send(f"/advisories/{advisory}/exploited", "feed", {"day": self.day})

    def play(self, requests):
        for _ in range(requests):
            if self.rng.random() < 0.08:
                self.day += self.rng.choice((1, 1, 2, 30))
            self.rng.choices((self.release, self.advise, self.scan, self.change, self.flag),
                             (4, 2, 5, 1, 1))[0]()
            status, summary = self.get("/summary")
            assert status == 200
            self.ends[summary["day"]] = self.reads()


def check(driver):
    for day, seen in driver.ends.items():
        assert driver.reads(as_of=day) == seen, day


@pytest.mark.parametrize("seed", range(4))
def test_S3_R8_R9_a_past_day_reads_as_it_was_served(tmp_path, seed):
    driver = Driver(tmp_path / "journal", seed)
    driver.play(300)
    assert any(seen[0] for seen in driver.ends.values())
    check(driver)
    exported = driver.app.dispatch("GET", "/_test/export", None, None, b"").body
    driver.app.journal.close()
    driver.app = App(ROUTES, Fleet.from_reset, Journal(str(driver.path)))        # a restart
    check(driver)
    assert driver.send("/_test/import", None, json.loads(exported))[0] == 204
    check(driver)
    driver.app.journal.close()
