"""Calls the route table in the order of spec §4, without the HTTP shell.

Holds no tests itself; the domain and planner tests use it.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, unquote, urlsplit

from exposure.core import ApiError
from exposure.domain import Fleet
from exposure.routes import ROUTES
from exposure.routes_extra import ROUTES as EXTRA_ROUTES

FEED, SCANNER, OPS = "feed-token", "scanner-token", "ops-token"


def reset_body(*deployments, teams=("t1", "t2")) -> dict:
    """A reset body; each deployment is (id, team, criticality, windows)."""
    rows = deployments or (("d1", "t1", 3, [0]), ("d2", "t2", 5, [0, 3]),
                           ("d3", "t1", 1, [0, 1, 2, 3, 4, 5, 6]))
    return {
        "teams": [{"team_id": team, "token": f"token-{team}"} for team in teams],
        "deployments": [{"deployment_id": d, "team_id": t, "criticality": c, "windows": w}
                        for d, t, c, w in rows],
        "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS,
    }


def match(method: str, path: str):
    for route in (*ROUTES, *EXTRA_ROUTES):
        pattern = re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", route.pattern)
        found = re.fullmatch(pattern, path)
        if route.method == method and found:
            return route, {name: unquote(value) for name, value in found.groupdict().items()}
    raise ApiError(404, "not_found")


class Service:
    def __init__(self, *deployments, **kwargs):
        self.fleet = Fleet.from_reset(reset_body(*deployments, **kwargs))

    def call(self, token: str, method: str, url: str, body=None):
        """(status, answer) as the shell would give them, retries aside."""
        parts = urlsplit(url)
        try:
            route, params = match(method, parts.path)
            caller = self.fleet.caller_for_token(token)
            if caller is None:
                raise ApiError(401, "unauthenticated")
            if caller.role not in route.roles:
                raise ApiError(403, "forbidden")
            route.check_path(self.fleet, caller, params)
            args = route.read(self.fleet, params, body,
                              parse_qs(parts.query, keep_blank_values=True))
            day = args.get("day")
            if day is not None and day < route.oldest_day(self.fleet):
                raise ApiError(409, "stale_time")
            status, answer = route.handle(self.fleet, caller, params, args)
        except ApiError as error:
            return error.status, {"error": {"code": error.code, "message": error.message}}
        if day is not None:
            self.fleet.max_day = max(self.fleet.max_day, day)
        return status, answer

    def ok(self, token: str, method: str, url: str, body=None) -> dict:
        status, answer = self.call(token, method, url, body)
        assert status in (200, 201), (status, answer)
        return answer

    def refused(self, token: str, method: str, url: str, body=None) -> tuple[int, str]:
        status, answer = self.call(token, method, url, body)
        assert "error" in answer, (status, answer)
        return status, answer["error"]["code"]

    # ---- shorthands --------------------------------------------------------------------

    def release(self, version: str, package: str = "libz", day: int = 0) -> None:
        self.ok(FEED, "POST", "/releases",
                {"package": package, "version": version, "day": day})

    def advise(self, advisory_id: str = "A1", package: str = "libz",
               ranges=(("1.0.0", "1.2.0"),), severity: int = 75, day: int = 0,
               likelihood: int = 100) -> dict:
        return self.ok(FEED, "POST", "/advisories", {
            "advisory_id": advisory_id, "package": package,
            "ranges": [{"introduced": low, "fixed": high} for low, high in ranges],
            "severity": severity, "likelihood": likelihood, "day": day})["advisory"]

    def flag(self, advisory_id: str = "A1", day: int = 0) -> None:
        self.ok(FEED, "POST", f"/advisories/{advisory_id}/exploited", {"day": day})

    def scan(self, deployment_id: str, day: int = 0, **running: str) -> dict:
        packages = [{"package": p, "version": v} for p, v in running.items()]
        return self.ok(SCANNER, "POST", f"/deployments/{deployment_id}/scans",
                       {"day": day, "packages": packages})["deployment"]

    def plan(self, day: int = 0, slots: int = 10) -> list[tuple[str, str, str]]:
        answer = self.ok(OPS, "POST", "/plans", {"day": day, "slots": slots})["plan"]
        assert (answer["day"], answer["slots"]) == (day, slots)
        return [(u["deployment_id"], u["package"], u["version"]) for u in answer["upgrades"]]

    def exposures(self, query: str = "", token: str = OPS) -> list[dict]:
        return self.ok(token, "GET", "/exposures" + query)["exposures"]

    def summary(self) -> dict:
        return self.ok(OPS, "GET", "/summary")
