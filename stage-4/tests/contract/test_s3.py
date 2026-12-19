"""Stage 3: requirements, top-level packages (`via`), plans under the new rules 3 and 4, and
reading the past (`as_of`). Written from spec/stage-3.md only; vorder.py is the version oracle."""
import itertools
import random

import pytest

from cutil import FEED, OPS, SCANNER, Caller, do_reset, err, fleet_body, ok
from vorder import inside, key, parse


def fix_offset(sev):
    return 7 if sev >= 90 else 30 if sev >= 70 else 90 if sev >= 40 else 180


# ---- the reviewer's model of a stage-3 fleet ---------------------------------------------

class Model:
    def __init__(self, deployments):
        self.deps = {d["deployment_id"]: {"crit": d["criticality"], "windows": set(d["windows"]),
                                          "team": d["team_id"], "running": {}, "last": None,
                                          "frozen": set()} for d in deployments}
        self.rel = {}          # (eco, pkg) -> {key: (text, [(pkg, range)])}
        self.yanked = set()    # (eco, pkg, key)
        self.advs = {}
        self.open = {}         # (dep, adv) -> opened_day
        self.day = 0
        self.history = {}      # day -> snapshot

    # releases and requirements
    def release_of(self, eco, pkg, text):
        return self.rel[(eco, pkg)][key(eco, text)]

    def requires(self, eco, pkg, text):
        return self.release_of(eco, pkg, text)[1]

    def via(self, d, eco, pkg, running=None):
        running = running if running is not None else self.deps[d]["running"]
        mine = {p: v for (e, p), v in running.items() if e == eco}
        edges = {p: {q for q, _ in self.requires(eco, p, v) if q in mine and q != p} for p, v in mine.items()}
        required = set().union(*edges.values()) if edges else set()
        tops = sorted(p for p in mine if p not in required)
        out = []
        for t in tops:
            seen, stack = {t}, [t]
            while stack:
                for q in edges[stack.pop()]:
                    if q not in seen:
                        seen.add(q)
                        stack.append(q)
            if pkg in seen:
                out.append(t)
        return out

    def refresh(self, day):
        for d, dep in self.deps.items():
            for a, ad in self.advs.items():
                v = dep["running"].get((ad["eco"], ad["package"]))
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
                        "via": self.via(d, ad["eco"], ad["package"]),
                        "opened_day": opened, "fix_by": fb,
                        "exploited": ad["exploited"] is not None and ad["exploited"] <= self.day,
                        "overdue": self.day > fb, "accepted_until": None})
        return out

    def summary(self):
        ex = self.exposures()
        risk = 0
        for e in ex:
            ad = self.advs[e["advisory_id"]]
            w = self.deps[e["deployment_id"]]["crit"] * ad["severity"]
            w *= 10 if e["exploited"] else 1
            w *= 5 if e["overdue"] else 1
            risk += w
        return {"day": self.day, "open_exposures": len(ex), "overdue": sum(e["overdue"] for e in ex),
                "exploited_open": sum(e["exploited"] for e in ex), "risk": risk}

    def record(self, d):
        dep = self.deps[d]
        return {"deployment_id": d, "team_id": dep["team"], "criticality": dep["crit"],
                "windows": sorted(dep["windows"]),
                "packages": [{"ecosystem": e, "package": p, "version": dep["running"][(e, p)]}
                             for e, p in sorted(dep["running"])],
                "last_scan_day": dep["last"]}

    def snapshot(self, day):
        self.day = day
        self.history[day] = {"exposures": self.exposures(), "summary": self.summary(),
                             "deps": {d: self.record(d) for d in self.deps}}

    # plan rules
    @staticmethod
    def slots_taken(ups):
        plain = sum(1 for u in ups if u["ecosystem"] == "plain")
        shared = {(u["ecosystem"], u["package"], key(u["ecosystem"], u["version"]))
                  for u in ups if u["ecosystem"] != "plain"}
        return plain + len(shared)

    def rule3_ok(self, d, upgrades):
        """upgrades: {(eco, pkg): text} for one deployment, carried out together."""
        post = {**self.deps[d]["running"], **upgrades}
        for (e, p), v in upgrades.items():
            for q, rng in self.requires(e, p, v):
                if (e, q) not in post or not inside(e, post[(e, q)], [rng]):
                    return False
        for (e, r), v in post.items():
            for q, rng in self.requires(e, r, v):
                if (e, q) in upgrades and not inside(e, post[(e, q)], [rng]):
                    return False
        return True

    def allowed_day(self, d, day):
        dep = self.deps[d]
        return day % 7 in dep["windows"] and day not in dep["frozen"]

    def targets(self, d, e, p):
        cur = key(e, self.deps[d]["running"][(e, p)])
        return [t for k, (t, _) in self.rel.get((e, p), {}).items()
                if k > cur and (e, p, k) not in self.yanked]

    def check_plan(self, day, slots, ups):
        by_dep = {}
        for u in ups:
            d, e, p, v = u["deployment_id"], u["ecosystem"], u["package"], u["version"]
            assert parse(e, v) is not None, u
            assert self.allowed_day(d, day), f"{u}: outside windows or frozen on {day}"
            assert (e, p) in self.deps[d]["running"], f"{u}: not run"
            assert key(e, v) in self.rel.get((e, p), {}), f"{u}: not released"
            assert (e, p, key(e, v)) not in self.yanked, f"{u}: yanked"
            assert key(e, v) > key(e, self.deps[d]["running"][(e, p)]), f"{u}: not newer"
            assert (e, p) not in by_dep.setdefault(d, {}), f"{u}: twice"
            by_dep[d][(e, p)] = v
        taken = self.slots_taken(ups)
        assert taken <= slots, f"{taken} slots > {slots}"
        for d, mine in by_dep.items():
            assert self.rule3_ok(d, mine), f"rule 3 broken on {d}: {mine}"
        if taken >= slots:
            return
        # rule 4: no set of upgrades of one deployment, allowed together, would close an exposure
        for d in self.deps:
            if not self.allowed_day(d, day):
                continue
            exposed = {(self.advs[a]["eco"], self.advs[a]["package"]): a for (dd, a) in self.open if dd == d}
            if not exposed:
                continue
            have = by_dep.get(d, {})
            # requirements stay inside an ecosystem, so a smallest closing set does too
            for eco_ in sorted({e for e, _ in exposed}):
                free = [pk for pk in sorted(self.deps[d]["running"]) if pk not in have and pk[0] == eco_]
                self._rule4_one(d, day, slots, ups, have, free, taken)

    def _rule4_one(self, d, day, slots, ups, have, free, taken):
            options = [[None] + self.targets(d, *pk) for pk in free]
            for combo in itertools.product(*options):
                add = {pk: v for pk, v in zip(free, combo) if v is not None}
                if not add:
                    continue
                closes = [a for (dd, a) in self.open if dd == d
                          and (self.advs[a]["eco"], self.advs[a]["package"]) in add
                          and not inside(self.advs[a]["eco"], add[(self.advs[a]["eco"], self.advs[a]["package"])],
                                         self.advs[a]["ranges"])]
                if not closes:
                    continue
                extra = [{"deployment_id": d, "ecosystem": e, "package": p, "version": v} for (e, p), v in add.items()]
                if self.slots_taken(ups + extra) > slots:
                    continue
                if self.rule3_ok(d, {**have, **add}):
                    raise AssertionError(f"plan takes {taken} < {slots} slots, but adding {add} on {d} "
                                         f"is allowed by rule 3 and would close {closes}")


