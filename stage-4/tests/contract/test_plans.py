"""§10 plans against §1 rules 3 and 4, plus a model-checked random fleet."""
import random

import pytest

from cutil import FEED, OPS, SCANNER, Caller, do_reset, err, ok


def vkey(v):
    return tuple(int(x) for x in v.split("."))


def inside(v, ranges):
    return any((r["introduced"] is None or vkey(v) >= vkey(r["introduced"])) and
               (r["fixed"] is None or vkey(v) < vkey(r["fixed"])) for r in ranges)


def fix_offset(sev):
    return 7 if sev >= 90 else 30 if sev >= 70 else 90 if sev >= 40 else 180


class Model:
    """The spec's account of a fleet, kept by the test."""

    def __init__(self, deployments):
        self.deps = {d["deployment_id"]: {"crit": d["criticality"], "windows": set(d["windows"]),
                                          "team": d["team_id"], "running": {}, "last": None}
                     for d in deployments}
        self.releases = {}          # package -> set of versions
        self.advs = {}              # id -> dict
        self.open = {}              # (dep, adv) -> opened_day
        self.day = 0

    def refresh(self, day):
        for d, dep in self.deps.items():
            for a, ad in self.advs.items():
                v = dep["running"].get(ad["package"])
                holds = v is not None and inside(v, ad["ranges"])
                if holds and (d, a) not in self.open:
                    self.open[(d, a)] = day
                elif not holds and (d, a) in self.open:
                    del self.open[(d, a)]

    def exposures(self):
        out = []
        for (d, a), opened in sorted(self.open.items()):
            ad = self.advs[a]
            fb = opened + fix_offset(ad["severity"])
            out.append({"deployment_id": d, "advisory_id": a, "ecosystem": "plain", "package": ad["package"],
                        "version": self.deps[d]["running"][ad["package"]], "via": [ad["package"]], "opened_day": opened,
                        "fix_by": fb, "exploited": ad["exploited"] is not None,
                        "overdue": self.day > fb, "accepted_until": None})
        return out

    def summary(self):
        ex = self.exposures()
        risk = 0
        for e in ex:
            ad = self.advs[e["advisory_id"]]
            w = self.deps[e["deployment_id"]]["crit"] * ad["severity"]
            if ad["exploited"] is not None and ad["exploited"] <= self.day:
                w *= 10
            if self.day > e["fix_by"]:
                w *= 5
            risk += w
        return {"day": self.day, "open_exposures": len(ex),
                "overdue": sum(e["overdue"] for e in ex),
                "exploited_open": sum(e["exploited"] for e in ex), "risk": risk}

    def check_plan(self, day, slots, upgrades):
        """Rules 3 and 4 of §1."""
        assert len(upgrades) <= slots, upgrades
        seen = set()
        for u in upgrades:
            assert set(u) >= {"deployment_id", "package", "version"}, u
            d, p, v = u["deployment_id"], u["package"], u["version"]
            assert d in self.deps, u
            dep = self.deps[d]
            assert day % 7 in dep["windows"], f"{u} outside windows on day {day}"
            assert p in dep["running"], f"{u}: deployment does not run {p}"
            assert v in self.releases.get(p, ()), f"{u}: not released"
            assert vkey(v) > vkey(dep["running"][p]), f"{u}: not newer"
            assert (d, p) not in seen, f"two upgrades for {d}/{p}"
            seen.add((d, p))
        if len(upgrades) < slots:
            for (d, a) in self.open:
                dep, ad = self.deps[d], self.advs[a]
                p = ad["package"]
                if day % 7 not in dep["windows"] or (d, p) in seen:
                    continue
                cur = vkey(dep["running"][p])
                closing = [v for v in self.releases.get(p, ()) if vkey(v) > cur
                           and not inside(v, ad["ranges"])]
                assert not closing, (f"plan has {len(upgrades)} < {slots} upgrades but upgrading "
                                     f"{d}/{p} to {closing[0]} would close {a}")


