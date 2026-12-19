"""Reading a day as it is known, now or at an earlier day (stage 3 "Reading the past", stage 4
"Exposures over time", "Late scans", "Reading what was known"; D34 to D40).

Random requests - releases with requirements, publications, amendments, withdrawals, flags
with `since`, scans up to 14 days late, changes and acceptances - go through the routes. A
model that keeps only the accepted requests then works every reading out from the words of
the spec: take the requests known by day k, in the order of their moments, up to day d.
"""
import random

import pytest

from test_domain_support import FEED, OPS, SCANNER, Service

EVERY_DAY = [0, 1, 2, 3, 4, 5, 6]
DEPLOYMENTS = ("d1", "d2", "d3")
NAMES = ("app", "liba", "libb", "libc")
VERSIONS = ("1.0.0", "2.0.0", "3.0.0")


def days_to_fix(severity: int) -> int:
    return 7 if severity >= 90 else 30 if severity >= 70 else 90 if severity >= 40 else 180


class Log:
    """The accepted requests, each with its day, its place in line and its record day."""

    def __init__(self, service: Service):
        self.service = service
        self.entries: list[tuple] = []  # (day, seq, record, kind, data)
        self.highest = 0

    def send(self, token: str, url: str, body: dict, kind: str) -> bool:
        status, answer = self.service.call(token, "POST", url, body)
        assert status != 500, answer
        if status not in (200, 201):
            return False
        data = dict(body)
        parts = url.strip("/").split("/")
        if parts[0] in ("deployments", "advisories") and len(parts) == 3:
            data["deployment_id" if parts[0] == "deployments" else "advisory_id"] = parts[1]
        record = max(self.highest, body["day"])
        self.entries.append((body["day"], len(self.entries), record, kind, data))
        self.highest = record
        return True

    # ---- the model ------------------------------------------------------------------------

    def reading(self, day: int, known: int) -> dict:
        """The exposures and deployments at the end of `day` as known at the end of `known`."""
        seen = [e for e in self.entries if e[2] <= known]
        running = {d: {} for d in DEPLOYMENTS}  # deployment -> name -> version text
        last_scan = dict.fromkeys(DEPLOYMENTS)
        advisories: dict = {}
        criticality = {"d1": 3, "d2": 5, "d3": 1}
        opened: dict = {}  # (deployment, advisory) -> opened day
        for at, _, _, kind, data in sorted(seen):
            if at > day:
                break
            if kind == "scan":
                deployment_id = data["deployment_id"]
                running[deployment_id] = {p["package"]: p["version"] for p in data["packages"]}
                last_scan[deployment_id] = at
            elif kind == "publish":
                advisories[data["advisory_id"]] = {**data, "withdrawn": False}
            elif kind == "amend":
                advisories[data["advisory_id"]].update(
                    {k: data[k] for k in ("ranges", "severity") if k in data})
            elif kind == "withdraw":
                advisories[data["advisory_id"]]["withdrawn"] = True
            elif kind == "change":
                criticality[data["deployment_id"]] = data["criticality"]
            else:
                continue
            holding = {
                (d, a) for d, packages in running.items() for a, advisory in advisories.items()
                if not advisory["withdrawn"] and advisory["package"] in packages
                and any((r["introduced"] is None or packages[advisory["package"]] >= r["introduced"])
                        and (r["fixed"] is None or packages[advisory["package"]] < r["fixed"])
                        for r in advisory["ranges"])}
            opened = {pair: opened.get(pair, at) for pair in holding}

        flags = {e[4]["advisory_id"]: e[4].get("since", e[0]) for e in seen if e[3] == "flag"}
        requires = {(e[4]["package"], e[4]["version"]):
                    [r["package"] for r in e[4].get("requires", [])]
                    for e in self.entries if e[3] == "release"}
        accepted: dict = {}
        for _, _, _, kind, data in seen:
            if kind == "accept" and data["day"] <= day <= data["until"]:
                pair = (data["deployment_id"], data["advisory_id"])
                accepted[pair] = max(accepted.get(pair, 0), data["until"])

        rows, risk = [], 0
        for (deployment_id, advisory_id), start in sorted(opened.items()):
            advisory = advisories[advisory_id]
            name = advisory["package"]
            packages = running[deployment_id]
            exploited = advisory_id in flags and flags[advisory_id] <= day
            fix_by = start + days_to_fix(advisory["severity"])
            until = accepted.get((deployment_id, advisory_id))
            overdue = until is None and day > fix_by
            rows.append({
                "deployment_id": deployment_id, "advisory_id": advisory_id,
                "ecosystem": "plain", "package": name, "version": packages[name],
                "via": self._via(packages, requires, name), "opened_day": start,
                "fix_by": fix_by, "exploited": exploited, "overdue": overdue,
                "accepted_until": until})
            if until is None:
                risk += (criticality[deployment_id] * advisory["severity"]
                         * (10 if exploited else 1) * (5 if overdue else 1))
        summary = {"day": day, "open_exposures": len(rows),
                   "overdue": sum(r["overdue"] for r in rows),
                   "exploited_open": sum(r["exploited"] for r in rows), "risk": risk}
        return {"rows": rows, "summary": summary, "criticality": criticality,
                "packages": running, "last_scan": last_scan}

    @staticmethod
    def _via(packages: dict, requires: dict, wanted: str) -> list:
        edges = {name: [n for n in requires.get((name, version), []) if n in packages]
                 for name, version in packages.items()}
        found = []
        for top in sorted(packages):
            if any(top in listed for listed in edges.values()):
                continue
            seen, stack = {top}, [top]
            while stack:
                for required in edges[stack.pop()]:
                    if required not in seen:
                        seen.add(required)
                        stack.append(required)
            if wanted in seen:
                found.append(top)
        return found


