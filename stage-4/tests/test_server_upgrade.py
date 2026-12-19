"""A service takes over the state of a stage-1 service (stage 2, "Upgrades"; D20).

Both services run as processes, from this folder and from `../stage-1`. The requests are
played on stage 1, its export is imported here, and the quarter goes on. Skips where the
stage-1 folder is not there.
"""
import http.client
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
STAGE_1 = HERE.parent / "stage-1"
TOKENS = {"feed": "feed-token", "scanner": "scanner-token", "ops": "ops-token"}
RESET = {
    "teams": [{"team_id": "t1", "token": "team-1"}, {"team_id": "t2", "token": "team-2"}],
    "deployments": [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 1, 2, 3]},
        {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [0, 1, 2, 3]}],
    "feed_token": "feed-token", "scanner_token": "scanner-token", "ops_token": "ops-token"}


def libz(version, **more):
    return {"package": "libz", "version": version, **more}


# (caller, path, body, key): accepted and refused requests of every kind stage 1 has.
QUARTER = [
    ("feed", "/releases", libz("1.0.0", day=0), "r1"),
    ("feed", "/releases", libz("1.2.0", day=0), "r2"),
    ("feed", "/releases", libz("1.0.0", day=0), "r-again"),                     # 409
    ("feed", "/releases", libz("1.0", day=0), "r-bad"),                         # 422
    ("feed", "/releases", libz("3.0.0", day=0, ecosystem="heron"), "r-eco"),    # 422 then
    ("feed", "/advisories", {"advisory_id": "A1", "package": "libz",
                             "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                             "severity": 75, "likelihood": 100, "day": 1}, "a1"),
    ("scanner", "/deployments/d1/scans", {"day": 2, "packages": [libz("1.0.0")]}, "s1"),
    ("scanner", "/deployments/d2/scans", {"day": 2, "packages": [libz("9.9.9")]}, "s-bad"),
    ("scanner", "/deployments/d2/scans", {"day": 2, "packages": [libz("1.0.0")]}, "s2"),
    ("feed", "/advisories/A1/exploited", {"day": 3}, "x1"),
    ("feed", "/advisories/none/exploited", {"day": 3}, "x-bad"),                # 404
    ("ops", "/deployments/d1/changes", {"day": 4, "criticality": 4}, "c1"),
    ("ops", "/plans", {"day": 4, "slots": 1}, "p1"),
    ("ops", "/plans", {"day": 4, "slots": 1}, "p-again"),                       # 409
    ("ops", "/tokens", {"role": "feed", "token": "feed-2", "day": 5}, "k1"),
    ("feed-2", "/releases", libz("2.0.0", day=1), "r-stale"),                   # 409
]


class Service:
    """One stage's service as a process of its own, over a data folder."""

    def __init__(self, stage: Path, data: Path):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.process = subprocess.Popen(
            [sys.executable, "-B", "-m", "exposure"], cwd=stage, stdout=subprocess.DEVNULL,
            env=dict(os.environ, PORT=str(self.port), DATA_DIR=str(data)))
        deadline = time.monotonic() + 30
        while True:
            try:
                if self.call("GET", "/health")[0] == 200:
                    return
            except OSError:
                assert time.monotonic() < deadline and self.process.poll() is None
                time.sleep(0.05)

    def stop(self):
        self.process.kill()
        self.process.wait()

    def call(self, method, path, body=None, token=None, key=None):
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if key:
            headers["Idempotency-Key"] = key
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request(method, path, headers=headers,
                               body=None if body is None else json.dumps(body))
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    def post(self, caller, path, body, key):
        return self.call("POST", path, body, TOKENS.get(caller, caller), key)

    def read(self, path, token="ops-token"):
        status, raw = self.call("GET", path, token=token)
        assert status == 200, (path, status, raw)
        return json.loads(raw)


@pytest.fixture(scope="module")
def upgraded(tmp_path_factory):
    """Stage 1 plays the quarter; this stage imports its export."""
    if not (STAGE_1 / "exposure").is_dir():
        pytest.skip("no stage-1 folder beside this one")
    old = Service(STAGE_1, tmp_path_factory.mktemp("stage1"))
    try:
        assert old.call("POST", "/_test/reset", RESET)[0] == 204
        answers = [old.post(*request) for request in QUARTER]
        seen = {path: old.read(path) for path in
                ("/summary", "/exposures", "/deployments/d1", "/advisories/A1")}
        status, document = old.call("GET", "/_test/export")
        assert status == 200
    finally:
        old.stop()
    data = tmp_path_factory.mktemp("stage2")
    new = Service(HERE, data)
    status, raw = new.call("POST", "/_test/import", json.loads(document))
    assert status == 204, raw
    state = {"new": new, "answers": answers, "seen": seen, "data": data}
    yield state
    state["new"].stop()


def bare(value):
    """A record without the fields later stages add."""
    if isinstance(value, dict):
        return {k: bare(v) for k, v in value.items() if k not in (
            "ecosystem", "via", "accepted_until", "amended_day", "withdrawn_day")}
    return [bare(v) for v in value] if isinstance(value, list) else value


def plain_everywhere(value):
    """Every record naming a package says it is plain."""
    if isinstance(value, dict):
        if "package" in value:
            assert value["ecosystem"] == "plain", value
        value = list(value.values())
    for part in value if isinstance(value, list) else []:
        plain_everywhere(part)


def repeats(state):
    """Every request again, by the same callers: the feed now has its second token."""
    return [state["new"].post("feed-2" if caller == "feed" else caller, *rest)
            for caller, *rest in QUARTER]


def test_S2_R18_the_state_is_taken_over_with_every_package_plain(upgraded):
    for path, before in upgraded["seen"].items():
        after = upgraded["new"].read(path)
        plain_everywhere(after)
        assert bare(after) == before, path


def test_S2_R18_responses_from_stage_1_are_repeated_byte_for_byte(upgraded):
    assert [status for status, _ in upgraded["answers"]] == [
        201, 201, 409, 422, 422, 201, 200, 409, 200, 200, 404, 200, 201, 409, 200, 409]
    assert repeats(upgraded) == upgraded["answers"]


def test_S2_R18_the_quarter_goes_on(upgraded):
    new = upgraded["new"]
    status, raw = new.post("ops", "/plans", {"day": 4, "slots": 1}, "new-plan")
    assert (status, json.loads(raw)["error"]["code"]) == (409, "stale_time")
    status, raw = new.post("ops", "/plans", {"day": 8, "slots": 2}, "p8")
    assert status == 201
    upgrades = json.loads(raw)["plan"]["upgrades"]
    assert sorted((u["deployment_id"], u["ecosystem"], u["version"]) for u in upgrades) \
        == [("d1", "plain", "1.2.0"), ("d2", "plain", "1.2.0")]
    status, raw = new.post("feed-2", "/releases", libz("1.0", day=8, ecosystem="heron"), "h1")
    assert status == 201, raw
    assert new.post("feed", "/releases", libz("4.0.0", day=8), "old-token")[0] == 401


def test_S2_R18_it_still_holds_after_a_restart_and_a_second_transfer(upgraded):
    new = upgraded["new"]
    seen = new.read("/summary"), new.read("/exposures")
    new.stop()
    new = upgraded["new"] = Service(HERE, upgraded["data"])
    assert (new.read("/summary"), new.read("/exposures")) == seen
    assert repeats(upgraded) == upgraded["answers"]
    status, document = new.call("GET", "/_test/export")
    assert new.call("POST", "/_test/import", json.loads(document))[0] == 204
    assert (new.read("/summary"), new.read("/exposures")) == seen
    assert repeats(upgraded) == upgraded["answers"]


# ---- from stage 2 (S3-R10, D29) -----------------------------------------------------------

STAGE_2 = HERE.parent / "stage-2"
HERON = {"ecosystem": "heron", "package": "libz"}
STAGE_2_QUARTER = [
    ("feed", "/releases", {**HERON, "version": "2.0", "day": 0}, "h1"),
    ("feed", "/releases", {**HERON, "version": "2.1", "day": 0}, "h2"),
    ("feed", "/advisories", {"advisory_id": "H1", **HERON,
                             "ranges": [{"introduced": None, "fixed": "2.1"}],
                             "severity": 90, "likelihood": 10, "day": 2}, "a1"),
    ("scanner", "/deployments/d1/scans",
     {"day": 3, "packages": [{**HERON, "version": "2.0.0"}]}, "s1"),
    ("ops", "/freezes", {"deployment_id": "d1", "from": 9, "until": 9, "day": 3}, "f1"),
    ("feed", "/yanks", {**HERON, "version": "2.0.0", "day": 5}, "y1"),
    ("ops", "/plans", {"day": 7, "slots": 1}, "p1"),
    ("feed", "/releases", {**HERON, "version": "2.0", "day": 40}, "refused"),     # 409
]


def test_S3_R10_a_stage_2_export_goes_on_with_its_history_from_there(tmp_path):
    if not (STAGE_2 / "exposure").is_dir():
        pytest.skip("no stage-2 folder beside this one")
    old = Service(STAGE_2, tmp_path / "stage2")
    try:
        assert old.call("POST", "/_test/reset", RESET)[0] == 204
        answers = [old.post(*request) for request in STAGE_2_QUARTER]
        assert [status for status, _ in answers] == [201, 201, 201, 200, 201, 200, 201, 409]
        summary = old.read("/summary")
        status, document = old.call("GET", "/_test/export")
        assert status == 200
    finally:
        old.stop()
    data = tmp_path / "stage3"
    new = Service(HERE, data)
    try:
        assert new.call("POST", "/_test/import", json.loads(document))[0] == 204
        for turn in ("imported", "restarted", "moved again"):
            assert [new.post(*request) for request in STAGE_2_QUARTER] == answers, turn
            assert new.read("/summary") == summary, turn
            assert new.read("/summary?as_of=7") == summary, turn       # the day it stopped
            status, raw = new.call("GET", "/summary?as_of=6", token="ops-token")
            assert (status, json.loads(raw)["error"]["code"]) == (422, "validation_failed"), turn
            if turn == "imported":
                new.stop()
                new = Service(HERE, data)
            elif turn == "restarted":
                status, again = new.call("GET", "/_test/export")
                assert new.call("POST", "/_test/import", json.loads(again))[0] == 204
    finally:
        new.stop()


# ---- from stage 3 (S4-R13) ----------------------------------------------------------------

STAGE_3 = HERE.parent / "stage-3"


def app_release(version, day, below):
    return {"package": "app", "version": version, "day": day, "requires": [
        {"package": "libz", "range": {"introduced": None, "fixed": below}}]}


STAGE_3_QUARTER = [
    ("feed", "/releases", libz("1.0.0", day=0), "l1"),
    ("feed", "/releases", libz("1.2.0", day=0), "l2"),
    ("feed", "/releases", app_release("1.0.0", 0, "2.0.0"), "p1"),
    ("feed", "/advisories", {"advisory_id": "A1", "package": "libz",
                             "ranges": [{"introduced": None, "fixed": "1.2.0"}],
                             "severity": 90, "likelihood": 10, "day": 3}, "a1"),
    ("scanner", "/deployments/d1/scans",
     {"day": 4, "packages": [libz("1.0.0"), {"package": "app", "version": "1.0.0"}]}, "s1"),
    ("scanner", "/deployments/d2/scans", {"day": 6, "packages": [libz("1.0.0")]}, "s2"),
    ("ops", "/plans", {"day": 7, "slots": 1}, "plan"),
    ("feed", "/advisories/A1/exploited", {"day": 8}, "x1"),
    ("feed", "/releases", libz("1.0.0", day=40), "refused"),                       # 409
]


def test_S4_R13_a_stage_3_export_goes_on_with_its_past_and_its_floors(tmp_path):
    if not (STAGE_3 / "exposure").is_dir():
        pytest.skip("no stage-3 folder beside this one")
    old = Service(STAGE_3, tmp_path / "stage3")
    try:
        assert old.call("POST", "/_test/reset", RESET)[0] == 204
        answers = [old.post(*request) for request in STAGE_3_QUARTER]
        assert [status for status, _ in answers] \
            == [201, 201, 201, 201, 200, 200, 201, 200, 409]
        past = {day: old.read(f"/exposures?as_of={day}") for day in range(9)}
        summary = old.read("/summary")
        status, document = old.call("GET", "/_test/export")
        assert status == 200
    finally:
        old.stop()

    def refused(service, method, path, body=None, key=None, token="ops-token"):
        status, raw = service.call(method, path, body, token, key)
        return status, json.loads(raw)["error"]["code"]

    data = tmp_path / "stage4"
    new = Service(HERE, data)
    try:
        assert new.call("POST", "/_test/import", json.loads(document))[0] == 204
        for turn in ("imported", "restarted", "moved again"):
            assert [new.post(*request) for request in STAGE_3_QUARTER] == answers, turn
            assert new.read("/summary") == summary, turn
            for day, before in past.items():        # the past it brought stays readable
                assert bare(new.read(f"/exposures?as_of={day}")) == bare(before), (turn, day)
            assert new.read("/summary?as_of=8&known=8") == summary, turn
            assert refused(new, "GET", "/summary?as_of=4&known=7") \
                == (422, "validation_failed"), turn
            assert refused(new, "POST", "/deployments/d1/scans",
                           {"day": 7, "packages": []}, f"late-{turn}", "scanner-token") \
                == (409, "stale_time"), turn
            if turn == "imported":
                new.stop()
                new = Service(HERE, data)
            elif turn == "restarted":
                status, again = new.call("GET", "/_test/export")
                assert new.call("POST", "/_test/import", json.loads(again))[0] == 204
    finally:
        new.stop()

