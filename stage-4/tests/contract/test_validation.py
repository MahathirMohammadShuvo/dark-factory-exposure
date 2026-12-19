"""§3 versions, ranges, names; §4 bodies and reset; unknown fields everywhere."""
import pytest

from cutil import do_reset, err, fleet_body, ok

BAD_VERSIONS = ["1.0", "1.0.0.0", "01.0.0", "1.00.0", "1.0.01", "1.0.0-beta", "v1.0.0",
                " 1.0.0", "1.0.0 ", "1..0", "1.0.", "-1.0.0", "1.+0.0", "1234567890.0.0",
                "1.0.1234567890", "", "1.0.0\n", "1,0,0", "１.0.0", "0x1.0.0", "1.0.0.", "a.b.c"]
GOOD_VERSIONS = ["0.0.0", "999999999.999999999.999999999", "10.0.0", "1.2.3"]


@pytest.mark.parametrize("version", BAD_VERSIONS)
def test_bad_version_in_release(svc, version):
    err(svc.feed.post("/releases", {"package": "libz", "version": version, "day": 0}),
        422, "validation_failed")


@pytest.mark.parametrize("version", [1, 1.0, None, ["1.0.0"], {"v": "1.0.0"}, True])
def test_non_string_version(svc, version):
    err(svc.feed.post("/releases", {"package": "libz", "version": version, "day": 0}),
        422, "validation_failed")


@pytest.mark.parametrize("version", GOOD_VERSIONS)
def test_good_version(svc, version):
    got = ok(svc.feed.post("/releases", {"package": "libz", "version": version, "day": 0}), 201)
    assert got == {"release": {"ecosystem": "plain", "package": "libz", "version": version, "day": 0, "requires": []}}


@pytest.mark.parametrize("version", ["1.0", "01.0.0", "1.0.0-rc1"])
def test_bad_version_in_scan_and_range(svc, version):
    err(svc.scanner.post("/deployments/d1/scans",
                         {"day": 0, "packages": [{"package": "libz", "version": version}]}),
        422, "validation_failed")
    err(svc.feed.post("/advisories", adv(ranges=[{"introduced": version, "fixed": None}])),
        422, "validation_failed")
    err(svc.feed.post("/advisories", adv(ranges=[{"introduced": None, "fixed": version}])),
        422, "validation_failed")


@pytest.mark.parametrize("name", ["Libz", "-libz", "lib_z", "lib.z", "", "a" * 65, "lib z",
                                  "libé", 5, None])
def test_bad_package_name(svc, name):
    err(svc.feed.post("/releases", {"package": name, "version": "1.0.0", "day": 0}),
        422, "validation_failed")
    err(svc.feed.post("/advisories", adv(package=name)), 422, "validation_failed")


@pytest.mark.parametrize("name", ["a", "0", "a" * 64, "lib-z-", "9lib"])
def test_good_package_name(svc, name):
    ok(svc.feed.post("/releases", {"package": name, "version": "1.0.0", "day": 0}), 201)


def adv(**changes):
    body = {"advisory_id": "A1", "package": "libz",
            "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
            "severity": 75, "likelihood": 120, "day": 0}
    body.update(changes)
    return body


@pytest.mark.parametrize("changes", [
    {"advisory_id": ""}, {"advisory_id": "a" * 65}, {"advisory_id": "a/b"},
    {"advisory_id": "a b"}, {"advisory_id": 1},
    {"ranges": []}, {"ranges": [{"introduced": None, "fixed": None}] * 11},
    {"ranges": [{"introduced": "1.2.0", "fixed": "1.2.0"}]},
    {"ranges": [{"introduced": "1.3.0", "fixed": "1.2.0"}]},
    {"ranges": [{"introduced": "1.10.0", "fixed": "1.9.0"}]},
    {"ranges": [{"introduced": "1.0.0"}]},
    {"ranges": [{"fixed": "1.0.0"}]},
    {"ranges": [{"introduced": "1.0.0", "fixed": None, "extra": 1}]},
    {"ranges": ["1.0.0"]}, {"ranges": None}, {"ranges": {"introduced": None, "fixed": None}},
    {"severity": -1}, {"severity": 101}, {"severity": "50"}, {"severity": 50.5},
    {"severity": True}, {"severity": None},
    {"likelihood": -1}, {"likelihood": 1001}, {"likelihood": "1"}, {"likelihood": False},
    {"day": -1}, {"day": "0"}, {"day": None}, {"day": 1.5}, {"day": True},
    {"extra": 1},
])
def test_bad_advisory(svc, changes):
    err(svc.feed.post("/advisories", adv(**changes)), 422, "validation_failed")