class Driver:
    def __init__(self, http, deps=None):
        deps = deps or [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": list(range(7))},
                        {"deployment_id": "d2", "team_id": "t2", "criticality": 2, "windows": [0]}]
        teams = sorted({d["team_id"] for d in deps})
        body = {"teams": [{"team_id": t, "token": f"tok-{t}"} for t in teams], "deployments": deps,
                "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}
        assert do_reset(http, body).status_code == 204
        self.http = http
        self.feed, self.scanner, self.ops = Caller(http, FEED), Caller(http, SCANNER), Caller(http, OPS)
        self.m = Model(deps)

    def release(self, e, p, v, requires=(), day=0):
        reqs = [{"package": q, "range": {"introduced": lo, "fixed": hi}} for q, lo, hi in requires]
        got = ok(self.feed.post("/releases", {"ecosystem": e, "package": p, "version": v, "day": day,
                                              "requires": reqs}), 201)
        assert got == {"release": {"ecosystem": e, "package": p, "version": v, "day": day, "requires": reqs}}
        self.m.rel.setdefault((e, p), {})[key(e, v)] = (v, [(r["package"], r["range"]) for r in reqs])

    def advise(self, aid, e, p, lo, hi, sev=80, day=0):
        rs = [{"introduced": lo, "fixed": hi}]
        ok(self.feed.post("/advisories", {"advisory_id": aid, "ecosystem": e, "package": p, "ranges": rs,
                                          "severity": sev, "likelihood": 1, "day": day}), 201)
        self.m.advs[aid] = {"eco": e, "package": p, "ranges": rs, "severity": sev, "exploited": None}
        self.m.refresh(day)

    def scan(self, d, day, running):
        ok(self.scanner.post(f"/deployments/{d}/scans", {"day": day, "packages": [
            {"ecosystem": e, "package": p, "version": v} for (e, p), v in sorted(running.items())]}))
        self.m.deps[d]["running"] = dict(running)
        self.m.deps[d]["last"] = day
        self.m.refresh(day)

    def plan(self, day, slots):
        self.m.day = max(self.m.day, day)
        ups = ok(self.ops.post("/plans", {"day": day, "slots": slots}), 201)["plan"]["upgrades"]
        self.m.check_plan(day, slots, ups)
        return ups

    def exposures(self, **params):
        return ok(self.ops.get("/exposures", params={"limit": 500, **params}))["exposures"]


# ---- requires: validation and records ----------------------------------------------------

def test_release_without_requires_shows_empty_list(svc):
    got = ok(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}), 201)
    assert got["release"]["requires"] == []


