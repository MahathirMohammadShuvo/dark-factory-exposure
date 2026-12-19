"""Stage 4: amendments, withdrawals, late exploits, late scans, `known`, acceptances.
Written from spec/stage-4.md (and D34-D42) only. A bitemporal model of the fleet checks every
day read under every `known`."""
import random
import uuid

import pytest

from cutil import FEED, OPS, SCANNER, Caller, do_reset, err, fleet_body, ok
from vorder import inside, key


def band(sev):
    return 7 if sev >= 90 else 30 if sev >= 70 else 90 if sev >= 40 else 180


# ---- the reviewer's bitemporal model ------------------------------------------------------

class Model4:
    """Every accepted state request as an event with (day, seq, record day)."""

    def __init__(self, deployments):
        self.dep_info = {d["deployment_id"]: d for d in deployments}
        self.events = []        # dicts: kind, day, seq, rday, ...
        self.flags = {}         # adv -> (exploited_day, rday)
        self.accepts = []       # (dep, adv, from, until)
        self.crit_changes = {d["deployment_id"]: [(-1, d["criticality"])] for d in deployments}
        self.highest = 0
        self.seq = 0

    def add(self, kind, day, **data):
        self.seq += 1
        rday = max(self.highest, day)
        self.events.append({"kind": kind, "day": day, "seq": self.seq, "rday": rday, **data})
        self.highest = rday

    def crit(self, d, day, known):
        best = None
        for when, c in self.crit_changes[d]:
            if when <= day and (known is None or when <= known):
                best = c
        return best

    def timeline(self, day_read, known):
        evs = sorted((e for e in self.events if (known is None or e["rday"] <= known) and e["day"] <= day_read),
                     key=lambda e: (e["day"], e["seq"]))
        running = {d: {} for d in self.dep_info}
        last_scan = {d: None for d in self.dep_info}
        advs = {}               # adv -> {pkg, ranges, sev, withdrawn}
        runs = {}               # (d, a) -> opened day
        for e in evs:
            if e["kind"] == "scan":
                running[e["dep"]] = dict(e["packages"])
                last_scan[e["dep"]] = e["day"] if last_scan[e["dep"]] is None else max(last_scan[e["dep"]], e["day"])
            elif e["kind"] == "publish":
                advs[e["adv"]] = {"pkg": e["pkg"], "ranges": e["ranges"], "sev": e["sev"], "withdrawn": False}
            elif e["kind"] == "amend":
                if "ranges" in e:
                    advs[e["adv"]]["ranges"] = e["ranges"]
                if "sev" in e:
                    advs[e["adv"]]["sev"] = e["sev"]
            elif e["kind"] == "withdraw":
                advs[e["adv"]]["withdrawn"] = True
            for d in self.dep_info:
                for a, st in advs.items():
                    v = running[d].get(st["pkg"])
                    holds = (not st["withdrawn"]) and v is not None and inside("plain", v, st["ranges"])
                    if holds and (d, a) not in runs:
                        runs[(d, a)] = e["day"]
                    elif not holds and (d, a) in runs:
                        del runs[(d, a)]
        return running, last_scan, advs, runs

    def accepted_until(self, d, a, day_read, known):
        best = None
        for dd, aa, frm, until in self.accepts:
            if dd == d and aa == a and frm <= day_read <= until and (known is None or frm <= known):
                best = until if best is None else max(best, until)
        return best

    def view(self, day_read=None, known=None):
        day_read = self.highest if day_read is None else day_read
        running, _, advs, runs = self.timeline(day_read, known)
        out = []
        for (d, a), opened in sorted(runs.items()):
            st = advs[a]
            fb = opened + band(st["sev"])
            flag = self.flags.get(a)
            exploited = flag is not None and (known is None or flag[1] <= known) and flag[0] <= day_read
            acc = self.accepted_until(d, a, day_read, known)
            out.append({"deployment_id": d, "advisory_id": a, "ecosystem": "plain", "package": st["pkg"],
                        "version": running[d][st["pkg"]], "via": [st["pkg"]], "opened_day": opened,
                        "fix_by": fb, "exploited": exploited, "overdue": day_read > fb and acc is None,
                        "accepted_until": acc})
        return out

    def summary(self, day_read=None, known=None):
        day_read = self.highest if day_read is None else day_read
        ex = self.view(day_read, known)
        _, _, advs, _ = self.timeline(day_read, known)
        risk = 0
        for e in ex:
            if e["accepted_until"] is not None:
                continue
            w = self.crit(e["deployment_id"], day_read, known) * advs[e["advisory_id"]]["sev"]
            w *= 10 if e["exploited"] else 1
            w *= 5 if e["overdue"] else 1
            risk += w
        return {"day": day_read, "open_exposures": len(ex), "overdue": sum(e["overdue"] for e in ex),
                "exploited_open": sum(e["exploited"] for e in ex), "risk": risk}

    def record(self, d, day_read=None):
        day_read = self.highest if day_read is None else day_read
        running, last_scan, _, _ = self.timeline(day_read, None)
        info = self.dep_info[d]
        return {"deployment_id": d, "team_id": info["team_id"], "criticality": self.crit(d, day_read, None),
                "windows": sorted(info["windows"]),
                "packages": [{"ecosystem": "plain", "package": p, "version": v} for p, v in sorted(running[d].items())],
                "last_scan_day": last_scan[d]}