def play(seed: int, steps: int = 140) -> tuple[Service, Log]:
    rng = random.Random(seed)
    service = Service()
    log = Log(service)
    for name in NAMES:
        for version in VERSIONS:
            body = {"package": name, "version": version, "day": 0}
            if name == "app" and version != "3.0.0":
                body["requires"] = [{"package": other, "range": {"introduced": None,
                                                                 "fixed": None}}
                                    for other in rng.sample(NAMES[1:], 2)]
            assert log.send(FEED, "/releases", body, "release")
    advisories: list = []

    def ranges() -> list:
        low, high = sorted(rng.sample([None, *VERSIONS, None], 2), key=lambda v: v or "")
        return [{"introduced": None if low == high else low, "fixed": high}]

    day = 0
    for _ in range(steps):
        day = log.highest + rng.choice((0, 0, 0, 1, 1, 3, 9))
        action = rng.choice(("scan",) * 4 + ("late", "late", "publish", "publish", "amend",
                                              "withdraw", "flag", "change", "accept"))
        deployment_id = rng.choice(DEPLOYMENTS)
        if action in ("scan", "late"):
            when = day if action == "scan" else max(0, log.highest - rng.randint(1, 14))
            packages = [{"package": n, "version": rng.choice(VERSIONS)}
                        for n in rng.sample(NAMES, rng.randint(0, 4))]
            log.send(SCANNER, f"/deployments/{deployment_id}/scans",
                     {"day": when, "packages": packages}, "scan")
        elif action == "publish":
            advisory_id = f"A{len(advisories):02}"
            advisories.append(advisory_id)
            log.send(FEED, "/advisories", {
                "advisory_id": advisory_id, "package": rng.choice(NAMES), "ranges": ranges(),
                "severity": rng.choice((10, 50, 80, 95)), "likelihood": 1, "day": day},
                "publish")
        elif action == "change":
            log.send(OPS, f"/deployments/{deployment_id}/changes",
                     {"day": day, "criticality": rng.randint(1, 5)}, "change")
        elif not advisories:
            continue
        elif action == "amend":
            body = {"day": day}
            if rng.random() < 0.6:
                body["ranges"] = ranges()
            if rng.random() < 0.6 or len(body) == 1:
                body["severity"] = rng.choice((5, 45, 75, 99))
            log.send(FEED, f"/advisories/{rng.choice(advisories)}/amendments", body, "amend")
        elif action == "withdraw" and rng.random() < 0.5:
            log.send(FEED, f"/advisories/{rng.choice(advisories)}/withdrawal", {"day": day},
                     "withdraw")
        elif action == "flag":
            body = {"day": day}
            if rng.random() < 0.6:
                body["since"] = rng.randint(max(0, day - 30), day)
            log.send(FEED, f"/advisories/{rng.choice(advisories)}/exploited", body, "flag")
        elif action == "accept":
            exposed = sorted(service.fleet.deployments[deployment_id].exposures)
            if exposed:
                log.send(OPS, "/acceptances", {
                    "deployment_id": deployment_id, "advisory_id": rng.choice(exposed),
                    "until": day + rng.choice((0, 3, 40)), "day": day}, "accept")
    return service, log


def every_row(service: Service, query: str) -> list:
    rows, after = [], ""
    while True:
        page = service.ok(OPS, "GET", f"/exposures?limit=3{query}{after}")
        rows += page["exposures"]
        if not page["has_more"]:
            return rows
        last = page["exposures"][-1]
        after = f"&after={last['deployment_id']}/{last['advisory_id']}"


def compare(service: Service, log: Log, day: int, known: int | None) -> None:
    want = log.reading(day, log.highest if known is None else known)
    query = f"&as_of={day}" + ("" if known is None else f"&known={known}")
    assert every_row(service, query) == want["rows"], (day, known)
    assert service.ok(OPS, "GET", "/summary?" + query[1:]) == want["summary"], (day, known)


@pytest.mark.parametrize("seed", range(12))
def test_S4_R9_R10_every_day_reads_as_it_was_known_on_every_later_day(seed):
    service, log = play(seed)
    rng = random.Random(seed)
    highest = service.fleet.max_day
    assert highest == log.highest
    days = sorted({0, highest, *rng.sample(range(highest + 1), min(highest + 1, 30))})
    for day in days:
        compare(service, log, day, None)
        for known in {day, highest, min(highest, day + rng.randint(0, 20)),
                      rng.randint(day, highest)}:
            compare(service, log, day, known)


@pytest.mark.parametrize("seed", range(12))
def test_S4_R6_the_present_is_the_highest_day_as_known_now(seed):
    service, log = play(seed)
    highest = service.fleet.max_day
    want = log.reading(highest, highest)
    assert every_row(service, "") == want["rows"]
    assert service.summary() == want["summary"]
    for deployment_id in DEPLOYMENTS:
        record = service.ok(OPS, "GET", f"/deployments/{deployment_id}")["deployment"]
        assert record["last_scan_day"] == want["last_scan"][deployment_id]
        assert {p["package"]: p["version"] for p in record["packages"]} == \
            want["packages"][deployment_id]
        for day in (0, highest // 2, highest):
            then = log.reading(day, highest)
            past = service.ok(OPS, "GET",
                              f"/deployments/{deployment_id}?as_of={day}")["deployment"]
            assert past["last_scan_day"] == then["last_scan"][deployment_id], (day,)
            assert past["criticality"] == then["criticality"][deployment_id]
            assert {p["package"]: p["version"] for p in past["packages"]} == \
                then["packages"][deployment_id]