def test_requires_kept_as_given(svc):
    reqs = [{"package": "libz", "range": {"introduced": "1.2", "fixed": "2.0.0"}},
            {"package": "never-released", "range": {"introduced": None, "fixed": None}}]
    got = ok(svc.feed.post("/releases", {"ecosystem": "heron", "package": "app", "version": "2.1",
                                         "day": 0, "requires": reqs}), 201)
    assert got["release"]["requires"] == reqs
    ten = [{"package": f"p{i}", "range": {"introduced": None, "fixed": "9.0.0"}} for i in range(10)]
    ok(svc.feed.post("/releases", {"package": "app", "version": "1.0.0", "day": 0, "requires": ten}), 201)


@pytest.mark.parametrize("requires", [
    None, "libz", {"package": "libz"},
    [{"package": "x", "range": {"introduced": None, "fixed": None}}] * 1 + [
        {"package": f"p{i}", "range": {"introduced": None, "fixed": None}} for i in range(10)],
    [{"package": "app", "range": {"introduced": None, "fixed": None}}],                 # own package
    [{"package": "libz", "range": {"introduced": None, "fixed": None}}] * 2,             # twice
    [{"package": "libz"}],
    [{"range": {"introduced": None, "fixed": None}}],
    [{"package": "libz", "range": {"introduced": None, "fixed": None}, "x": 1}],
    [{"package": "libz", "range": {"introduced": None}}],
    [{"package": "libz", "range": {"introduced": None, "fixed": None, "x": 1}}],
    [{"package": "libz", "range": {"introduced": "2.0.0", "fixed": "1.0.0"}}],
    [{"package": "libz", "range": {"introduced": "1.0.0", "fixed": "1.0.0"}}],
    [{"package": "libz", "range": {"introduced": "1.0", "fixed": None}}],                # not plain
    [{"package": "LIBZ", "range": {"introduced": None, "fixed": None}}],
    [{"package": "libz", "range": None}],
    ["libz"],
])
def test_bad_requires(svc, requires):
    err(svc.feed.post("/releases", {"package": "app", "version": "1.0.0", "day": 0, "requires": requires}),
        422, "validation_failed")
    ok(svc.feed.post("/releases", {"package": "app", "version": "1.0.0", "day": 0}), 201)   # nothing kept