class Driver4:
    def __init__(self, http, deps=None):
        deps = deps or [{"deployment_id": f"d{i}", "team_id": f"t{i % 2 + 1}", "criticality": 1 + i % 5,
                         "windows": list(range(7))} for i in range(1, 4)]
        self.deps = deps
        teams = sorted({d["team_id"] for d in deps})
        assert do_reset(http, {"teams": [{"team_id": t, "token": f"tok-{t}"} for t in teams], "deployments": deps,
                               "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}).status_code == 204
        self.http = http
        self.feed, self.scanner, self.ops = Caller(http, FEED), Caller(http, SCANNER), Caller(http, OPS)
        self.m = Model4(deps)
        self.released = set()

    def release(self, p, v, day=0):
        ok(self.feed.post("/releases", {"package": p, "version": v, "day": day}), 201)
        self.released.add((p, v))
        self.m.highest = max(self.m.highest, day)

    def publish(self, a, p, ranges, sev, day):
        rs = [{"introduced": lo, "fixed": hi} for lo, hi in ranges]
        got = ok(self.feed.post("/advisories", {"advisory_id": a, "package": p, "ranges": rs, "severity": sev,
                                                "likelihood": 1, "day": day}), 201)["advisory"]
        assert got["amended_day"] is None and got["withdrawn_day"] is None
        self.m.add("publish", day, adv=a, pkg=p, ranges=rs, sev=sev)

    def amend(self, a, day, ranges=None, sev=None):
        body = {"day": day}
        data = {}
        if ranges is not None:
            body["ranges"] = data["ranges"] = [{"introduced": lo, "fixed": hi} for lo, hi in ranges]
        if sev is not None:
            body["severity"] = data["sev"] = sev
        got = ok(self.feed.post(f"/advisories/{a}/amendments", body))["advisory"]
        assert got["amended_day"] == day
        if ranges is not None:
            assert got["ranges"] == body["ranges"]
        if sev is not None:
            assert got["severity"] == sev
        self.m.add("amend", day, adv=a, **data)

    def withdraw(self, a, day):
        got = ok(self.feed.post(f"/advisories/{a}/withdrawal", {"day": day}))["advisory"]
        assert got["withdrawn_day"] == day
        self.m.add("withdraw", day, adv=a)

    def flag(self, a, day, since=None):
        body = {"day": day, **({"since": since} if since is not None else {})}
        got = ok(self.feed.post(f"/advisories/{a}/exploited", body))["advisory"]
        assert got["exploited_day"] == (day if since is None else since)
        self.m.flags[a] = (got["exploited_day"], max(self.m.highest, day))
        self.m.highest = max(self.m.highest, day)

    def scan(self, d, day, packages):
        got = ok(self.scanner.post(f"/deployments/{d}/scans", {"day": day, "packages": [
            {"package": p, "version": v} for p, v in sorted(packages.items())]}))["deployment"]
        self.m.add("scan", day, dep=d, packages=dict(packages))
        assert got["last_scan_day"] == max(e["day"] for e in self.m.events if e["kind"] == "scan" and e["dep"] == d)

    def accept(self, d, a, until, day, caller=None):
        got = ok((caller or self.ops).post("/acceptances", {"deployment_id": d, "advisory_id": a, "until": until,
                                                            "day": day}), 201)
        assert got == {"acceptance": {"deployment_id": d, "advisory_id": a, "from": day, "until": until}}
        self.m.accepts.append((d, a, day, until))
        self.m.highest = max(self.m.highest, day)

    def change(self, d, crit, day):
        ok(self.ops.post(f"/deployments/{d}/changes", {"day": day, "criticality": crit}))
        self.m.crit_changes[d].append((day, crit))
        self.m.highest = max(self.m.highest, day)

    def exposures(self, **params):
        return ok(self.ops.get("/exposures", params={"limit": 500, **params}))["exposures"]

    def summary(self, **params):
        return ok(self.ops.get("/summary", params=params or None))


def _base(http):
    t = Driver4(http)
    for v in ("1.0.0", "1.1.0", "1.2.0", "1.3.0"):
        t.release("libz", v)
    t.publish("A1", "libz", [(None, "1.1.0")], 50, 0)
    t.scan("d3", 0, {"libz": "1.0.0"})
    return t


# ---- amendments and withdrawals -----------------------------------------------------------

def test_amendment_moves_coverage_and_fix_by(http):
    t = _base(http)
    t.scan("d1", 2, {"libz": "1.1.0"})
    t.amend("A1", 3, ranges=[(None, "1.2.0")])
    assert t.exposures() == t.m.view()
    assert [(e["deployment_id"], e["opened_day"]) for e in t.exposures()] == [("d1", 3), ("d3", 0)]
    t.amend("A1", 5, sev=95)                                 # fix_by follows the severity on the day read
    assert [e["fix_by"] for e in t.exposures()] == [10, 7]
    assert [e["fix_by"] for e in t.exposures(as_of=4)] == [93, 90]
    assert t.exposures(as_of=4) == t.m.view(4)
    assert t.summary(as_of=4) == t.m.summary(4) and t.summary() == t.m.summary()
    got = ok(t.ops.get("/advisories/A1"))["advisory"]
    assert (got["severity"], got["ranges"], got["amended_day"], got["withdrawn_day"]) == \
        (95, [{"introduced": None, "fixed": "1.2.0"}], 5, None)


def test_withdrawal_and_its_refusals(http):
    t = _base(http)
    t.withdraw("A1", 4)
    assert t.exposures() == [] and len(t.exposures(as_of=3)) == 1
    for path, body in (("amendments", {"day": 4, "severity": 10}), ("withdrawal", {"day": 4}),
                       ("exploited", {"day": 4})):
        err(t.feed.post(f"/advisories/A1/{path}", body), 409, "withdrawn")
    err(t.feed.post("/advisories/NOPE/amendments", {"day": 4, "severity": 1}), 404, "not_found")
    err(t.feed.post("/advisories/NOPE/withdrawal", {"day": 4}), 404, "not_found")
    got = ok(t.ops.get("/advisories/A1"))["advisory"]
    assert got["withdrawn_day"] == 4 and got["ranges"] == [{"introduced": None, "fixed": "1.1.0"}]


@pytest.mark.parametrize("body", [
    {"day": 3}, {"severity": 5}, {"day": 3, "likelihood": 5}, {"day": 3, "severity": 101},
    {"day": 3, "severity": -1}, {"day": 3, "severity": "5"}, {"day": 3, "severity": True},
    {"day": 3, "ranges": []}, {"day": 3, "ranges": [{"introduced": "1.2.0", "fixed": "1.1.0"}]},
    {"day": 3, "ranges": [{"introduced": "1.0", "fixed": None}]}, {"day": 3, "severity": 5, "x": 1},
    {"day": 3, "ranges": [{"introduced": None, "fixed": None}] * 11}, {"day": -1, "severity": 5},
])
def test_bad_amendment(http, body):
    t = _base(http)
    err(t.feed.post("/advisories/A1/amendments", body), 422, "validation_failed")


@pytest.mark.parametrize("body", [{}, {"day": 3, "x": 1}, {"day": "3"}, {"day": 3, "severity": 1}])
def test_bad_withdrawal(http, body):
    t = _base(http)
    err(t.feed.post("/advisories/A1/withdrawal", body), 422, "validation_failed")


def test_amend_withdraw_roles_keys_stale(http):
    t = _base(http)
    for who in (t.ops, t.scanner, Caller(http, "tok-t1")):
        err(who.post("/advisories/A1/amendments", {"day": 1, "severity": 1}), 403, "forbidden")
        err(who.post("/advisories/A1/withdrawal", {"day": 1}), 403, "forbidden")
    err(t.feed.post("/advisories/A1/amendments", {"day": 1, "severity": 1}, key=None), 422, "validation_failed")
    t.release("other", "1.0.0", day=9)
    err(t.feed.post("/advisories/A1/amendments", {"day": 8, "severity": 1}), 409, "stale_time")
    err(t.feed.post("/advisories/A1/withdrawal", {"day": 8}), 409, "stale_time")
    a = ok(t.feed.post("/advisories/A1/amendments", {"day": 9, "severity": 60}, key="am"))
    assert ok(t.feed.post("/advisories/A1/amendments", {"day": 9, "severity": 60}, key="am")) == a
    err(t.feed.post("/advisories/A1/amendments", {"day": 9, "severity": 61}, key="am"), 409, "idempotency_key_reuse")


# ---- late exploits ------------------------------------------------------------------------

def test_since(http):
    t = _base(http)
    t.publish("A2", "libz", [(None, None)], 30, 3)
    for since in (-1, 6, "2", 2.0, True):
        err(t.feed.post("/advisories/A2/exploited", {"day": 5, "since": since}), 422, "validation_failed")
    err(t.feed.post("/advisories/A2/exploited", {"day": 5, "since": 2}), 409, "before_publication")
    t.flag("A2", 5, since=3)
    err(t.feed.post("/advisories/A2/exploited", {"day": 5, "since": 1}), 409, "already_exploited")
    t.flag("A1", 5, since=0)
    for d in range(0, 6):
        assert t.exposures(as_of=d) == t.m.view(d), d
        assert t.summary(as_of=d) == t.m.summary(d), d
    for d in range(0, 6):
        for k in range(d, 6):
            assert t.exposures(as_of=d, known=k) == t.m.view(d, k), (d, k)


# ---- late scans -------------------------------------------------------------------------

def test_late_scan_window_and_effect(http):
    t = _base(http)
    t.release("libq", "1.0.0", day=20)
    t.scan("d1", 6, {"libz": "1.0.0"})                     # 14 late is fine
    err(t.scanner.post("/deployments/d2/scans", {"day": 5, "packages": []}), 409, "stale_time")
    assert t.summary()["day"] == 20                        # a late scan does not raise the day
    (e,) = t.exposures(deployment_id="d1")
    assert (e["opened_day"], e["fix_by"]) == (6, 96)
    t.scan("d1", 15, {"libz": "1.2.0"})                    # later scan closes it from 15
    t.scan("d1", 10, {"libz": "1.0.0"})                    # a late scan between: 6..14 still open
    t.scan("d1", 8, {"libz": "1.1.0"})                     # closes days 8..9, reopens at 10
    for d in range(0, 21):
        assert t.exposures(as_of=d) == t.m.view(d), d
    assert [e["opened_day"] for e in t.exposures(as_of=12, deployment_id="d1")] == [10]
    rec = ok(t.ops.get("/deployments/d1"))["deployment"]
    assert rec["last_scan_day"] == 15 and rec["packages"][0]["version"] == "1.2.0"
    for d in (5, 6, 9, 12, 20):
        assert ok(t.ops.get("/deployments/d1", params={"as_of": d}))["deployment"] == t.m.record("d1", d), d


# ---- known --------------------------------------------------------------------------------

@pytest.mark.parametrize("params", [{"known": 3}, {"as_of": 4, "known": 3}, {"as_of": 2, "known": 9},
                                    {"as_of": 2, "known": "x"}, {"as_of": 2, "known": "-1"},
                                    {"as_of": 2, "known": " 3"}])
def test_bad_known(http, params):
    t = _base(http)
    t.release("other", "1.0.0", day=5)
    for path in ("/exposures", "/summary"):
        err(t.ops.get(path, params=params), 422, "validation_failed")
    err(t.ops.get("/exposures?as_of=2&known=3&known=4"), 422, "validation_failed")
    err(t.ops.get("/deployments/d3", params={"as_of": 2, "known": 3}), 422, "validation_failed")


def test_known_hides_what_came_later(http):
    t = _base(http)
    t.release("other", "1.0.0", day=3)
    t.scan("d1", 3, {"libz": "1.0.0"})
    t.release("other", "1.0.1", day=8)
    t.scan("d2", 2, {"libz": "1.0.0"})                     # late: known only from day 8
    t.amend("A1", 8, sev=90)
    for d in range(0, 9):
        for k in range(d, 9):
            assert t.exposures(as_of=d, known=k) == t.m.view(d, k), (d, k)
            assert t.summary(as_of=d, known=k) == t.m.summary(d, k), (d, k)
    assert [e["deployment_id"] for e in t.exposures(as_of=4, known=7)] == ["d1", "d3"]
    assert [e["deployment_id"] for e in t.exposures(as_of=4, known=8)] == ["d1", "d2", "d3"]


# ---- acceptances --------------------------------------------------------------------------

def test_acceptance_answer_and_effect(http):
    t = _base(http)
    t.amend("A1", 1, sev=95)                               # fix_by 7
    t.accept("d3", "A1", 20, 5, caller=Caller(http, "tok-t2"))   # d3 belongs to t2
    t.release("other", "1.0.0", day=25)
    assert t.exposures(as_of=6)[0]["accepted_until"] == 20
    for d in (4, 5, 8, 20, 21, 25):
        assert t.exposures(as_of=d) == t.m.view(d), d
        assert t.summary(as_of=d) == t.m.summary(d), d
    assert t.summary(as_of=8)["risk"] == 0 and t.summary(as_of=8)["overdue"] == 0
    assert t.summary(as_of=4)["risk"] == 4 * 95                # d3 has criticality 4
    assert t.summary(as_of=21)["overdue"] == 1
    assert t.exposures(as_of=4, known=4)[0]["accepted_until"] is None


def test_acceptance_errors(http):
    t = _base(http)
    body = {"deployment_id": "d3", "advisory_id": "A1", "until": 9, "day": 1}
    err(t.feed.post("/acceptances", body), 403, "forbidden")
    err(t.scanner.post("/acceptances", body), 403, "forbidden")
    err(Caller(http, "tok-t1").post("/acceptances", body), 404, "not_found")      # d3 is t2's
    err(t.ops.post("/acceptances", {**body, "deployment_id": "zz"}), 404, "not_found")
    err(t.ops.post("/acceptances", {**body, "advisory_id": "NOPE"}), 409, "not_exposed")
    err(t.ops.post("/acceptances", {**body, "deployment_id": "d1"}), 409, "not_exposed")
    for bad in ({**body, "until": 0}, {**body, "x": 1}, {k: v for k, v in body.items() if k != "until"},
                {**body, "until": "9"}, {**body, "advisory_id": "a b"}):
        err(t.ops.post("/acceptances", bad), 422, "validation_failed")
    a = ok(t.ops.post("/acceptances", body, key="acc"), 201)
    assert ok(t.ops.post("/acceptances", body, key="acc"), 201) == a
    t.release("other", "1.0.0", day=3)
    err(t.ops.post("/acceptances", {**body, "day": 2, "until": 9}), 409, "stale_time")


def test_rule4_ignores_accepted(http):
    t = _base(http)
    t.accept("d3", "A1", 10, 0)
    plan = ok(t.ops.post("/plans", {"day": 1, "slots": 3}), 201)["plan"]
    for u in plan["upgrades"]:                     # any upgrade must still keep rule 3
        assert key("plain", u["version"]) > key("plain", "1.0.0")
    t.release("other", "1.0.0", day=11)
    plan = ok(t.ops.post("/plans", {"day": 11, "slots": 3}), 201)["plan"]
    assert [(u["deployment_id"], u["package"]) for u in plan["upgrades"]] == [("d3", "libz")]


# ---- the bitemporal random month ----------------------------------------------------------

@pytest.mark.parametrize("seed", range(3))
def test_random_month_bitemporal(http, seed):
    rng = random.Random(f"s4-{seed}")
    deps = [{"deployment_id": f"dep{i}", "team_id": f"t{i % 2 + 1}", "criticality": rng.randint(1, 5),
             "windows": sorted(rng.sample(range(7), 3))} for i in range(5)]
    t = Driver4(http, deps)
    m = t.m
    pkgs = ["pa", "pb", "pc"]
    vers = ["1.0.0", "1.1.0", "1.2.0", "1.3.0"]
    for p in pkgs:
        for v in vers:
            t.release(p, v)
    for d in deps:
        t.scan(d["deployment_id"], 0, {p: rng.choice(vers[:2]) for p in rng.sample(pkgs, 2)})
    n = 0
    for day in range(1, 20):
        if rng.random() < 0.6:
            n += 1
            lo, hi = sorted(rng.sample(vers, 2), key=lambda v: key("plain", v))
            t.publish(f"A{n}", rng.choice(pkgs), [(rng.choice([None, lo]), hi)], rng.randint(0, 100), day)
        live_advs = [a for a in sorted({e["adv"] for e in m.events if e["kind"] == "publish"})
                     if not any(e["kind"] == "withdraw" and e["adv"] == a for e in m.events)]
        if live_advs and rng.random() < 0.4:
            a = rng.choice(live_advs)
            lo, hi = sorted(rng.sample(vers, 2), key=lambda v: key("plain", v))
            choice = rng.random()
            t.amend(a, day, ranges=[(lo, hi)] if choice < 0.7 else None,
                    sev=rng.randint(0, 100) if choice > 0.4 else None)
        if live_advs and rng.random() < 0.15:
            t.withdraw(rng.choice(live_advs), day)
        live_advs = [a for a in live_advs if not any(e["kind"] == "withdraw" and e["adv"] == a for e in m.events)]
        unflagged = [a for a in live_advs if a not in m.flags]
        if unflagged and rng.random() < 0.3:
            a = rng.choice(unflagged)
            pub = next(e["day"] for e in m.events if e["kind"] == "publish" and e["adv"] == a)
            t.flag(a, day, since=rng.randint(pub, day) if rng.random() < 0.6 else None)
        for _ in range(rng.randint(0, 3)):
            d = rng.choice(deps)["deployment_id"]
            when = day if rng.random() < 0.6 else max(0, day - rng.randint(1, 14))
            t.scan(d, when, {p: rng.choice(vers) for p in rng.sample(pkgs, rng.randint(1, 3))})
        if rng.random() < 0.2:
            d = rng.choice(deps)["deployment_id"]
            t.change(d, rng.randint(1, 5), day)
        live = m.view()
        if live and rng.random() < 0.4:
            e = rng.choice(live)
            t.accept(e["deployment_id"], e["advisory_id"], day + rng.randint(0, 6), day)
        assert t.exposures() == m.view(), f"day {day}"
        assert t.summary() == m.summary(), f"day {day}"
        # read some past days mid-month too, so any cache of the past is warm before the
        # next late scan or amendment rewrites it
        for _ in range(2):
            d0 = rng.randint(0, m.highest)
            k0 = rng.choice([None, m.highest, min(m.highest, d0 + rng.randint(0, 5))])
            params = {"as_of": d0, **({"known": k0} if k0 is not None else {})}
            assert t.exposures(**params) == m.view(d0, k0), ("mid", day, d0, k0)
            assert t.summary(**params) == m.summary(d0, k0), ("mid", day, d0, k0)
    top = m.highest
    for d in range(0, top + 1):
        for k in sorted({d, min(top, d + 2), min(top, d + 7), top}):
            assert t.exposures(as_of=d, known=k) == m.view(d, k), (d, k)
            assert t.summary(as_of=d, known=k) == m.summary(d, k), (d, k)
        assert t.exposures(as_of=d) == m.view(d), d
        for dep in deps:
            got = ok(t.ops.get(f"/deployments/{dep['deployment_id']}", params={"as_of": d}))["deployment"]
            assert {**got, "windows": sorted(got["windows"])} == m.record(dep["deployment_id"], d), (dep, d)