@pytest.fixture
def fleet(http):
    deps = [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
            {"deployment_id": "d2", "team_id": "t1", "criticality": 5, "windows": [0, 3]},
            {"deployment_id": "d3", "team_id": "t1", "criticality": 1,
             "windows": [0, 1, 2, 3, 4, 5, 6]}]
    body = {"teams": [{"team_id": "t1", "token": "tt1"}], "deployments": deps,
            "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}
    assert do_reset(http, body).status_code == 204
    return Caller(http, FEED), Caller(http, SCANNER), Caller(http, OPS), Model(deps)


def test_plan_basic_and_once_per_day(fleet):
    feed, scanner, ops, _ = fleet
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        ok(feed.post("/releases", {"package": "libz", "version": v, "day": 0}), 201)
    ok(feed.post("/advisories", {"advisory_id": "A1", "package": "libz",
                                 "ranges": [{"introduced": "1.0.0", "fixed": "1.1.0"}],
                                 "severity": 75, "likelihood": 1, "day": 0}), 201)
    ok(scanner.post("/deployments/d1/scans",
                    {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}))
    plan = ok(ops.post("/plans", {"day": 0, "slots": 5}), 201)["plan"]
    assert plan["day"] == 0 and plan["slots"] == 5
    assert [(u["deployment_id"], u["package"]) for u in plan["upgrades"]] == [("d1", "libz")]
    assert plan["upgrades"][0]["version"] in ("1.1.0", "1.2.0")
    err(ops.post("/plans", {"day": 0, "slots": 5}), 409, "already_planned")
    err(ops.post("/plans", {"day": 0, "slots": 1}), 409, "already_planned")
    # the plan changes nothing a deployment runs
    d = ok(ops.get("/deployments/d1"))["deployment"]
    assert d["packages"] == [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]
    assert len(ok(ops.get("/exposures"))["exposures"]) == 1


def test_plan_respects_windows(fleet):
    feed, scanner, ops, m = fleet
    ok(feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}), 201)
    ok(feed.post("/releases", {"package": "libz", "version": "2.0.0", "day": 0}), 201)
    ok(feed.post("/advisories", {"advisory_id": "A1", "package": "libz",
                                 "ranges": [{"introduced": None, "fixed": "2.0.0"}],
                                 "severity": 99, "likelihood": 1, "day": 0}), 201)
    for d in ("d1", "d2", "d3"):
        ok(scanner.post(f"/deployments/{d}/scans",
                        {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}))
    want = {1: {"d3"}, 3: {"d2", "d3"}, 7: {"d1", "d2", "d3"}, 10: {"d2", "d3"}, 15: {"d3"}}
    for day, deps in want.items():
        plan = ok(ops.post("/plans", {"day": day, "slots": 10}), 201)["plan"]
        assert {u["deployment_id"] for u in plan["upgrades"]} == deps, (day, plan)


def test_change_of_windows_applies_to_later_plans(fleet):
    feed, scanner, ops, _ = fleet
    ok(feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}), 201)
    ok(feed.post("/releases", {"package": "libz", "version": "2.0.0", "day": 0}), 201)
    ok(feed.post("/advisories", {"advisory_id": "A1", "package": "libz",
                                 "ranges": [{"introduced": None, "fixed": "2.0.0"}],
                                 "severity": 99, "likelihood": 1, "day": 0}), 201)
    ok(scanner.post("/deployments/d1/scans",
                    {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}))
    assert ok(ops.post("/plans", {"day": 2, "slots": 3}), 201)["plan"]["upgrades"] == []
    ok(ops.post("/deployments/d1/changes", {"day": 3, "windows": [3]}))
    assert len(ok(ops.post("/plans", {"day": 3, "slots": 3}), 201)["plan"]["upgrades"]) == 1


def test_rule4_fills_slots(fleet):
    """Every closable exposure in window gets an upgrade when slots allow."""
    feed, scanner, ops, m = fleet
    for p in ("pa", "pb", "pc"):
        for v in ("1.0.0", "1.5.0", "2.0.0"):
            ok(feed.post("/releases", {"package": p, "version": v, "day": 0}), 201)
            m.releases.setdefault(p, set()).add(v)
    for i, p in enumerate(("pa", "pb", "pc")):
        ranges = [{"introduced": None, "fixed": "1.5.0"}]
        ok(feed.post("/advisories", {"advisory_id": f"A{i}", "package": p, "ranges": ranges,
                                     "severity": 10 * (i + 1), "likelihood": 1, "day": 0}), 201)
        m.advs[f"A{i}"] = {"package": p, "ranges": ranges, "severity": 10 * (i + 1),
                           "exploited": None}
    for d in ("d1", "d2", "d3"):
        pk = {"pa": "1.0.0", "pb": "1.0.0", "pc": "1.0.0"}
        ok(scanner.post(f"/deployments/{d}/scans",
                        {"day": 0, "packages": [{"package": p, "version": v}
                                                for p, v in pk.items()]}))
        m.deps[d]["running"] = dict(pk)
    m.refresh(0)
    for day, slots in ((0, 9), (1, 2)):
        plan = ok(ops.post("/plans", {"day": day, "slots": slots}), 201)["plan"]
        m.check_plan(day, slots, plan["upgrades"])
        assert len(plan["upgrades"]) == min(slots, 9 if day == 0 else 3)