def test_requires_range_in_release_ecosystem(svc):
    ok(svc.feed.post("/releases", {"ecosystem": "crane", "package": "app", "version": "1.0-1", "day": 0,
                                   "requires": [{"package": "libz", "range": {"introduced": "1.0~rc1", "fixed": "1:0"}}]}), 201)
    err(svc.feed.post("/releases", {"ecosystem": "crane", "package": "app", "version": "1.0-2", "day": 0,
                                    "requires": [{"package": "libz", "range": {"introduced": "1.0", "fixed": "1.0-0"}}]}),
        422, "validation_failed")                      # 1.0 and 1.0-0 are the same version


def test_same_version_other_text_still_already_released_with_requires(svc):
    ok(svc.feed.post("/releases", {"ecosystem": "heron", "package": "app", "version": "2.0", "day": 0}), 201)
    err(svc.feed.post("/releases", {"ecosystem": "heron", "package": "app", "version": "2.0.0", "day": 0,
                                    "requires": [{"package": "x", "range": {"introduced": None, "fixed": None}}]}),
        409, "already_released")


# ---- via ---------------------------------------------------------------------------------

def test_via_chain_diamond_and_self(http):
    t = Driver(http)
    W = "wren"
    t.release(W, "libz", "1.0.0")
    t.release(W, "mid", "1.0.0", [("libz", None, None)])
    t.release(W, "api", "1.0.0", [("mid", None, None)])
    t.release(W, "worker", "1.0.0", [("libz", "0.1.0", "2.0.0"), ("absent", None, None)])
    t.release(W, "solo", "1.0.0")
    for p in ("libz", "mid", "api", "worker", "solo"):
        t.advise(f"A-{p}", W, p, None, None)
    t.scan("d1", 0, {(W, p): "1.0.0" for p in ("libz", "mid", "api", "worker", "solo")})
    got = {e["package"]: e["via"] for e in t.exposures()}
    assert got == {"libz": ["api", "worker"], "mid": ["api"], "api": ["api"], "worker": ["worker"],
                   "solo": ["solo"]}
    assert t.exposures() == t.m.exposures()


def test_via_cycle_and_other_ecosystem(http):
    t = Driver(http)
    t.release("wren", "a", "1.0.0", [("b", None, None)])
    t.release("wren", "b", "1.0.0", [("a", None, None)])
    t.release("wren", "c", "1.0.0", [("d", None, None)])
    t.release("wren", "d", "1.0.0")
    t.release("crane", "c", "1", [("d", None, None)])       # same names, another ecosystem
    t.release("crane", "d", "1")
    t.advise("Aw", "wren", "a", None, None)
    t.advise("Dw", "wren", "d", None, None)
    t.advise("Dc", "crane", "d", None, None)
    t.scan("d1", 0, {("wren", "a"): "1.0.0", ("wren", "b"): "1.0.0", ("wren", "c"): "1.0.0",
                     ("wren", "d"): "1.0.0", ("crane", "d"): "1"})
    got = {(e["ecosystem"], e["package"]): e["via"] for e in t.exposures()}
    assert got == {("wren", "a"): [], ("wren", "d"): ["c"], ("crane", "d"): ["d"]}
    assert t.exposures() == t.m.exposures()


def test_via_changes_without_reopening(http):
    t = Driver(http)
    t.release("plain", "libz", "1.0.0")
    t.release("plain", "api", "1.0.0", [("libz", None, None)])
    t.advise("A1", "plain", "libz", None, "9.0.0", sev=50, day=0)
    t.scan("d1", 1, {("plain", "libz"): "1.0.0"})
    (e,) = t.exposures()
    assert (e["via"], e["opened_day"]) == (["libz"], 1)
    t.scan("d1", 2, {("plain", "libz"): "1.0.0", ("plain", "api"): "1.0.0"})
    (e,) = t.exposures()
    assert (e["via"], e["opened_day"], e["fix_by"]) == (["api"], 1, 91)


# ---- plans: rule 3 with requirements and the new rule 4 ------------------------------------

