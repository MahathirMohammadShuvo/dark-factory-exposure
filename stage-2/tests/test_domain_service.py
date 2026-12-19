"""The domain behind the running service, driven over HTTP the way its callers do."""
import itertools
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from test_domain_support import FEED, OPS, SCANNER, reset_body

STAGE = Path(__file__).resolve().parents[1]
KEYS = itertools.count()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Running:
    """`python -m exposure` on its own port and data folder."""

    def __init__(self, data: Path):
        self.data, self.process, self.base = data, None, ""
        self.start()

    def start(self) -> None:
        port = free_port()
        env = {**os.environ, "PORT": str(port), "DATA_DIR": str(self.data),
               "PYTHONDONTWRITEBYTECODE": "1"}
        self.process = subprocess.Popen([sys.executable, "-m", "exposure"], cwd=STAGE, env=env,
                                        stdout=subprocess.DEVNULL)
        self.base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 30
        while True:
            try:
                if self.send("GET", "/health")[0] == 200:
                    return
            except OSError:
                assert time.monotonic() < deadline, "no /health"
                time.sleep(0.05)

    def kill(self) -> None:
        self.process.kill()
        self.process.wait()

    def send(self, method: str, path: str, token: str | None = None, body=None,
             key: str | None = None):
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if key:
            headers["Idempotency-Key"] = key
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data, headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as refused:
            return refused.code, json.loads(refused.read())

    def post(self, path: str, token: str, body, key: str | None = None):
        return self.send("POST", path, token, body, key or f"k{next(KEYS)}")


@pytest.fixture
def running(tmp_path):
    service = Running(tmp_path)
    assert service.send("POST", "/_test/reset", body=reset_body())[0] == 204
    yield service
    service.kill()


def publish_libz(service: Running) -> None:
    for version in ("1.0.0", "1.2.0"):
        body = {"package": "libz", "version": version, "day": 0}
        assert service.post("/releases", FEED, body)[0] == 201
    advisory = {"advisory_id": "A1", "package": "libz",
                "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                "severity": 75, "likelihood": 100, "day": 0}
    assert service.post("/advisories", FEED, advisory)[0] == 201
    scan = {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}
    assert service.post("/deployments/d1/scans", SCANNER, scan)[0] == 200


def everything(service: Running) -> list:
    """What the service reports about its state."""
    paths = ("/exposures", "/summary", "/advisories/A1", "/deployments/d1", "/deployments/d2")
    return [service.send("GET", path, OPS) for path in paths]


def test_S1_R30_a_scan_plan_and_rescan_close_the_exposure(running):
    publish_libz(running)
    status, listed = running.send("GET", "/exposures", "token-t1")
    assert status == 200 and [e["advisory_id"] for e in listed["exposures"]] == ["A1"]
    assert running.send("GET", "/deployments/d1", "token-t2")[0] == 404
    status, answer = running.post("/plans", OPS, {"day": 0, "slots": 5})
    assert (status, answer["plan"]["upgrades"]) == (201, [
        {"deployment_id": "d1", "ecosystem": "plain", "package": "libz", "version": "1.2.0"}])
    assert running.send("GET", "/summary", OPS)[1]["risk"] == 3 * 75
    scan = {"day": 1, "packages": [{"package": "libz", "version": "1.2.0"}]}
    assert running.post("/deployments/d1/scans", SCANNER, scan)[0] == 200
    assert running.send("GET", "/exposures", OPS)[1] == {"exposures": [], "has_more": False}


def test_S1_R36_state_and_plans_survive_a_kill_and_an_export_import(running):
    publish_libz(running)
    plan = running.post("/plans", OPS, {"day": 7, "slots": 3}, key="the-plan")
    assert plan[0] == 201
    change = {"day": 8, "criticality": 5}
    assert running.post("/deployments/d1/changes", OPS, change)[0] == 200
    assert running.post("/advisories/A1/exploited", FEED, {"day": 9})[0] == 200
    assert running.post("/tokens", OPS, {"role": "feed", "token": "feed-2", "day": 9})[0] == 200
    before = everything(running)

    running.kill()
    running.start()
    assert everything(running) == before
    assert running.post("/plans", OPS, {"day": 7, "slots": 3}, key="the-plan") == plan
    assert running.post("/plans", OPS, {"day": 7, "slots": 3})[0] == 409
    assert running.post("/releases", FEED, {"package": "a", "version": "1.0.0", "day": 9})[0] == 401

    status, document = running.send("GET", "/_test/export")
    assert status == 200
    assert running.send("POST", "/_test/reset", body=reset_body())[0] == 204
    assert running.send("POST", "/_test/import", body=document)[0] == 204
    assert everything(running) == before
    assert running.post("/plans", OPS, {"day": 7, "slots": 3}, key="the-plan") == plan


def test_S1_R6_concurrent_requests_keep_the_rules(running):
    publish_libz(running)
    with ThreadPoolExecutor(50) as pool:
        releases = list(pool.map(lambda _: running.post(
            "/releases", FEED, {"package": "libq", "version": "1.0.0", "day": 0})[0], range(50)))
        plans = list(pool.map(lambda _: running.post(
            "/plans", OPS, {"day": 0, "slots": 1})[0], range(50)))
    assert sorted(releases) == [201] + [409] * 49
    assert sorted(plans) == [201] + [409] * 49


def test_S2_R14_yanks_freezes_and_ecosystems_survive_a_kill_and_an_export_import(running):
    named = {"ecosystem": "heron", "package": "libz"}
    for version in ("2.0", "2.1"):
        assert running.post("/releases", FEED, {**named, "version": version, "day": 0})[0] == 201
    scan = {"day": 0, "packages": [{**named, "version": "2.0.0"}]}
    assert running.post("/deployments/d1/scans", SCANNER, scan)[0] == 200
    yank = {**named, "version": "2.1.0", "day": 1}
    first_yank = running.post("/yanks", FEED, yank, key="the-yank")
    assert first_yank == (200, {"yank": {**named, "version": "2.1", "day": 1}})
    freeze = {"deployment_id": "d1", "from": 3, "until": 4, "day": 1}
    assert running.post("/freezes", "token-t1", freeze)[0] == 201

    def seen():
        return [running.send("GET", path, OPS) for path in
                ("/deployments/d1", "/exposures?ecosystem=heron", "/summary")]

    before = seen()
    assert before[0][1]["deployment"]["packages"] == [{**named, "version": "2.0.0"}]
    for restart in ("kill", "import"):
        if restart == "kill":
            running.kill()
            running.start()
        else:
            document = running.send("GET", "/_test/export")[1]
            assert running.send("POST", "/_test/reset", body=reset_body())[0] == 204
            assert running.send("POST", "/_test/import", body=document)[0] == 204
        assert seen() == before, restart
        assert running.post("/yanks", FEED, yank, key="the-yank") == first_yank, restart
        assert running.post("/yanks", FEED, yank)[1]["error"]["code"] == "already_yanked"
