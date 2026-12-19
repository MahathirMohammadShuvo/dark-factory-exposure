"""Stage 2: records carry ecosystems, package order, the exposure filter, yanks and freezes."""
import pytest

from cutil import err, ok
from vorder import key


def rel(svc, eco, pkg, v, day=0):
    return ok(svc.feed.post("/releases", {"ecosystem": eco, "package": pkg, "version": v,
                                          "day": day}), 201)


def scan(svc, dep, day, *rows):
    return ok(svc.scanner.post(f"/deployments/{dep}/scans", {"day": day, "packages": [
        {"ecosystem": e, "package": p, "version": v} for e, p, v in rows]}))


def test_records_carry_ecosystem_and_keep_text(svc):
    rel(svc, "heron", "libz", "2.0")
    rel(svc, "heron", "libz", "2.1")
    got = ok(svc.feed.post("/advisories", {"advisory_id": "A1", "ecosystem": "heron",
                                           "package": "libz",
                                           "ranges": [{"introduced": "1.0.0", "fixed": "2.1.0"}],
                                           "severity": 80, "likelihood": 5, "day": 0}), 201)
    assert got["advisory"]["ecosystem"] == "heron"
    assert got["advisory"]["ranges"] == [{"introduced": "1.0.0", "fixed": "2.1.0"}]
    assert ok(svc.ops.get("/advisories/A1"))["advisory"]["ranges"] == \
        [{"introduced": "1.0.0", "fixed": "2.1.0"}]
    dep = scan(svc, "d3", 1, ("heron", "libz", "2.0.0"))["deployment"]
    assert dep["packages"] == [{"ecosystem": "heron", "package": "libz", "version": "2.0.0"}]
    (e,) = ok(svc.ops.get("/exposures"))["exposures"]
    assert (e["ecosystem"], e["package"], e["version"]) == ("heron", "libz", "2.0.0")
    plan = ok(svc.ops.post("/plans", {"day": 1, "slots": 1}), 201)["plan"]
    (u,) = plan["upgrades"]
    assert (u["deployment_id"], u["ecosystem"], u["package"]) == ("d3", "heron", "libz")
    assert key("heron", u["version"]) == key("heron", "2.1")


def test_plain_records_say_plain(svc):
    got = ok(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}), 201)
    assert got["release"]["ecosystem"] == "plain"
    got = ok(svc.feed.post("/advisories", {"advisory_id": "A1", "package": "libz",
                                           "ranges": [{"introduced": None, "fixed": None}],
                                           "severity": 1, "likelihood": 1, "day": 0}), 201)
    assert got["advisory"]["ecosystem"] == "plain"
    dep = ok(svc.scanner.post("/deployments/d1/scans", {"day": 0, "packages": [
        {"package": "libz", "version": "1.0.0"}]}))["deployment"]
    assert dep["packages"] == [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]
    assert ok(svc.ops.get("/exposures"))["exposures"][0]["ecosystem"] == "plain"


def test_package_order_is_ecosystem_then_name(svc):
    rows = [("wren", "b", "1.0.0"), ("crane", "z", "1"), ("plain", "a", "1.0.0"),
            ("heron", "a", "1"), ("crane", "a", "1"), ("wren", "a", "1.0.0"), ("heron", "a-b", "1")]
    for e, p, v in rows:
        rel(svc, e, p, v)
    dep = scan(svc, "d1", 0, *rows)["deployment"]
    assert [(p["ecosystem"], p["package"]) for p in dep["packages"]] == sorted((e, p) for e, p, _ in rows)


