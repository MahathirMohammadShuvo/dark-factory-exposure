"""Stage 2 "Ecosystems" and "Versions": validation, same version, and each ecosystem's order,
checked through what the service exposes (range membership, already_released)."""
import random

import pytest

from cutil import FEED, OPS, SCANNER, Caller, do_reset, err, ok
from vorder import ECOSYSTEMS, key, parse

GOOD = {
    "plain": ["0.0.0", "1.9.0", "1.10.0", "999999999.0.1"],
    "wren": ["1.4.0", "1.4.0-rc.2", "1.4.0+exp.7", "1.4.0-rc.2+exp.7", "1.0.0-0a", "1.0.0--",
             "1.0.0-alpha.beta.1", "1.0.0+001", "1.0.0-x-y"],
    "heron": ["2.0", "1.4.2", "1!0.3", "2.0rc1", "2.0.post3", "3.1.dev0", "7", "1.2.3.4.5",
              "2.0a0", "2.0b12", "0!0"],
    "crane": ["1.2", "1.2-3", "2:0.9~rc1-1", "1.10+dfsg.1", "1.002", "0", "1~", "1.0-a.b+c~",
              "1A.b"],
}
BAD = {
    "plain": ["1.0", "1.0.0-rc.1", "01.0.0", "1.0.0+b"],
    "wren": ["1.0", "1.0.0-01", "1.0.0-", "1.0.0-rc..1", "1.0.0+", "1.0.0-rc_1", "v1.0.0",
             "1.0.0-1234567890", "01.0.0", "1.0.0-r c", "1.0.0-rc.1+a..b"],
    "heron": ["2.0.rc1", "2.0a", "2.0-rc1", "v2.0", "2.0RC1", "1.2.3.4.5.6", "2.01", "01!1.0",
              "2.0a1.post1", "2.0post1", "", "!1.0", "1!", "2.0.dev", "2.0c1", "2.0 "],
    "crane": ["a1.0", "1.0-", "1.0-1-2", "01:1.0", "1:", "1.0_1", "1234567890.0", ":1.0",
              "1.0-1234567890", "-1", "1.0 ", "1:2:3", "1.0/1"],
}


@pytest.mark.parametrize("eco,text", [(e, t) for e in ECOSYSTEMS for t in GOOD[e]])
def test_good_version_released_as_written(svc, eco, text):
    assert parse(eco, text) is not None
    got = ok(svc.feed.post("/releases", {"ecosystem": eco, "package": "libz", "version": text,
                                         "day": 0}), 201)
    assert got == {"release": {"ecosystem": eco, "package": "libz", "version": text, "day": 0, "requires": []}}


@pytest.mark.parametrize("eco,text", [(e, t) for e in ECOSYSTEMS for t in BAD[e]])
def test_bad_version_is_422_everywhere(svc, eco, text):
    assert parse(eco, text) is None
    err(svc.feed.post("/releases", {"ecosystem": eco, "package": "libz", "version": text,
                                    "day": 0}), 422, "validation_failed")
    for rng in ({"introduced": text, "fixed": None}, {"introduced": None, "fixed": text}):
        err(svc.feed.post("/advisories", {"advisory_id": "A1", "ecosystem": eco,
                                          "package": "libz", "ranges": [rng], "severity": 1,
                                          "likelihood": 1, "day": 0}), 422, "validation_failed")
    err(svc.scanner.post("/deployments/d1/scans", {"day": 0, "packages": [
        {"ecosystem": eco, "package": "libz", "version": text}]}), 422, "validation_failed")
    err(svc.feed.post("/yanks", {"ecosystem": eco, "package": "libz", "version": text,
                                 "day": 0}), 422, "validation_failed")


@pytest.mark.parametrize("eco", ECOSYSTEMS)
def test_longer_than_64_is_422(svc, eco):
    text = {"plain": None, "wren": "1.0.0-" + "a" * 59, "heron": None,
            "crane": "1." + "a" * 63}[eco]
    if text is None:
        pytest.skip("no valid text of this ecosystem exceeds 64 characters")
    assert len(text) == 65
    err(svc.feed.post("/releases", {"ecosystem": eco, "package": "libz", "version": text,
                                    "day": 0}), 422, "validation_failed")
    ok_text = text[:-1]
    ok(svc.feed.post("/releases", {"ecosystem": eco, "package": "libz", "version": ok_text,
                                   "day": 0}), 201)


@pytest.mark.parametrize("eco", ["pip", "", "Plain", "PLAIN", 1, ["wren"]])
def test_unknown_ecosystem(svc, eco):
    err(svc.feed.post("/releases", {"ecosystem": eco, "package": "libz", "version": "1.0.0",
                                    "day": 0}), 422, "validation_failed")
    err(svc.ops.get("/exposures", params={"ecosystem": eco if isinstance(eco, str) else "x"}),
        422, "validation_failed")


