"""Stage 2 "Plans", "Yanked releases" and "Freezes" against rules 3 and 4 (slots), plus a
model-checked random month across the four ecosystems."""
import random

import pytest

from cutil import FEED, OPS, SCANNER, Caller, do_reset, err, ok
from vorder import ECOSYSTEMS, inside, key, parse


def fix_offset(sev):
    return 7 if sev >= 90 else 30 if sev >= 70 else 90 if sev >= 40 else 180


class Model:
    """The stage-2 spec's account of a fleet, kept by the test."""

    def __init__(self, deployments):
        self.deps = {d["deployment_id"]: {"crit": d["criticality"], "windows": set(d["windows"]),
                                          "team": d["team_id"], "running": {}, "last": None,
                                          "frozen": set()}
                     for d in deployments}
        self.releases = {}      # (eco, pkg) -> {key: text}
        self.yanked = set()     # (eco, pkg, key)
        self.advs = {}
        self.open = {}
        self.day = 0

    def released(self, eco, pkg, text):
        return key(eco, text) in self.releases.get((eco, pkg), {})

    def refresh(self, day):
        for d, dep in self.deps.items():
            for a, ad in self.advs.items():
                p = (ad["eco"], ad["package"])
                v = dep["running"].get(p)
                holds = v is not None and inside(ad["eco"], v, ad["ranges"])
                if holds and (d, a) not in self.open:
                    self.open[(d, a)] = day
                elif not holds and (d, a) in self.open:
                    del self.open[(d, a)]

    def exposures(self):
        out = []
        for (d, a), opened in sorted(self.open.items()):
            ad = self.advs[a]
            fb = opened + fix_offset(ad["severity"])
            out.append({"deployment_id": d, "advisory_id": a, "ecosystem": ad["eco"],
                        "package": ad["package"],
                        "version": self.deps[d]["running"][(ad["eco"], ad["package"])],
                        "via": [ad["package"]], "opened_day": opened, "fix_by": fb,
                        "exploited": ad["exploited"] is not None, "overdue": self.day > fb,
                        "accepted_until": None})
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

    def allowed_targets(self, d, eco, pkg, day):
        """Released, not yanked, newer than what d runs; [] if d may not be upgraded."""
        dep = self.deps[d]
        if day % 7 not in dep["windows"] or day in dep["frozen"] or (eco, pkg) not in dep["running"]:
            return []
        cur = key(eco, dep["running"][(eco, pkg)])
        return [t for k, t in self.releases.get((eco, pkg), {}).items()
                if k > cur and (eco, pkg, k) not in self.yanked]

    @staticmethod
    def slots_taken(upgrades):
        plain = sum(1 for u in upgrades if u["ecosystem"] == "plain")
        shared = {(u["ecosystem"], u["package"], key(u["ecosystem"], u["version"]))
                  for u in upgrades if u["ecosystem"] != "plain"}
        return plain + len(shared)

    def check_plan(self, day, slots, upgrades):
        seen = set()
        for u in upgrades:
            assert set(u) >= {"deployment_id", "ecosystem", "package", "version"}, u
            d, eco, pkg, v = u["deployment_id"], u["ecosystem"], u["package"], u["version"]
            assert d in self.deps and eco in ECOSYSTEMS, u
            assert parse(eco, v) is not None, f"{u}: not a version of {eco}"
            dep = self.deps[d]
            assert day % 7 in dep["windows"], f"{u} outside windows on day {day}"
            assert day not in dep["frozen"], f"{u}: {d} is frozen on day {day}"
            assert (eco, pkg) in dep["running"], f"{u}: {d} does not run {eco} {pkg}"
            assert self.released(eco, pkg, v), f"{u}: not released"
            assert (eco, pkg, key(eco, v)) not in self.yanked, f"{u}: yanked"
            assert key(eco, v) > key(eco, dep["running"][(eco, pkg)]), f"{u}: not newer"
            assert (d, eco, pkg) not in seen, f"two upgrades for {d} {eco} {pkg}"
            seen.add((d, eco, pkg))
        taken = self.slots_taken(upgrades)
        assert taken <= slots, f"{taken} slots taken > {slots}: {upgrades}"
        if taken < slots:
            for (d, a) in self.open:
                ad = self.advs[a]
                eco, pkg = ad["eco"], ad["package"]
                if (d, eco, pkg) in seen:
                    continue
                closing = [t for t in self.allowed_targets(d, eco, pkg, day)
                           if not inside(eco, t, ad["ranges"])]
                assert not closing, (f"plan takes {taken} < {slots} slots but upgrading {d} "
                                     f"{eco} {pkg} to {closing[0]} would close {a}")