@pytest.mark.parametrize("field", ["advisory_id", "package", "ranges", "severity",
                                   "likelihood", "day"])
def test_advisory_missing_field(svc, field):
    body = adv()
    del body[field]
    err(svc.feed.post("/advisories", body), 422, "validation_failed")


@pytest.mark.parametrize("changes", [
    {"severity": 0, "likelihood": 0}, {"severity": 100, "likelihood": 1000},
    {"advisory_id": "A_b.c:d-1"}, {"advisory_id": "x" * 64},
    {"ranges": [{"introduced": None, "fixed": None}] * 10},
    {"ranges": [{"introduced": "1.9.0", "fixed": "1.10.0"}]},
])
def test_good_advisory(svc, changes):
    got = ok(svc.feed.post("/advisories", adv(**changes)), 201)["advisory"]
    want = adv(**changes)
    for k in ("advisory_id", "package", "ranges", "severity", "likelihood"):
        assert got[k] == want[k]
    assert got["published_day"] == 0 and got["exploited_day"] is None


@pytest.mark.parametrize("body", [
    {"package": "libz", "version": "1.0.0"},
    {"package": "libz", "day": 0},
    {"version": "1.0.0", "day": 0},
    {"package": "libz", "version": "1.0.0", "day": 0, "extra": True},
    [], "x", None, 5,
])
def test_bad_release_body(svc, body):
    err(svc.feed.post("/releases", body), 422, "validation_failed")


@pytest.mark.parametrize("raw", [b"{", b"", b"not json", b'{"package": "libz",}', b"\xff\xfe"])
def test_malformed_json(svc, raw):
    err(svc.feed.post("/releases", None, raw=raw), 422, "validation_failed")


@pytest.mark.parametrize("body", [
    {"day": 0}, {"packages": []}, {"day": 0, "packages": None},
    {"day": 0, "packages": [{"package": "libz"}]},
    {"day": 0, "packages": [{"version": "1.0.0"}]},
    {"day": 0, "packages": [{"package": "libz", "version": "1.0.0", "x": 1}]},
    {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"},
                            {"package": "libz", "version": "1.0.0"}]},
    {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"},
                            {"package": "libz", "version": "1.1.0"}]},
    {"day": 0, "packages": [], "extra": 1},
    {"day": 0, "packages": ["libz"]},
])
def test_bad_scan(svc, body):
    for v in ("1.0.0", "1.1.0"):
        ok(svc.feed.post("/releases", {"package": "libz", "version": v, "day": 0}), 201)
    err(svc.scanner.post("/deployments/d1/scans", body), 422, "validation_failed")


@pytest.mark.parametrize("body", [
    {"day": 0}, {"criticality": 2}, {"day": 0, "criticality": 0}, {"day": 0, "criticality": 6},
    {"day": 0, "criticality": "2"}, {"day": 0, "criticality": 2.5},
    {"day": 0, "windows": []}, {"day": 0, "windows": [7]}, {"day": 0, "windows": [-1]},
    {"day": 0, "windows": [1, 1]}, {"day": 0, "windows": "1"}, {"day": 0, "windows": [1.5]},
    {"day": 0, "criticality": None}, {"day": 0, "windows": None},
    {"day": 0, "criticality": 2, "team_id": "t2"},
])
def test_bad_change(svc, body):
    err(svc.ops.post("/deployments/d1/changes", body), 422, "validation_failed")


@pytest.mark.parametrize("body", [
    {"day": 0}, {"slots": 1}, {"day": 0, "slots": -1}, {"day": 0, "slots": 1001},
    {"day": 0, "slots": "1"}, {"day": 0, "slots": 1, "x": 0}, {"day": -1, "slots": 1},
])
def test_bad_plan(svc, body):
    err(svc.ops.post("/plans", body), 422, "validation_failed")