def test_upgrade_not_closing_does_not_count_but_rule3_holds(fleet):
    """Only a version past every range closes; a newer version still inside does not."""
    feed, scanner, ops, m = fleet
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        ok(feed.post("/releases", {"package": "libz", "version": v, "day": 0}), 201)
        m.releases.setdefault("libz", set()).add(v)
    ranges = [{"introduced": None, "fixed": "1.1.0"}, {"introduced": "1.1.0", "fixed": "1.2.0"}]
    ok(feed.post("/advisories", {"advisory_id": "A1", "package": "libz", "ranges": ranges,
                                 "severity": 50, "likelihood": 1, "day": 0}), 201)
    m.advs["A1"] = {"package": "libz", "ranges": ranges, "severity": 50, "exploited": None}
    ok(scanner.post("/deployments/d3/scans",
                    {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}))
    m.deps["d3"]["running"] = {"libz": "1.0.0"}
    m.refresh(0)
    plan = ok(ops.post("/plans", {"day": 1, "slots": 1}), 201)["plan"]
    m.check_plan(1, 1, plan["upgrades"])
    assert len(plan["upgrades"]) == 1       # rule 4: 1.2.0 would close A1


def test_no_exposure_no_required_upgrade(fleet):
    feed, scanner, ops, m = fleet
    ok(feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}), 201)
    ok(feed.post("/releases", {"package": "libz", "version": "1.1.0", "day": 0}), 201)
    ok(scanner.post("/deployments/d3/scans",
                    {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}))
    plan = ok(ops.post("/plans", {"day": 0, "slots": 3}), 201)["plan"]
    for u in plan["upgrades"]:        # optional upgrades must still obey rule 3
        assert (u["deployment_id"], u["package"], u["version"]) == ("d3", "libz", "1.1.0")


