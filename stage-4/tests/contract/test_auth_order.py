"""§4 check order, §5 callers and tokens."""
import pytest

from cutil import FEED, OPS, SCANNER, err, ok, team_token

REL = {"package": "libz", "version": "1.0.0", "day": 0}


def test_health_needs_no_token(svc):
    assert svc.anon.get("/health").status_code == 200


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/releases", REL),
    ("POST", "/advisories", {}),
    ("POST", "/advisories/A1/exploited", {"day": 0}),
    ("POST", "/deployments/d1/scans", {"day": 0, "packages": []}),
    ("POST", "/deployments/d1/changes", {"day": 0, "criticality": 2}),
    ("POST", "/tokens", {"team_id": "t1", "token": "x", "day": 0}),
    ("POST", "/plans", {"day": 0, "slots": 1}),
    ("GET", "/deployments/d1", None),
    ("GET", "/exposures", None),
    ("GET", "/advisories/A1", None),
    ("GET", "/summary", None),
])
@pytest.mark.parametrize("token", [None, "nobody-has-this"])
def test_missing_or_unknown_token_is_401(svc, method, path, body, token):
    c = svc.caller(token)
    r = c.post(path, body) if method == "POST" else c.get(path)
    err(r, 401, "unauthenticated")


def test_wrong_scheme_is_401(svc):
    r = svc.http.get("/summary", headers={"Authorization": f"Basic {OPS}"})
    err(r, 401, "unauthenticated")


ROLE_TABLE = [
    # (method, path, body, allowed roles)
    ("POST", "/releases", REL, {"feed"}),
    ("POST", "/advisories", {"advisory_id": "A9", "package": "libz",
                             "ranges": [{"introduced": None, "fixed": None}],
                             "severity": 1, "likelihood": 1, "day": 0}, {"feed"}),
    ("POST", "/deployments/d1/scans", {"day": 0, "packages": []}, {"scanner"}),
    ("POST", "/deployments/d1/changes", {"day": 0, "criticality": 2}, {"ops"}),
    ("POST", "/plans", {"day": 0, "slots": 0}, {"ops"}),
    ("GET", "/summary", None, {"ops"}),
    ("GET", "/exposures", None, {"ops", "t1", "t2"}),
    ("GET", "/deployments/d1", None, {"ops", "t1"}),
]


@pytest.mark.parametrize("method,path,body,allowed", ROLE_TABLE)
@pytest.mark.parametrize("who", ["feed", "scanner", "ops", "t1", "t2"])
def test_role_table(svc, method, path, body, allowed, who):
    c = getattr(svc, who)
    r = c.post(path, body) if method == "POST" else c.get(path)
    if who in allowed:
        assert r.status_code in (200, 201), (who, path, r.status_code, r.text)
    elif who == "t2" and path == "/deployments/d1":
        err(r, 404, "not_found")      # another team's deployment is 404, not 403
    else:
        err(r, 403, "forbidden")


def test_tokens_and_advisory_reads_are_ops_only(svc):
    ok(svc.feed.post("/advisories", {"advisory_id": "A1", "package": "libz",
                                     "ranges": [{"introduced": None, "fixed": "1.0.0"}],
                                     "severity": 1, "likelihood": 1, "day": 0}), 201)
    for who in ("feed", "scanner", "t1"):
        err(getattr(svc, who).get("/advisories/A1"), 403, "forbidden")
        err(getattr(svc, who).post("/tokens", {"team_id": "t1", "token": f"n-{who}", "day": 0}),
            403, "forbidden")
    for who in ("scanner", "ops", "t1"):
        err(getattr(svc, who).post("/advisories/A1/exploited", {"day": 0}), 403, "forbidden")
    assert ok(svc.ops.get("/advisories/A1"))["advisory"]["advisory_id"] == "A1"


# ---- order: token, role, path ids, body, repeated key, stale, state -----------------------

def test_order_role_before_path(svc):
    err(svc.feed.post("/deployments/nope/scans", {"day": 0, "packages": []}), 403, "forbidden")
    err(svc.t1.get("/advisories/nope"), 403, "forbidden")


def test_order_path_before_body(svc):
    err(svc.scanner.post("/deployments/nope/scans", {"bad": 1}), 404, "not_found")
    err(svc.feed.post("/advisories/nope/exploited", {"day": "x"}), 404, "not_found")
    err(svc.ops.post("/deployments/nope/changes", {}), 404, "not_found")
    err(svc.scanner.post("/deployments/nope/scans", None, raw=b"{not json"), 404, "not_found")


def test_order_path_before_missing_key(svc):
    err(svc.scanner.post("/deployments/nope/scans", {"day": 0, "packages": []}, key=None),
        404, "not_found")