def _spec_example(http, slots):
    """The spec's example, in plain so each upgrade takes a slot."""
    t = Driver(http)
    P = "plain"
    t.release(P, "libz", "1.0.0")
    t.release(P, "libz", "1.1.0")
    t.release(P, "libz", "2.0.0")
    for c in ("api", "worker"):
        t.release(P, c, "1.0.0", [("libz", None, "1.1.0")])
    t.release(P, "api", "2.0.0", [("libz", "1.1.0", None)])
    t.release(P, "worker", "2.0.0", [("libz", "1.1.0", "2.0.0")])
    t.advise("A1", P, "libz", None, "1.1.0", sev=95)
    t.scan("d1", 0, {(P, "libz"): "1.0.0", (P, "api"): "1.0.0", (P, "worker"): "1.0.0"})
    return t, t.plan(0, slots)


def test_spec_example_three_slots(http):
    t, ups = _spec_example(http, 3)
    assert sorted((u["package"], u["version"]) for u in ups) == [
        ("api", "2.0.0"), ("libz", "1.1.0"), ("worker", "2.0.0")]


def test_spec_example_two_slots(http):
    t, ups = _spec_example(http, 2)     # check_plan enforces rule 3; no set fits in 2 slots
    assert all(u["package"] != "libz" for u in ups)


def test_spec_example_four_slots_never_libz_2(http):
    t, ups = _spec_example(http, 4)
    assert ("libz", "2.0.0") not in [(u["package"], u["version"]) for u in ups]


def test_upgrade_needing_a_package_not_run_is_not_allowed(http):
    t = Driver(http)
    t.release("plain", "app", "1.0.0")
    t.release("plain", "app", "2.0.0", [("runtime", None, None)])
    t.advise("A1", "plain", "app", None, "2.0.0")
    t.scan("d1", 0, {("plain", "app"): "1.0.0"})
    assert t.plan(0, 3) == []


def test_requirements_among_unupgraded_packages_are_not_checked(http):
    """d1 already breaks a requirement between a and b; upgrading c alone is still allowed."""
    t = Driver(http)
    t.release("plain", "a", "1.0.0", [("b", "5.0.0", None)])
    t.release("plain", "b", "1.0.0")
    t.release("plain", "c", "1.0.0")
    t.release("plain", "c", "1.1.0")
    t.advise("A1", "plain", "c", None, "1.1.0")
    t.scan("d1", 0, {("plain", "a"): "1.0.0", ("plain", "b"): "1.0.0", ("plain", "c"): "1.0.0"})
    assert [(u["package"], u["version"]) for u in t.plan(0, 1)] == [("c", "1.1.0")]