def setup(http, deps=None):
    deps = deps or [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
        {"deployment_id": "d2", "team_id": "t1", "criticality": 5, "windows": [0, 3]},
        {"deployment_id": "d3", "team_id": "t1", "criticality": 1, "windows": list(range(7))},
        {"deployment_id": "d4", "team_id": "t1", "criticality": 2, "windows": list(range(7))}]
    assert do_reset(http, {"teams": [{"team_id": "t1", "token": "tt1"}], "deployments": deps,
                           "feed_token": FEED, "scanner_token": SCANNER,
                           "ops_token": OPS}).status_code == 204
    return Caller(http, FEED), Caller(http, SCANNER), Caller(http, OPS), Caller(http, "tt1"), Model(deps)


class Driver:
    def __init__(self, http, deps=None):
        self.feed, self.scanner, self.ops, self.team, self.m = setup(http, deps)

    def release(self, eco, pkg, v, day=0):
        r = self.feed.post("/releases", {"ecosystem": eco, "package": pkg, "version": v, "day": day})
        if self.m.released(eco, pkg, v):
            err(r, 409, "already_released")
        else:
            ok(r, 201)
            self.m.releases.setdefault((eco, pkg), {})[key(eco, v)] = v

    def advise(self, aid, eco, pkg, ranges, sev, day=0):
        rs = [{"introduced": a, "fixed": b} for a, b in ranges]
        ok(self.feed.post("/advisories", {"advisory_id": aid, "ecosystem": eco, "package": pkg,
                                          "ranges": rs, "severity": sev, "likelihood": 1,
                                          "day": day}), 201)
        self.m.advs[aid] = {"eco": eco, "package": pkg, "ranges": rs, "severity": sev,
                            "exploited": None}
        self.m.refresh(day)

    def scan(self, d, day, running):
        ok(self.scanner.post(f"/deployments/{d}/scans", {"day": day, "packages": [
            {"ecosystem": e, "package": p, "version": v} for (e, p), v in running.items()]}))
        self.m.deps[d]["running"] = dict(running)
        self.m.deps[d]["last"] = day
        self.m.refresh(day)

    def yank(self, eco, pkg, v, day):
        ok(self.feed.post("/yanks", {"ecosystem": eco, "package": pkg, "version": v, "day": day}))
        self.m.yanked.add((eco, pkg, key(eco, v)))

    def freeze(self, d, frm, until, day):
        ok(self.ops.post("/freezes", {"deployment_id": d, "from": frm, "until": until, "day": day}), 201)
        self.m.deps[d]["frozen"].update(range(frm, until + 1))

    def plan(self, day, slots):
        self.m.day = max(self.m.day, day)
        plan = ok(self.ops.post("/plans", {"day": day, "slots": slots}), 201)["plan"]
        assert plan["day"] == day and plan["slots"] == slots
        self.m.check_plan(day, slots, plan["upgrades"])
        return plan["upgrades"]


def test_shared_slot_for_one_version(http):
    t = Driver(http)
    for v in ("1.0", "2.0"):
        t.release("heron", "libz", v)
    t.release("crane", "libz", "1.0")
    t.release("crane", "libz", "2.0")
    t.advise("A1", "heron", "libz", [(None, "2.0")], 50)
    t.advise("A2", "crane", "libz", [(None, "2.0")], 50)
    for d in ("d1", "d2", "d3", "d4"):
        t.scan(d, 0, {("heron", "libz"): "1.0", ("crane", "libz"): "1.0"})
    ups = t.plan(0, 3)
    # one closing version per package: every upgrade fits in 2 of the 3 slots, so rule 4
    # requires all 8
    assert len(ups) == 8, ups
    assert Model.slots_taken(ups) == 2