def test_order_body_before_stale(svc):
    ok(svc.feed.post("/releases", {**REL, "day": 5}), 201)
    err(svc.feed.post("/releases", {"package": "libz", "version": "01.0.0", "day": 1}),
        422, "validation_failed")


def test_order_stale_before_state(svc):
    ok(svc.feed.post("/releases", {**REL, "day": 5}), 201)
    # already released AND stale -> stale wins
    err(svc.feed.post("/releases", {**REL, "day": 4}), 409, "stale_time")
    # unknown release in scan AND stale -> stale (stage 4: a scan may be up to 14 days late)
    ok(svc.feed.post("/releases", {"package": "other", "version": "1.0.0", "day": 20}), 201)
    err(svc.scanner.post("/deployments/d1/scans",
                         {"day": 5, "packages": [{"package": "nope", "version": "1.0.0"}]}),
        409, "stale_time")


def test_order_body_before_key_reuse(svc):
    ok(svc.feed.post("/releases", REL, key="K1"), 201)
    err(svc.feed.post("/releases", {"package": "libz", "version": "bad", "day": 0}, key="K1"),
        422, "validation_failed")
    err(svc.feed.post("/releases", {"package": "libz", "version": "2.0.0", "day": 0}, key="K1"),
        409, "idempotency_key_reuse")


def test_unknown_team_token_after_body(svc):
    err(svc.ops.post("/tokens", {"team_id": "t9", "token": "new", "day": 0}), 404, "not_found")


# ---- tokens ------------------------------------------------------------------------------

def test_new_team_token(svc):
    got = ok(svc.ops.post("/tokens", {"team_id": "t1", "token": "t1-new", "day": 3}))
    assert got == {"token": {"team_id": "t1", "day": 3}}
    assert "t1-new" not in str(got)
    err(svc.t1.get("/deployments/d1"), 401, "unauthenticated")
    ok(svc.caller("t1-new").get("/deployments/d1"))
    err(svc.caller("t1-new").get("/deployments/d2"), 404, "not_found")


@pytest.mark.parametrize("role,old", [("feed", FEED), ("scanner", SCANNER)])
def test_new_role_token(svc, role, old):
    got = ok(svc.ops.post("/tokens", {"role": role, "token": f"{role}-2", "day": 0}))
    assert got["token"]["day"] == 0 and "token" not in got["token"]
    err(svc.caller(old).get("/summary"), 401, "unauthenticated")
    path, body = (("/releases", REL) if role == "feed"
                  else ("/deployments/d1/scans", {"day": 0, "packages": []}))
    err(svc.caller(old).post(path, body), 401, "unauthenticated")
    assert svc.caller(f"{role}-2").post(path, body).status_code in (200, 201)


@pytest.mark.parametrize("token", [FEED, SCANNER, OPS, team_token("t1"), team_token("t2")])
def test_token_held_by_anyone_is_taken(svc, token):
    err(svc.ops.post("/tokens", {"team_id": "t1", "token": token, "day": 0}), 409, "token_taken")


def test_token_once_held_is_taken(svc):
    ok(svc.ops.post("/tokens", {"role": "feed", "token": "f2", "day": 0}))
    err(svc.ops.post("/tokens", {"role": "feed", "token": FEED, "day": 0}), 409, "token_taken")
    err(svc.ops.post("/tokens", {"team_id": "t2", "token": FEED, "day": 0}), 409, "token_taken")
    ok(svc.ops.post("/tokens", {"role": "feed", "token": "f3", "day": 0}))
    err(svc.ops.post("/tokens", {"role": "scanner", "token": "f2", "day": 0}), 409, "token_taken")
    err(svc.caller("f2").post("/releases", REL), 401, "unauthenticated")


@pytest.mark.parametrize("body", [
    {"token": "x", "day": 0},
    {"role": "feed", "team_id": "t1", "token": "x", "day": 0},
    {"role": "ops", "token": "x", "day": 0},
    {"role": "team", "token": "x", "day": 0},
    {"team_id": "t1", "day": 0},
    {"team_id": "t1", "token": "", "day": 0},
    {"team_id": "t1", "token": 5, "day": 0},
    {"team_id": "t1", "token": "x"},
    {"team_id": "t1", "token": "x", "day": -1},
    {"team_id": "t1", "token": "x", "day": 0, "extra": 1},
])
def test_token_body_validation(svc, body):
    err(svc.ops.post("/tokens", body), 422, "validation_failed")


def test_token_stale(svc):
    ok(svc.feed.post("/releases", {**REL, "day": 4}), 201)
    err(svc.ops.post("/tokens", {"team_id": "t1", "token": "y", "day": 3}), 409, "stale_time")
    ok(svc.t1.get("/deployments/d1"))