@pytest.mark.parametrize("seed", range(3))
def test_random_month_with_requirements_and_history(http, seed):
    rng = random.Random(f"s3-{seed}")
    deps = [{"deployment_id": f"dep{i:02d}", "team_id": f"t{i % 2}", "criticality": rng.randint(1, 5),
             "windows": sorted(rng.sample(range(7), rng.randint(2, 4)))} for i in range(8)]
    t = Driver(http, deps)
    m = t.m
    eco = {"plain": ["1.0.0", "1.1.0", "1.2.0", "2.0.0"], "wren": ["1.0.0-rc.1", "1.0.0", "1.1.0", "2.0.0"]}
    names = ["app", "api", "lib", "base"]
    for e, vs in eco.items():
        for i, p in enumerate(names):
            for v in vs:
                reqs = []
                for q in names[i + 1:]:
                    if rng.random() < 0.5:
                        lo, hi = sorted(rng.sample(vs, 2), key=lambda x: key(e, x))
                        reqs.append((q, rng.choice([None, lo]), rng.choice([hi, None])))
                t.release(e, p, v, reqs)
    for d in deps:
        run = {(e, p): rng.choice(eco[e][:2]) for e in eco for p in rng.sample(names, rng.randint(2, 4))}
        t.scan(d["deployment_id"], 0, run)
    n = 0
    for day in range(0, 16):
        for _ in range(rng.randint(0, 2)):
            n += 1
            e = rng.choice(list(eco))
            p = rng.choice(names)
            lo, hi = sorted(rng.sample(eco[e], 2), key=lambda x: key(e, x))
            t.advise(f"ADV{n:03d}", e, p, rng.choice([None, lo]), hi, sev=rng.randint(0, 100), day=day)
        if m.advs and rng.random() < 0.3:
            aid = rng.choice(sorted(m.advs))
            r = t.feed.post(f"/advisories/{aid}/exploited", {"day": day})
            if m.advs[aid]["exploited"] is None:
                ok(r)
                m.advs[aid]["exploited"] = day
            else:
                err(r, 409, "already_exploited")
        if rng.random() < 0.25:
            d = rng.choice(deps)["deployment_id"]
            c = rng.randint(1, 5)
            ok(t.ops.post(f"/deployments/{d}/changes", {"day": day, "criticality": c}))
            m.deps[d]["crit"] = c
        if rng.random() < 0.2:
            e = rng.choice(list(eco))
            p = rng.choice(names)
            v = rng.choice(eco[e][2:])
            r = t.feed.post("/yanks", {"ecosystem": e, "package": p, "version": v, "day": day})
            if (e, p, key(e, v)) in m.yanked:
                err(r, 409, "already_yanked")
            else:
                ok(r)
                m.yanked.add((e, p, key(e, v)))
        ups = t.plan(day, rng.randint(0, 4))
        per = {}
        for u in ups:
            per.setdefault(u["deployment_id"], {})[(u["ecosystem"], u["package"])] = u["version"]
        for d, ch in sorted(per.items()):
            if rng.random() < 0.85:                       # a deployment's upgrades go together
                t.scan(d, day, {**m.deps[d]["running"], **ch})
        m.refresh(day)
        m.snapshot(day)
        assert t.exposures() == m.history[day]["exposures"], day
        assert ok(t.ops.get("/summary")) == m.history[day]["summary"], day
    last = max(m.history)
    for day, snap in sorted(m.history.items()):
        got, after = [], None
        while True:
            page = ok(t.ops.get("/exposures", params={"as_of": day, "limit": 7, **({"after": after} if after else {})}))
            got += page["exposures"]
            if not page["has_more"]:
                break
            after = f"{got[-1]['deployment_id']}/{got[-1]['advisory_id']}"
        assert got == snap["exposures"], f"as_of {day}"
        assert ok(t.ops.get("/summary", params={"as_of": day})) == snap["summary"], f"as_of {day}"
        for d, rec in snap["deps"].items():
            got_d = ok(t.ops.get(f"/deployments/{d}", params={"as_of": day}))["deployment"]
            assert {**got_d, "windows": sorted(got_d["windows"])} == rec, (d, day)
        for e in eco:
            assert ok(t.ops.get("/exposures", params={"as_of": day, "ecosystem": e, "limit": 500}))["exposures"] == \
                [x for x in snap["exposures"] if x["ecosystem"] == e]
        team = Caller(http, "tok-t1")
        assert ok(team.get("/exposures", params={"as_of": day, "limit": 500}))["exposures"] == \
            [x for x in snap["exposures"] if m.deps[x["deployment_id"]]["team"] == "t1"]
    err(t.ops.get("/summary", params={"as_of": last + 1}), 422, "validation_failed")


# ---- as_of: validation and simple semantics ----------------------------------------------

@pytest.mark.parametrize("value", ["-1", "+1", " 1", "1 ", "1.0", "x", "", "99", "0x1", "１"])
def test_bad_as_of(svc, value):
    ok(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 5}), 201)
    for path in ("/exposures", "/summary", "/deployments/d1"):
        err(svc.ops.get(path, params={"as_of": value}), 422, "validation_failed")


def test_as_of_repeated_and_bounds(svc):
    ok(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 5}), 201)
    err(svc.ops.get("/summary?as_of=1&as_of=2"), 422, "validation_failed")
    assert ok(svc.ops.get("/summary", params={"as_of": 0}))["day"] == 0
    assert ok(svc.ops.get("/summary", params={"as_of": 5}))["day"] == 5
    err(svc.ops.get("/summary", params={"as_of": 6}), 422, "validation_failed")
    err(svc.ops.get("/deployments/zz", params={"as_of": 99}), 404, "not_found")      # path first
    err(svc.t2.get("/deployments/d1", params={"as_of": 1}), 404, "not_found")
    err(svc.feed.get("/summary", params={"as_of": 1}), 403, "forbidden")