def test_plain_upgrades_take_a_slot_each(http):
    t = Driver(http)
    t.release("plain", "libz", "1.0.0")
    t.release("plain", "libz", "2.0.0")
    t.advise("A1", "plain", "libz", [(None, "2.0.0")], 50)
    for d in ("d1", "d2", "d3", "d4"):
        t.scan(d, 0, {("plain", "libz"): "1.0.0"})
    ups = t.plan(0, 2)
    assert len(ups) == 2


def test_rule4_counts_slots_not_upgrades(http):
    """Two packages, each with exposures on all four deployments: 2 slots cover all 8."""
    t = Driver(http)
    for pkg in ("liba", "libb", "libc"):
        for v in ("1.0.0", "1.1.0", "1.2.0"):
            t.release("wren", pkg, v)
        t.advise(f"A-{pkg}", "wren", pkg, [(None, "1.1.0")], 60)
    for d in ("d1", "d2", "d3", "d4"):
        t.scan(d, 0, {("wren", p): "1.0.0" for p in ("liba", "libb", "libc")})
    ups = t.plan(0, 10)
    assert len(ups) == 12          # at most 6 (package, version) groups < 10 slots: all forced
    ups = t.plan(1, 1)             # day 1: d3, d4 only (others' windows)
    assert Model.slots_taken(ups) == 1


def test_yanked_release_never_planned_but_scannable(http):
    t = Driver(http)
    for v in ("1.0.0", "1.1.0", "1.2.0", "1.3.0"):
        t.release("wren", "libz", v)
    t.advise("A1", "wren", "libz", [(None, "1.1.0")], 80)
    t.scan("d3", 0, {("wren", "libz"): "1.0.0"})
    t.yank("wren", "libz", "1.1.0", 0)
    t.yank("wren", "libz", "1.2.0+build", 0)
    ups = t.plan(0, 5)
    assert [(u["deployment_id"], key("wren", u["version"])) for u in ups] == [("d3", key("wren", "1.3.0"))]
    t.yank("wren", "libz", "1.3.0", 1)
    assert t.plan(1, 5) == []      # nothing left to close with: a plan with no upgrades is fine
    t.scan("d3", 2, {("wren", "libz"): "1.2.0"})     # a yanked release may still be reported


def test_frozen_deployment_not_planned(http):
    t = Driver(http)
    t.release("crane", "libz", "1.0")
    t.release("crane", "libz", "1.1")
    t.advise("A1", "crane", "libz", [(None, "1.1")], 95)
    t.scan("d3", 0, {("crane", "libz"): "1.0"})
    t.scan("d4", 0, {("crane", "libz"): "1.0"})
    t.freeze("d3", 1, 2, 0)
    t.freeze("d3", 4, 4, 0)
    ok(t.team.post("/freezes", {"deployment_id": "d4", "from": 2, "until": 2, "day": 0}), 201)
    t.m.deps["d4"]["frozen"].add(2)
    want = {1: {"d4"}, 2: set(), 3: {"d3", "d4"}, 4: {"d4"}, 5: {"d3", "d4"}}
    for day, deps in want.items():
        assert {u["deployment_id"] for u in t.plan(day, 5)} == deps, day