SAME = [("heron", "2.0", "2.0.0"), ("heron", "2", "0!2.0.0.0"), ("wren", "1.4.0+a", "1.4.0+b"),
        ("wren", "1.4.0", "1.4.0+meta"), ("crane", "1.2", "1.2-0"), ("crane", "1.02", "1.2"),
        ("crane", "0:1.0", "1.0"), ("crane", "1.0+x01", "1.0+x1")]


@pytest.mark.parametrize("eco,first,second", SAME)
def test_same_version_written_two_ways(svc, eco, first, second):
    assert key(eco, first) == key(eco, second)
    ok(svc.feed.post("/releases", {"ecosystem": eco, "package": "libz", "version": first,
                                   "day": 0}), 201)
    err(svc.feed.post("/releases", {"ecosystem": eco, "package": "libz", "version": second,
                                    "day": 0}), 409, "already_released")
    # a scan may name it in either text, and the record keeps the scan's text
    got = ok(svc.scanner.post("/deployments/d1/scans", {"day": 0, "packages": [
        {"ecosystem": eco, "package": "libz", "version": second}]}))
    assert got["deployment"]["packages"] == [{"ecosystem": eco, "package": "libz",
                                              "version": second}]
    # a range bound written the other way is the same version: introduced == fixed is 422
    err(svc.feed.post("/advisories", {"advisory_id": "A1", "ecosystem": eco, "package": "libz",
                                      "ranges": [{"introduced": first, "fixed": second}],
                                      "severity": 1, "likelihood": 1, "day": 0}),
        422, "validation_failed")
    # the yank answers the release's own text
    got = ok(svc.feed.post("/yanks", {"ecosystem": eco, "package": "libz", "version": second,
                                      "day": 0}))
    assert got == {"yank": {"ecosystem": eco, "package": "libz", "version": first, "day": 0}}


def test_same_name_other_ecosystem_is_other_package(svc):
    for eco in ECOSYSTEMS:
        ok(svc.feed.post("/releases", {"ecosystem": eco, "package": "libz",
                                       "version": "1.0.0" if eco in ("plain", "wren") else "1.0",
                                       "day": 0}), 201)
    err(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}),
        409, "already_released")       # no ecosystem: plain


# ---- order, checked through range membership ---------------------------------------------

PAIRS = {
    "plain": [("1.9.0", "1.10.0"), ("0.9.9", "1.0.0")],
    "wren": [("2.0.0-rc.1", "2.0.0"), ("1.0.0-alpha", "1.0.0-alpha.1"),
             ("1.0.0-alpha.beta", "1.0.0-alpha.1"), ("1.0.0-beta.2", "1.0.0-beta.11"),
             ("1.0.0-alpha", "1.0.0-1"), ("1.0.0-A", "1.0.0-a"), ("1.0.0-rc.1", "1.0.0-rc.1.0"),
             ("1.0.0-9", "1.0.0-10"), ("1.9.9", "1.10.0-a")],
    "heron": [("9.0", "1!0.1"), ("2.0.dev1", "2.0a1"), ("2.0a1", "2.0b1"), ("2.0b1", "2.0rc1"),
              ("2.0rc1", "2.0"), ("2.0", "2.0.post1"), ("2.0rc1", "2.0rc2"), ("1.9", "1.10"),
              ("2.0", "2.0.0.1"), ("2.0.post9", "2.0.post10"), ("1.0.dev9", "1.0a0"),
              ("2.0.post1", "2.0.1.dev0")],
    "crane": [("1.0~rc1-1", "1.0-1"), ("1.0", "1.0a"), ("1.0a", "1.0."), ("1.0", "1.0.1"),
              ("1.0.", "1.0+"), ("9.9", "1:0.1"), ("1.0~", "1.0"), ("1.0~~", "1.0~"),
              ("1.2-3", "1.2-10"), ("1.Z", "1.a"), ("1.9", "1.10"), ("1.0-9", "1.0-a"),
              ("1.00a", "1.0+")],
}