def test_as_of_deployment_record(svc):
    for v in ("1.0.0", "1.1.0"):
        ok(svc.feed.post("/releases", {"package": "libz", "version": v, "day": 0}), 201)
    ok(svc.ops.post("/deployments/d1/changes", {"day": 2, "criticality": 5, "windows": [4]}))
    ok(svc.scanner.post("/deployments/d1/scans", {"day": 3, "packages": [{"package": "libz", "version": "1.0.0"}]}))
    ok(svc.scanner.post("/deployments/d1/scans", {"day": 6, "packages": [{"package": "libz", "version": "1.1.0"}]}))
    rec = lambda d: ok(svc.t1.get("/deployments/d1", params={"as_of": d}))["deployment"]
    assert (rec(1)["criticality"], rec(1)["windows"], rec(1)["packages"], rec(1)["last_scan_day"]) == (3, [0], [], None)
    assert (rec(2)["criticality"], rec(2)["windows"], rec(2)["last_scan_day"]) == (5, [4], None)
    assert (rec(4)["packages"][0]["version"], rec(4)["last_scan_day"]) == ("1.0.0", 3)
    assert (rec(6)["packages"][0]["version"], rec(6)["last_scan_day"]) == ("1.1.0", 6)
    assert rec(6) == ok(svc.t1.get("/deployments/d1"))["deployment"]


def test_as_of_exposure_flags_and_summary_weights(svc):
    ok(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}), 201)
    ok(svc.scanner.post("/deployments/d1/scans", {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}))
    ok(svc.feed.post("/advisories", {"advisory_id": "A1", "package": "libz", "ranges": [{"introduced": None, "fixed": None}],
                                     "severity": 95, "likelihood": 1, "day": 1}), 201)    # fix_by 8
    ok(svc.feed.post("/advisories/A1/exploited", {"day": 4}))
    ok(svc.ops.post("/deployments/d1/changes", {"day": 6, "criticality": 1}))
    ok(svc.feed.post("/releases", {"package": "other", "version": "1.0.0", "day": 10}), 201)
    ex = lambda d: ok(svc.ops.get("/exposures", params={"as_of": d}))["exposures"]
    s = lambda d: ok(svc.ops.get("/summary", params={"as_of": d}))
    assert ex(0) == [] and s(0) == {"day": 0, "open_exposures": 0, "overdue": 0, "exploited_open": 0, "risk": 0}
    assert [(e["exploited"], e["overdue"]) for e in ex(3)] == [(False, False)]
    assert s(3) == {"day": 3, "open_exposures": 1, "overdue": 0, "exploited_open": 0, "risk": 3 * 95}
    assert s(4)["risk"] == 3 * 95 * 10 and s(4)["exploited_open"] == 1
    assert s(6)["risk"] == 1 * 95 * 10                       # criticality as of day 6
    assert s(9)["risk"] == 1 * 95 * 10 * 5 and s(9)["overdue"] == 1
    assert [(e["exploited"], e["overdue"]) for e in ex(8)] == [(True, False)]
    assert [(e["exploited"], e["overdue"]) for e in ex(9)] == [(True, True)]


# ---- rule 4 under pressure: ten interlinked packages, only 4- and 3-upgrade sets close ---