@pytest.mark.parametrize("seed", range(3))
def test_random_month_four_ecosystems(http, seed):
    rng = random.Random(f"s2-{seed}")
    deps = [{"deployment_id": f"dep{i:02d}", "team_id": "t1", "criticality": rng.randint(1, 5),
             "windows": sorted(rng.sample(range(7), rng.randint(1, 3)))} for i in range(12)]
    t = Driver(http, deps)
    m = t.m
    vers = {"plain": ["1.0.0", "1.1.0", "1.9.0", "1.10.0", "2.0.0"],
            "wren": ["1.0.0-rc.1", "1.0.0", "1.1.0-alpha", "1.1.0-1", "1.1.0", "2.0.0"],
            "heron": ["1.0.dev1", "1.0a1", "1.0", "1.0.post1", "1.1", "1!0.1"],
            "crane": ["1.0~rc1", "1.0", "1.0-1", "1.0a", "1.0.1", "1:0.1"]}
    alt = {"heron": {"1.0": "1.0.0", "1.1": "1.1.0"}, "crane": {"1.0": "1.0-0", "1.0-1": "1.00-1"},
           "wren": {"1.0.0": "1.0.0+build.5"}}
    pkgs = [(e, n) for e in ECOSYSTEMS for n in ("liba", "libb")]
    for e, n in pkgs:
        for v in vers[e]:
            t.release(e, n, v)
    for d in deps:
        run = {}
        for e, n in rng.sample(pkgs, 4):
            v = rng.choice(vers[e][:4])
            run[(e, n)] = alt.get(e, {}).get(v, v) if rng.random() < 0.5 else v
        t.scan(d["deployment_id"], 0, run)
    n_adv = 0
    for day in range(0, 21):
        m.day = day
        for _ in range(rng.randint(0, 2)):
            n_adv += 1
            e, n = rng.choice(pkgs)
            lo, hi = sorted(rng.sample(vers[e], 2), key=lambda v: key(e, v))
            t.advise(f"ADV-{n_adv:03d}", e, n, [(rng.choice([None, lo]), rng.choice([hi, hi, None]))],
                     rng.randint(0, 100), day)
        if rng.random() < 0.3:
            e, n = rng.choice(pkgs)
            k, v = rng.choice(sorted(m.releases[(e, n)].items(), key=lambda kv: str(kv[1])))
            r = t.feed.post("/yanks", {"ecosystem": e, "package": n, "version": v, "day": day})
            if (e, n, k) in m.yanked:
                err(r, 409, "already_yanked")
            else:
                ok(r)
                m.yanked.add((e, n, k))
        if m.advs and rng.random() < 0.3:
            aid = rng.choice(sorted(m.advs))
            r = t.feed.post(f"/advisories/{aid}/exploited", {"day": day})
            if m.advs[aid]["exploited"] is None:
                ok(r)
                m.advs[aid]["exploited"] = day
            else:
                err(r, 409, "already_exploited")
        if rng.random() < 0.3:
            d = rng.choice(deps)["deployment_id"]
            frm = day + rng.randint(0, 3)
            t.freeze(d, frm, frm + rng.randint(0, 3), day)
        slots = rng.randint(0, 4)
        ups = t.plan(day, slots)
        done = {}
        for u in ups:
            if rng.random() < 0.85:
                done.setdefault(u["deployment_id"], {})[(u["ecosystem"], u["package"])] = u["version"]
        for d, changes in sorted(done.items()):
            t.scan(d, day, {**m.deps[d]["running"], **changes})
        m.refresh(day)
        listed, after = [], None
        while True:
            page = ok(t.ops.get("/exposures", params={"limit": 9, **({"after": after} if after else {})}))
            listed += page["exposures"]
            if not page["has_more"]:
                break
            after = f"{listed[-1]['deployment_id']}/{listed[-1]['advisory_id']}"
        assert listed == m.exposures(), f"day {day}"
        assert ok(t.ops.get("/summary")) == m.summary(), f"day {day}"
        for e in ECOSYSTEMS:
            got = ok(t.ops.get("/exposures", params={"ecosystem": e, "limit": 500}))["exposures"]
            assert got == [x for x in m.exposures() if x["ecosystem"] == e]
    for d in deps:
        rec = ok(t.ops.get(f"/deployments/{d['deployment_id']}"))["deployment"]
        run = m.deps[d["deployment_id"]]["running"]
        assert rec["packages"] == [{"ecosystem": e, "package": n, "version": run[(e, n)]}
                                   for e, n in sorted(run)]
