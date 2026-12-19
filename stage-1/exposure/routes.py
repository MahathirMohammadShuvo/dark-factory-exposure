"""Every endpoint of spec §5–§11: who may call it, how its input is read, what it does.

The HTTP shell runs the check order of §4: token, role, `check_path`, `parse`, repeated key,
`stale_time`, then `handle`, which makes the state checks and the change.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable

from . import planner
from .core import ApiError, Caller
from .domain import (Fleet, check_fields, check_id, check_integer, check_list, check_token,
                     check_windows, invalid)
from .versions import format_version, is_id, is_package_name, parse_version

FEED = frozenset({"feed"})
SCANNER = frozenset({"scanner"})
OPS = frozenset({"ops"})
READERS = frozenset({"ops", "team"})

DEFAULT_LIMIT = 100  # spec §9
MOST_LIMIT = 500
MOST_RANGES = 10  # spec §7
MOST_SLOTS = 1000  # spec §10
_DIGITS = re.compile(r"[0-9]{1,20}")
_SCAN_ROW = frozenset({"package", "version"})


@dataclass(frozen=True)
class Route:
    method: str
    pattern: str
    roles: frozenset[str]
    idempotent: bool
    check_path: Callable[[Fleet, Caller, dict], None]
    parse: Callable[[dict, dict], dict]
    handle: Callable[[Fleet, Caller, dict, dict], tuple[int, dict]]


# ---- path checks -------------------------------------------------------------------------

def no_ids(fleet: Fleet, caller: Caller, params: dict) -> None:
    return None


def known_advisory(fleet: Fleet, caller: Caller, params: dict) -> None:
    fleet.advisory(params["advisory_id"])


def known_deployment(fleet: Fleet, caller: Caller, params: dict) -> None:
    fleet.deployment(params["deployment_id"], caller.team_id if caller.role == "team" else None)


# ---- field readers -----------------------------------------------------------------------

def _day(body: dict) -> int:
    return check_integer(body["day"], "day", 0)


def _package(value: object) -> str:
    if not is_package_name(value):
        raise invalid("package is not a valid name")
    return value


def _version(value: object, name: str = "version"):
    version = parse_version(value)
    if version is None:
        raise invalid(f"{name} is not a version")
    return version


def _ranges(value: object) -> tuple:
    rows = check_list(value, "ranges")
    if not 1 <= len(rows) <= MOST_RANGES:
        raise invalid(f"ranges holds 1 to {MOST_RANGES} ranges")
    ranges = []
    for row in rows:
        check_fields(row, ("introduced", "fixed"), what="a range")
        low = None if row["introduced"] is None else _version(row["introduced"], "introduced")
        high = None if row["fixed"] is None else _version(row["fixed"], "fixed")
        if low is not None and high is not None and not low < high:
            raise invalid("introduced must be older than fixed")
        ranges.append((low, high))
    return tuple(ranges)


# ---- parsers -----------------------------------------------------------------------------

def no_query(body: dict, query: dict) -> dict:
    if query:
        raise invalid("this request takes no query parameters")
    return {}


def parse_token(body: dict, query: dict) -> dict:
    check_fields(body, ("token", "day"), ("role", "team_id"))
    if ("role" in body) == ("team_id" in body):
        raise invalid("name exactly one of role and team_id")
    if "role" in body:
        if body["role"] not in ("feed", "scanner"):
            raise invalid("role is feed or scanner")
        named = {"role": body["role"]}
    else:
        named = {"team_id": check_id(body["team_id"], "team_id")}
    return {"named": named, "token": check_token(body["token"], "token"), "day": _day(body)}


def parse_release(body: dict, query: dict) -> dict:
    check_fields(body, ("package", "version", "day"))
    return {"package": _package(body["package"]), "version": _version(body["version"]),
            "day": _day(body)}


def parse_advisory(body: dict, query: dict) -> dict:
    check_fields(body, ("advisory_id", "package", "ranges", "severity", "likelihood", "day"))
    return {"advisory_id": check_id(body["advisory_id"], "advisory_id"),
            "package": _package(body["package"]),
            "ranges": _ranges(body["ranges"]),
            "severity": check_integer(body["severity"], "severity", 0, 100),
            "likelihood": check_integer(body["likelihood"], "likelihood", 0, 1000),
            "day": _day(body)}


def parse_day(body: dict, query: dict) -> dict:
    check_fields(body, ("day",))
    return {"day": _day(body)}


def parse_scan(body: dict, query: dict) -> dict:
    check_fields(body, ("day", "packages"))
    packages = {}
    for row in check_list(body["packages"], "packages"):
        # Scans are most of a journal: a well-formed row skips the field-by-field check.
        if not (isinstance(row, dict) and row.keys() == _SCAN_ROW):
            check_fields(row, ("package", "version"), what="a package")
        package = _package(row["package"])
        if package in packages:
            raise invalid("a package is listed twice")
        packages[package] = _version(row["version"])
    return {"packages": packages, "day": _day(body)}


def parse_change(body: dict, query: dict) -> dict:
    check_fields(body, ("day",), ("criticality", "windows"))
    if "criticality" not in body and "windows" not in body:
        raise invalid("a change needs criticality or windows")
    args = {"criticality": None, "windows": None, "day": _day(body)}
    if "criticality" in body:
        args["criticality"] = check_integer(body["criticality"], "criticality", 1, 5)
    if "windows" in body:
        args["windows"] = check_windows(body["windows"])
    return args


def parse_plan(body: dict, query: dict) -> dict:
    check_fields(body, ("day", "slots"))
    return {"slots": check_integer(body["slots"], "slots", 0, MOST_SLOTS), "day": _day(body)}


def parse_exposures(body: dict, query: dict) -> dict:
    args: dict = {"deployment_id": None, "after": None, "limit": DEFAULT_LIMIT}
    for name, values in query.items():
        if name not in args:
            raise invalid(f"unknown query parameter {name!r}")
        if len(values) != 1:
            raise invalid(f"{name} is given more than once")
        value = values[0]
        if name == "limit":
            if _DIGITS.fullmatch(value) is None or not 1 <= int(value) <= MOST_LIMIT:
                raise invalid(f"limit is from 1 to {MOST_LIMIT}")
            args["limit"] = int(value)
        elif name == "after":
            parts = value.split("/")
            if len(parts) != 2 or not all(is_id(part) for part in parts):
                raise invalid("after is <deployment_id>/<advisory_id>")
            args["after"] = (parts[0], parts[1])
        else:
            args["deployment_id"] = value
    return args


# ---- handlers ----------------------------------------------------------------------------

def give_token(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    named = args["named"]
    holder = Caller(named["role"]) if "role" in named else Caller("team", named["team_id"])
    fleet.give_token(holder, args["token"])
    return 200, {"token": {**named, "day": args["day"]}}


def release(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    fleet.release(args["package"], args["version"])
    return 201, {"release": {"package": args["package"],
                             "version": format_version(args["version"]), "day": args["day"]}}


def publish(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    advisory = fleet.publish(args["advisory_id"], args["package"], args["ranges"],
                             args["severity"], args["likelihood"], args["day"])
    return 201, {"advisory": advisory.record()}


def flag_exploited(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    advisory = fleet.flag_exploited(params["advisory_id"], args["day"])
    return 200, {"advisory": advisory.record()}


def read_advisory(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    return 200, {"advisory": fleet.advisory(params["advisory_id"]).record()}


def scan(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    deployment = fleet.scan(params["deployment_id"], args["packages"], args["day"])
    return 200, {"deployment": deployment.record()}


def read_deployment(fleet: Fleet, caller: Caller, params: dict,
                    args: dict) -> tuple[int, dict]:
    return 200, {"deployment": fleet.deployment(params["deployment_id"]).record()}


def change(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    deployment = fleet.change(params["deployment_id"], args["criticality"], args["windows"])
    return 200, {"deployment": deployment.record()}


def read_exposures(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    rows, has_more = fleet.exposures_page(
        caller.team_id if caller.role == "team" else None,
        args["deployment_id"], args["after"], args["limit"])
    return 200, {"exposures": rows, "has_more": has_more}


def make_plan(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    day, slots = args["day"], args["slots"]
    if day in fleet.plans:
        raise ApiError(409, "already_planned", f"day {day} already has a plan")
    if "replay" in args:  # a restart or an import: restore the plan already given (D8)
        upgrades = [dict(upgrade) for upgrade in args["replay"]["plan"]["upgrades"]]
    else:
        upgrades = planner.plan(fleet, day, slots)
    fleet.plans[day] = upgrades
    return 201, {"plan": {"day": day, "slots": slots,
                          "upgrades": [dict(upgrade) for upgrade in upgrades]}}


def read_summary(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    return 200, fleet.summary()


ROUTES: list[Route] = [
    Route("POST", "/tokens", OPS, True, no_ids, parse_token, give_token),
    Route("POST", "/releases", FEED, True, no_ids, parse_release, release),
    Route("POST", "/advisories", FEED, True, no_ids, parse_advisory, publish),
    Route("POST", "/advisories/{advisory_id}/exploited", FEED, True, known_advisory, parse_day,
          flag_exploited),
    Route("GET", "/advisories/{advisory_id}", OPS, False, known_advisory, no_query,
          read_advisory),
    Route("POST", "/deployments/{deployment_id}/scans", SCANNER, True, known_deployment,
          parse_scan, scan),
    Route("GET", "/deployments/{deployment_id}", READERS, False, known_deployment, no_query,
          read_deployment),
    Route("POST", "/deployments/{deployment_id}/changes", OPS, True, known_deployment,
          parse_change, change),
    Route("GET", "/exposures", READERS, False, no_ids, parse_exposures, read_exposures),
    Route("POST", "/plans", OPS, True, no_ids, parse_plan, make_plan),
    Route("GET", "/summary", OPS, False, no_ids, no_query, read_summary),
]