@pytest.mark.parametrize("seed", range(4))
def test_random_fleet_matches_model(http, seed):
    """A random month: every response is checked against the spec's account of the fleet."""
    rng = random.Random(seed)
    teams = [{"team_id": f"t{i}", "token": f"tok{i}-{seed}"} for i in range(3)]
    deps = [{"deployment_id": f"dep{i}", "team_id": f"t{i % 3}", "criticality": rng.randint(1, 5),
             "windows": sorted(rng.sample(range(7), rng.randint(1, 3)))} for i in range(12)]
    body = {"teams": teams, "deployments": deps,
            "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}
    assert do_reset(http, body).status_code == 204
    feed, scanner, ops = Caller(http, FEED), Caller(http, SCANNER), Caller(http, OPS)
    m = Model(deps)
    pkgs = [f"pkg{i}" for i in range(5)]

    def release(p, v, day):
        r = feed.post("/releases", {"package": p, "version": v, "day": day})
        if v in m.releases.get(p, ()):
            err(r, 409, "already_released")
        else:
            ok(r, 201)
            m.releases.setdefault(p, set()).add(v)

    for p in pkgs:
        for v in ("1.0.0", "1.1.0", "1.9.0", "1.10.0", "2.0.0"):
            release(p, v, 0)
    for d in deps:
        run = {p: rng.choice(sorted(m.releases[p])) for p in rng.sample(pkgs, 3)}
        ok(scanner.post(f"/deployments/{d['deployment_id']}/scans",
                        {"day": 0, "packages": [{"package": p, "version": v}
                                                for p, v in run.items()]}))
        m.deps[d["deployment_id"]]["running"] = run
        m.deps[d["deployment_id"]]["last"] = 0
    m.refresh(0)
    n_adv = 0
    for day in range(0, 30):
        m.day = day
        # feed
        if rng.random() < 0.5:
            p = rng.choice(pkgs)
            release(p, f"{rng.randint(1, 3)}.{rng.randint(0, 12)}.{rng.randint(0, 2)}", day)
        for _ in range(rng.randint(0, 2)):
            n_adv += 1
            p = rng.choice(pkgs)
            a, b = sorted(rng.sample(sorted(m.releases[p], key=vkey), 2), key=vkey)
            ranges = [{"introduced": rng.choice([None, a]), "fixed": rng.choice([b, b, None])}]
            sev = rng.randint(0, 100)
            aid = f"ADV-{n_adv:03d}"
            got = ok(feed.post("/advisories", {"advisory_id": aid, "package": p, "ranges": ranges,
                                               "severity": sev, "likelihood": 5, "day": day}), 201)
            assert got["advisory"]["published_day"] == day
            m.advs[aid] = {"package": p, "ranges": ranges, "severity": sev, "exploited": None}
            m.refresh(day)
        if m.advs and rng.random() < 0.3:
            aid = rng.choice(sorted(m.advs))
            r = feed.post(f"/advisories/{aid}/exploited", {"day": day})
            if m.advs[aid]["exploited"] is None:
                assert ok(r)["advisory"]["exploited_day"] == day
                m.advs[aid]["exploited"] = day
            else:
                err(r, 409, "already_exploited")
        if rng.random() < 0.2:
            d = rng.choice(deps)["deployment_id"]
            ch = {"day": day, "criticality": rng.randint(1, 5)}
            if rng.random() < 0.5:
                ch["windows"] = sorted(rng.sample(range(7), rng.randint(1, 4)))
            got = ok(ops.post(f"/deployments/{d}/changes", ch))["deployment"]
            m.deps[d]["crit"] = ch["criticality"]
            if "windows" in ch:
                m.deps[d]["windows"] = set(ch["windows"])
            assert got["criticality"] == ch["criticality"]
        # plan, then carry out some of it and scan
        slots = rng.randint(0, 6)
        plan = ok(ops.post("/plans", {"day": day, "slots": slots}), 201)["plan"]
        assert plan["day"] == day and plan["slots"] == slots
        m.check_plan(day, slots, plan["upgrades"])
        done = {}
        for u in plan["upgrades"]:
            if rng.random() < 0.8:
                done.setdefault(u["deployment_id"], {})[u["package"]] = u["version"]
        if rng.random() < 0.3:     # a team deploys on its own
            d = rng.choice(deps)["deployment_id"]
            p = rng.choice(pkgs)
            done.setdefault(d, {})[p] = rng.choice(sorted(m.releases[p]))
        for d, ups in sorted(done.items()):
            run = {**m.deps[d]["running"], **ups}
            got = ok(scanner.post(f"/deployments/{d}/scans",
                                  {"day": day, "packages": [{"package": p, "version": v}
                                                            for p, v in run.items()]}))
            m.deps[d]["running"] = run
            m.deps[d]["last"] = day
            assert got["deployment"]["packages"] == [{"ecosystem": "plain", "package": p, "version": run[p]}
                                                     for p in sorted(run)]
        m.refresh(day)
        # observe
        listed, after = [], None
        while True:
            params = {"limit": 7, **({"after": after} if after else {})}
            page = ok(ops.get("/exposures", params=params))
            listed += page["exposures"]
            if not page["has_more"]:
                break
            last = page["exposures"][-1]
            after = f"{last['deployment_id']}/{last['advisory_id']}"
        assert listed == m.exposures(), f"day {day}"
        assert ok(ops.get("/summary")) == m.summary(), f"day {day}"
        for t in teams:
            mine = ok(Caller(http, t["token"]).get("/exposures", params={"limit": 500}))
            assert mine["exposures"] == [e for e in m.exposures()
                                         if m.deps[e["deployment_id"]]["team"] == t["team_id"]]
    for d in deps:
        rec = ok(ops.get(f"/deployments/{d['deployment_id']}"))["deployment"]
        md = m.deps[d["deployment_id"]]
        assert rec["criticality"] == md["crit"] and set(rec["windows"]) == md["windows"]
        assert rec["last_scan_day"] == md["last"]