@pytest.mark.parametrize("eco,older,newer", [(e, a, b) for e in ECOSYSTEMS for a, b in PAIRS[e]])
def test_order_pairs(svc, eco, older, newer):
    assert key(eco, older) < key(eco, newer), "oracle disagrees with the case"
    for v in (older, newer):
        ok(svc.feed.post("/releases", {"ecosystem": eco, "package": "libz", "version": v,
                                       "day": 0}), 201)
    ok(svc.feed.post("/advisories", {"advisory_id": "A1", "ecosystem": eco, "package": "libz",
                                     "ranges": [{"introduced": None, "fixed": newer}],
                                     "severity": 50, "likelihood": 1, "day": 0}), 201)
    ok(svc.feed.post("/advisories", {"advisory_id": "A2", "ecosystem": eco, "package": "libz",
                                     "ranges": [{"introduced": newer, "fixed": None}],
                                     "severity": 50, "likelihood": 1, "day": 0}), 201)
    for d, v in (("d1", older), ("d2", newer)):
        ok(svc.scanner.post(f"/deployments/{d}/scans", {"day": 0, "packages": [
            {"ecosystem": eco, "package": "libz", "version": v}]}))
    got = [(e["deployment_id"], e["advisory_id"]) for e in
           ok(svc.ops.get("/exposures"))["exposures"]]
    assert got == [("d1", "A1"), ("d2", "A2")]
    # a range with introduced newer than fixed is 422
    err(svc.feed.post("/advisories", {"advisory_id": "A3", "ecosystem": eco, "package": "libz",
                                      "ranges": [{"introduced": newer, "fixed": older}],
                                      "severity": 1, "likelihood": 1, "day": 0}),
        422, "validation_failed")


def _random_version(eco, rng):
    n = lambda hi=12: str(rng.randint(0, hi))
    if eco == "plain":
        return f"{n(3)}.{n()}.{n()}"
    if eco == "wren":
        v = f"{n(2)}.{n(3)}.{n(3)}"
        if rng.random() < 0.6:
            ids = [rng.choice(["alpha", "beta", "rc", "A", "x-y", n(), n(), "0a"])
                   for _ in range(rng.randint(1, 3))]
            v += "-" + ".".join(ids)
        if rng.random() < 0.2:
            v += "+b" + n()
        return v
    if eco == "heron":
        v = ".".join(n(3) for _ in range(rng.randint(1, 4)))
        if rng.random() < 0.15:
            v = f"{n(1)}!" + v
        r = rng.random()
        if r < 0.5:
            v += rng.choice(["a", "b", "rc", ".post", ".dev"]) + n(3)
        return v
    up = n(3) + "".join(rng.choice([".", "~", "+", "a", "Z", ".", "", "~"]) + rng.choice(["", n(), "0" + n()])
                        for _ in range(rng.randint(0, 3)))
    v = up
    if rng.random() < 0.15:
        v = f"{n(1)}:" + v
    if rng.random() < 0.5:
        v += "-" + rng.choice([n(), n() + "~" + n(), "a" + n(), n() + "." + n()])
    return v


@pytest.mark.parametrize("eco", ECOSYSTEMS)
def test_random_order_matrix(http, eco):
    """40 random versions on 40 deployments, 15 advisories with random ranges: every exposure,
    and every already_released, matches the spec's order."""
    rng = random.Random(f"order-{eco}")
    deps = [{"deployment_id": f"d{i:02d}", "team_id": "t1", "criticality": 1, "windows": [0]}
            for i in range(40)]
    assert do_reset(http, {"teams": [{"team_id": "t1", "token": "tt"}], "deployments": deps,
                           "feed_token": FEED, "scanner_token": SCANNER,
                           "ops_token": OPS}).status_code == 204
    feed, scanner, ops = Caller(http, FEED), Caller(http, SCANNER), Caller(http, OPS)
    released = []          # (key, text)
    tries = 0
    while len(released) < 40 and tries < 400:
        tries += 1
        v = _random_version(eco, rng)
        k = parse(eco, v)
        assert k is not None, v
        r = feed.post("/releases", {"ecosystem": eco, "package": "libz", "version": v, "day": 0})
        if any(k == other for other, _ in released):
            err(r, 409, "already_released")
        else:
            ok(r, 201)
            released.append((k, v))
    texts = [v for _, v in released]
    for i, d in enumerate(deps):
        ok(scanner.post(f"/deployments/{d['deployment_id']}/scans", {"day": 0, "packages": [
            {"ecosystem": eco, "package": "libz", "version": texts[i % len(texts)]}]}))
    advisories = {}
    for a in range(15):
        lo, hi = sorted(rng.sample(texts, 2), key=lambda t: key(eco, t))
        if key(eco, lo) == key(eco, hi):
            continue
        ranges = [{"introduced": rng.choice([None, lo]), "fixed": rng.choice([hi, hi, None])}]
        aid = f"A{a:02d}"
        ok(feed.post("/advisories", {"advisory_id": aid, "ecosystem": eco, "package": "libz",
                                     "ranges": ranges, "severity": 10, "likelihood": 1,
                                     "day": 0}), 201)
        advisories[aid] = ranges
    from vorder import inside
    want = sorted((d["deployment_id"], aid) for i, d in enumerate(deps)
                  for aid, ranges in advisories.items()
                  if inside(eco, texts[i % len(texts)], ranges))
    got = []
    after = None
    while True:
        page = ok(ops.get("/exposures", params={"limit": 500, **({"after": after} if after else {})}))
        got += [(e["deployment_id"], e["advisory_id"]) for e in page["exposures"]]
        if not page["has_more"]:
            break
        after = "/".join(got[-1])
    assert got == want