def test_plan_slot_bounds(svc):
    assert ok(svc.ops.post("/plans", {"day": 0, "slots": 0}), 201)["plan"] == \
        {"day": 0, "slots": 0, "upgrades": []}
    assert ok(svc.ops.post("/plans", {"day": 1, "slots": 1000}), 201)["plan"]["slots"] == 1000


@pytest.mark.parametrize("body", [{}, {"day": 0, "x": 1}, {"day": -1}, {"day": "1"}])
def test_bad_exploited(svc, body):
    ok(svc.feed.post("/advisories", adv()), 201)
    err(svc.feed.post("/advisories/A1/exploited", body), 422, "validation_failed")


# ---- idempotency key header ---------------------------------------------------------------

@pytest.mark.parametrize("key", [None, "", "k" * 201])
def test_bad_idempotency_key(svc, key):
    err(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}, key=key),
        422, "validation_failed")
    # nothing was released
    ok(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}), 201)


def test_long_key_ok(svc):
    ok(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0},
                     key="k" * 200), 201)


# ---- reset -------------------------------------------------------------------------------

def _bad_resets():
    base = fleet_body()
    out = []

    def mut(f):
        b = fleet_body()
        f(b)
        out.append(b)
    mut(lambda b: b["teams"].append({"team_id": "t1", "token": "other"}))
    mut(lambda b: b["teams"].append({"team_id": "t3", "token": b["teams"][0]["token"]}))
    mut(lambda b: b.update(feed_token=b["teams"][0]["token"]))
    mut(lambda b: b.update(ops_token=b["scanner_token"]))
    mut(lambda b: b.update(feed_token=""))
    mut(lambda b: b["teams"].append({"team_id": "", "token": "t-empty"}))
    mut(lambda b: b["deployments"].append(dict(b["deployments"][0])))
    mut(lambda b: b["deployments"][0].update(team_id="t9"))
    mut(lambda b: b["deployments"][0].update(criticality=0))
    mut(lambda b: b["deployments"][0].update(criticality=6))
    mut(lambda b: b["deployments"][0].update(criticality="3"))
    mut(lambda b: b["deployments"][0].update(windows=[]))
    mut(lambda b: b["deployments"][0].update(windows=[0, 0]))
    mut(lambda b: b["deployments"][0].update(windows=[7]))
    mut(lambda b: b["deployments"][0].update(extra=1))
    mut(lambda b: b["teams"][0].update(extra=1))
    mut(lambda b: b.update(extra=1))
    mut(lambda b: b["teams"].append({"team_id": "t/3", "token": "t-slash"}))
    mut(lambda b: b["deployments"][0].update(deployment_id="d 1"))
    mut(lambda b: b["deployments"][0].update(deployment_id="x" * 65))
    mut(lambda b: b.pop("ops_token"))
    mut(lambda b: b.pop("deployments"))
    mut(lambda b: b["deployments"][0].pop("windows"))
    return out + [[], None]


@pytest.mark.parametrize("body", _bad_resets())
def test_bad_reset_changes_nothing(svc, body):
    ok(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 3}), 201)
    err(svc.http.post("/_test/reset", json=body, timeout=10), 422, "validation_failed")
    err(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 3}),
        409, "already_released")
    err(svc.feed.post("/releases", {"package": "libz", "version": "1.0.1", "day": 2}),
        409, "stale_time")


def test_reset_clears_everything(svc):
    ok(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 9}), 201)
    ok(svc.feed.post("/advisories", adv(day=9)), 201)
    ok(svc.ops.post("/plans", {"day": 9, "slots": 1}), 201)
    ok(svc.ops.post("/tokens", {"team_id": "t1", "token": "fresh", "day": 9}))
    assert do_reset(svc.http, fleet_body()).status_code == 204
    assert ok(svc.ops.get("/summary"))["day"] == 0
    ok(svc.feed.post("/releases", {"package": "libz", "version": "1.0.0", "day": 0}), 201)
    ok(svc.feed.post("/advisories", adv(day=0)), 201)
    ok(svc.ops.post("/plans", {"day": 9, "slots": 1}), 201)
    ok(svc.t1.get("/deployments/d1"))
    err(svc.caller("fresh").get("/deployments/d1"), 401, "unauthenticated")


def test_reset_with_no_deployments(http):
    body = fleet_body([])
    assert do_reset(http, body).status_code == 204