def _locked_chains(http):
    """One deployment, ten plain packages. Chain p0<-p1<-p2<-p3 (each 1.x requires the one
    below at <2.0.0, each 2.0.0 at >=2.0.0) with p4..p6 requiring p3 anywhere in [1, 3); chain
    q0<-q1<-q2 the same. A1 covers p0 below 2.0.0, B1 covers q0 below 2.0.0. Every 1.5.0 needs a
    package the deployment does not run, so rule 3 never allows it: the only closing sets are
    all four p's to 2.0.0 and all three q's to 2.0.0."""
    t = Driver(http, [{"deployment_id": "d1", "team_id": "t1", "criticality": 5,
                       "windows": list(range(7))}])
    P = "plain"
    for chain in (["p0", "p1", "p2", "p3"], ["q0", "q1", "q2"]):
        for i, name in enumerate(chain):
            below = [(chain[i - 1], "1.0.0", "2.0.0")] if i else []
            above = [(chain[i - 1], "2.0.0", None)] if i else []
            t.release(P, name, "1.0.0", below)
            t.release(P, name, "1.5.0", below + [("ghost", None, None)])
            t.release(P, name, "2.0.0", above)
    for i, name in enumerate(["p4", "p5", "p6"]):
        t.release(P, name, "1.0.0", [("p3", "1.0.0", "3.0.0")] + ([("p4", None, None)] if i else []))
    t.advise("A1", P, "p0", None, "2.0.0", sev=90)
    t.advise("B1", P, "q0", None, "2.0.0", sev=40)
    t.scan("d1", 0, {(P, n): "1.0.0" for n in ["p0", "p1", "p2", "p3", "p4", "p5", "p6", "q0", "q1", "q2"]})
    return t


@pytest.mark.parametrize("slots,closable", [(2, set()), (3, {"q"}), (4, {"p", "q"}), (7, {"p", "q"}), (20, {"p", "q"})])
def test_rule4_ten_interlinked_packages(http, slots, closable):
    t = _locked_chains(http)
    ups = t.plan(0, slots)            # check_plan: rule 3 per deployment, rule 4 by brute force
    moved = {u["package"] for u in ups}
    chains = {"p": {"p0", "p1", "p2", "p3"}, "q": {"q0", "q1", "q2"}}
    for name, members in chains.items():
        assert not (moved & members) or members <= moved, f"{name}: partial chain {moved}"
    assert all(u["version"] == "2.0.0" for u in ups)
    if slots >= 7:
        assert moved == chains["p"] | chains["q"]
    elif slots >= 4:
        assert moved in (chains["p"], chains["q"]), moved
    elif slots == 3:
        assert moved == chains["q"]
    else:
        assert ups == []


def test_rule4_one_tangle_of_ten(http):
    """One tangle of ten packages (more than any 8-package full-search threshold): p0<-p1<-p2<-p3
    locked as above, and p4..p9 each requiring p3 in [1, 3) and the previous one in any version,
    each with three newer releases that rule 3 allows but that close nothing. Only {p0..p3 to
    2.0.0} closes A1. Rule 4 (checked by brute force in check_plan): a plan that leaves a slot
    unused must contain that set whenever it fits; decoy moves may fill slots instead."""
    t = Driver(http, [{"deployment_id": "d1", "team_id": "t1", "criticality": 5,
                       "windows": list(range(7))}])
    P = "plain"
    chain = ["p0", "p1", "p2", "p3"]
    for i, name in enumerate(chain):
        below = [(chain[i - 1], "1.0.0", "2.0.0")] if i else []
        above = [(chain[i - 1], "2.0.0", None)] if i else []
        t.release(P, name, "1.0.0", below)
        t.release(P, name, "1.5.0", below + [("ghost", None, None)])
        t.release(P, name, "2.0.0", above)
    rest = ["p4", "p5", "p6", "p7", "p8", "p9"]
    for i, name in enumerate(rest):
        needs = [("p3", "1.0.0", "3.0.0")] + ([(rest[i - 1], None, None)] if i else [])
        for v in ("1.0.0", "1.1.0", "1.2.0", "1.3.0"):
            t.release(P, name, v, needs)
    t.advise("A1", P, "p0", None, "2.0.0", sev=95)
    t.scan("d1", 0, {(P, n): "1.0.0" for n in chain + rest})
    for day, slots in ((0, 4), (1, 6), (2, 10)):
        ups = t.plan(day, slots)            # brute-force rule 4 inside check_plan
        moved = {u["package"] for u in ups}
        assert set(chain) <= moved or not (set(chain) & moved), moved
        if not set(chain) <= moved:
            assert Model.slots_taken(ups) == slots, f"slots {slots}: short plan without the closing set"
