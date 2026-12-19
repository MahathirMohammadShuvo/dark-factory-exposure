"""Black-box contract suite for exposure stage 1 (S1-W3).

Written from `spec/stage-1.md` only, not from the implementation or the shipped checks.
Runs against any base URL:

    python -m pytest stage-1/tests/contract -p no:cacheprovider --base-url http://127.0.0.1:8080

Optional: set EXPOSURE_RESTART_CMD to a shell command that kills the service with no chance to
shut down and starts it again (e.g. `docker kill c && docker start c`); restart checks skip
without it.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, os.path.dirname(__file__))
from cutil import FEED, OPS, SCANNER, Caller, do_reset, fleet_body, team_token  # noqa: E402


def pytest_addoption(parser):
    parser.addoption("--base-url", default=os.environ.get("EXPOSURE_URL", "http://127.0.0.1:8080"))
    parser.addoption("--stage1-url", default=None,
                     help="a running stage-1 service, for the stage-1 import checks")
    parser.addoption("--stage2-url", default=None,
                     help="a running stage-2 service, for the stage-2 import checks")
    parser.addoption("--stage3-url", default=None,
                     help="a running stage-3 service, for the stage-3 import checks")


@pytest.fixture(scope="session")
def base_url(request):
    url = request.config.getoption("--base-url").rstrip("/")
    deadline = time.monotonic() + 60
    while True:
        try:
            if httpx.get(f"{url}/health", timeout=2).status_code == 200:
                return url
        except httpx.HTTPError:
            pass
        if time.monotonic() > deadline:
            pytest.exit(f"no healthy service at {url}")
        time.sleep(0.25)


@pytest.fixture
def http(base_url):
    with httpx.Client(base_url=base_url, timeout=10) as client:
        yield client


@pytest.fixture
def svc(http):
    """Reset to the small fleet and hand out a caller per role."""
    r = do_reset(http, fleet_body())
    assert r.status_code == 204, r.text
    return SimpleNamespace(http=http, feed=Caller(http, FEED), scanner=Caller(http, SCANNER),
                           ops=Caller(http, OPS), t1=Caller(http, team_token("t1")),
                           t2=Caller(http, team_token("t2")), anon=Caller(http, None),
                           caller=lambda tok: Caller(http, tok))


@pytest.fixture
def restart(base_url):
    cmd = os.environ.get("EXPOSURE_RESTART_CMD")
    if not cmd:
        pytest.skip("EXPOSURE_RESTART_CMD not set")

    def _restart():
        subprocess.run(cmd, shell=True, check=True, capture_output=True)
        deadline = time.monotonic() + 60
        while True:
            try:
                if httpx.get(f"{base_url}/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            assert time.monotonic() < deadline, "no /health within 60 s of restart"
            time.sleep(0.2)
    return _restart