def test_same_name_twice_in_one_ecosystem_is_422_but_two_ecosystems_fine(svc):
    rel(svc, "wren", "libz", "1.0.0")
    rel(svc, "plain", "libz", "1.0.0")
    err(svc.scanner.post("/deployments/d1/scans", {"day": 0, "packages": [
        {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
        {"ecosystem": "wren", "package": "libz", "version": "1.0.0+x"}]}), 422, "validation_failed")
    err(svc.scanner.post("/deployments/d1/scans", {"day": 0, "packages": [
        {"package": "libz", "version": "1.0.0"},
        {"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]}), 422, "validation_failed")
    scan(svc, "d1", 0, ("wren", "libz", "1.0.0"), ("plain", "libz", "1.0.0"))


def test_scan_unknown_release_is_per_ecosystem(svc):
    rel(svc, "wren", "libz", "1.0.0")
    err(svc.scanner.post("/deployments/d1/scans", {"day": 0, "packages": [
        {"ecosystem": "crane", "package": "libz", "version": "1.0.0"}]}), 409, "unknown_release")
    err(svc.scanner.post("/deployments/d1/scans", {"day": 0, "packages": [
        {"package": "libz", "version": "1.0.0"}]}), 409, "unknown_release")


def test_exposure_filter_by_ecosystem(svc):
    for eco, v in (("plain", "1.0.0"), ("wren", "1.0.0"), ("heron", "1.0"), ("crane", "1.0")):
        rel(svc, eco, "libz", v)
        ok(svc.feed.post("/advisories", {"advisory_id": f"A-{eco}", "ecosystem": eco,
                                         "package": "libz",
                                         "ranges": [{"introduced": None, "fixed": None}],
                                         "severity": 5, "likelihood": 1, "day": 0}), 201)
    for d in ("d1", "d2", "d3"):
        scan(svc, d, 0, ("plain", "libz", "1.0.0"), ("wren", "libz", "1.0.0"),
             ("heron", "libz", "1.0"), ("crane", "libz", "1.0"))
    every = ok(svc.ops.get("/exposures"))["exposures"]
    assert len(every) == 12
    assert [(e["deployment_id"], e["advisory_id"]) for e in every] == \
        sorted((e["deployment_id"], e["advisory_id"]) for e in every)
    for eco in ("plain", "wren", "heron", "crane"):
        got = ok(svc.ops.get("/exposures", params={"ecosystem": eco}))
        assert [e["ecosystem"] for e in got["exposures"]] == [eco] * 3
        assert got["has_more"] is False
        page = ok(svc.ops.get("/exposures", params={"ecosystem": eco, "limit": 2}))
        assert len(page["exposures"]) == 2 and page["has_more"] is True
        rest = ok(svc.ops.get("/exposures", params={
            "ecosystem": eco, "after": f"{page['exposures'][1]['deployment_id']}/"
                                       f"{page['exposures'][1]['advisory_id']}"}))
        assert len(rest["exposures"]) == 1 and rest["has_more"] is False
        mine = ok(svc.t2.get("/exposures", params={"ecosystem": eco, "deployment_id": "d2"}))
        assert [(e["deployment_id"], e["ecosystem"]) for e in mine["exposures"]] == [("d2", eco)]
    err(svc.ops.get("/exposures", params={"ecosystem": "Wren"}), 422, "validation_failed")


# ---- yanks -------------------------------------------------------------------------------

def test_yank_errors_and_order(svc):
    rel(svc, "wren", "libz", "1.0.0", day=2)
    err(svc.scanner.post("/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.0.0",
                                    "day": 2}), 403, "forbidden")
    err(svc.ops.post("/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.0.0",
                                "day": 2}), 403, "forbidden")
    err(svc.feed.post("/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.0.0",
                                 "day": 2}, key=None), 422, "validation_failed")
    err(svc.anon.post("/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.0.0",
                                 "day": 2}), 401, "unauthenticated")
    for body in ({"ecosystem": "wren", "package": "libz", "day": 2},
                 {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
                 {"ecosystem": "wren", "package": "LIBZ", "version": "1.0.0", "day": 2},
                 {"ecosystem": "wren", "package": "libz", "version": "1.0.0", "day": 2, "x": 1},
                 {"ecosystem": "nope", "package": "libz", "version": "1.0.0", "day": 2}):
        err(svc.feed.post("/yanks", body), 422, "validation_failed")
    err(svc.feed.post("/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.0.1",
                                 "day": 2}), 409, "unknown_release")
    err(svc.feed.post("/yanks", {"package": "libz", "version": "1.0.0", "day": 2}),
        409, "unknown_release")                                     # plain libz: not released
    err(svc.feed.post("/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.0.0",
                                 "day": 1}), 409, "stale_time")
    got = ok(svc.feed.post("/yanks", {"ecosystem": "wren", "package": "libz",
                                      "version": "1.0.0+meta", "day": 2}, key="y1"))
    assert got == {"yank": {"ecosystem": "wren", "package": "libz", "version": "1.0.0", "day": 2}}
    assert ok(svc.feed.post("/yanks", {"ecosystem": "wren", "package": "libz",
                                       "version": "1.0.0+meta", "day": 2}, key="y1")) == got
    err(svc.feed.post("/yanks", {"ecosystem": "wren", "package": "libz", "version": "1.0.0",
                                 "day": 3}), 409, "already_yanked")
    # a yanked release is still released: scannable, and not releasable again
    scan(svc, "d1", 3, ("wren", "libz", "1.0.0"))
    err(svc.feed.post("/releases", {"ecosystem": "wren", "package": "libz", "version": "1.0.0",
                                    "day": 3}), 409, "already_released")
    assert ok(svc.ops.get("/summary"))["day"] == 3


def test_yank_plain_without_ecosystem(svc):
    rel(svc, "plain", "libz", "1.0.0")
    got = ok(svc.feed.post("/yanks", {"package": "libz", "version": "1.0.0", "day": 0}))
    assert got == {"yank": {"ecosystem": "plain", "package": "libz", "version": "1.0.0", "day": 0}}


# ---- freezes -----------------------------------------------------------------------------

def test_freeze_answer_and_roles(svc):
    body = {"deployment_id": "d1", "from": 1, "until": 3, "day": 0}
    assert ok(svc.t1.post("/freezes", body), 201) == {"freeze": body}
    body2 = {"deployment_id": "d2", "from": 0, "until": 0, "day": 0}
    assert ok(svc.ops.post("/freezes", body2), 201) == {"freeze": body2}
    err(svc.feed.post("/freezes", body), 403, "forbidden")
    err(svc.scanner.post("/freezes", body), 403, "forbidden")
    err(svc.anon.post("/freezes", body), 401, "unauthenticated")
    err(svc.t2.post("/freezes", body), 404, "not_found")             # another team's
    err(svc.ops.post("/freezes", {**body, "deployment_id": "nope"}), 404, "not_found")
    err(svc.t1.post("/freezes", body, key=None), 422, "validation_failed")


@pytest.mark.parametrize("body", [
    {"deployment_id": "d1", "from": 4, "until": 6},
    {"deployment_id": "d1", "from": 4, "day": 4},
    {"deployment_id": "d1", "until": 6, "day": 4},
    {"from": 4, "until": 6, "day": 4},
    {"deployment_id": "d1", "from": 3, "until": 6, "day": 4},       # from before day
    {"deployment_id": "d1", "from": 5, "until": 4, "day": 4},       # until before from
    {"deployment_id": "d1", "from": "5", "until": 6, "day": 4},
    {"deployment_id": "d1", "from": 5.0, "until": 6, "day": 4},
    {"deployment_id": "d1", "from": 5, "until": True, "day": 4},
    {"deployment_id": "d1", "from": 5, "until": 6, "day": -1},
    {"deployment_id": "d1", "from": 5, "until": 6, "day": 4, "x": 1},
    {"deployment_id": 5, "from": 5, "until": 6, "day": 4},
])
def test_freeze_bad_body(svc, body):
    err(svc.ops.post("/freezes", body), 422, "validation_failed")


def test_freeze_stale_and_repeat(svc):
    ok(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 5}), 201)
    err(svc.ops.post("/freezes", {"deployment_id": "d1", "from": 5, "until": 6, "day": 4}),
        409, "stale_time")
    body = {"deployment_id": "d1", "from": 5, "until": 9, "day": 5}
    a = ok(svc.ops.post("/freezes", body, key="f1"), 201)
    assert ok(svc.ops.post("/freezes", body, key="f1"), 201) == a
    err(svc.ops.post("/freezes", {**body, "until": 10}, key="f1"), 409, "idempotency_key_reuse")
