"""Every endpoint of spec §5–§11 and stages 2 to 4 (but acceptances, in `routes_extra`): who
may call it, how its input is read, what it does.

The HTTP shell runs the check order of §4: token, role, `check_path`, `read` (the body and
query), repeated key, `stale_time` (`oldest_day`), then `handle`, which makes the state checks
and the change.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable

from . import planner
from .core import ApiError, Caller
from .domain import (Fleet, Package, Requirement, Version, check_fields, check_id,
                     check_integer, check_list, check_token, check_windows, invalid)
from .versions import ECOSYSTEMS, is_id, is_package_name, order

FEED = frozenset({"feed"})
SCANNER = frozenset({"scanner"})
OPS = frozenset({"ops"})
OPS_OR_TEAM = frozenset({"ops", "team"})

DEFAULT_LIMIT = 100  # spec §9
MOST_LIMIT = 500
MOST_RANGES = 10  # spec §7
MOST_SLOTS = 1000  # spec §10
MOST_REQUIREMENTS = 10  # stage 3
MOST_LATE = 14  # stage 4: how far behind the highest day a scan may be
MOST_DAY_DIGITS = 4300  # no longer number is read from JSON either
_DIGITS = re.compile(r"[0-9]{1,20}")
_SCAN_ROWS = (frozenset({"package", "version"}),
              frozenset({"ecosystem", "package", "version"}))


@dataclass(frozen=True)
class Route:
    method: str
    pattern: str
    roles: frozenset[str]
    idempotent: bool
    check_path: Callable[[Fleet, Caller, dict], None]
    parse: Callable[[dict, dict], dict] | None
    handle: Callable[[Fleet, Caller, dict, dict], tuple[int, dict]]
    # Instead of `parse`, where reading the body needs to know what the path names.
    parse_for: Callable[[Fleet, dict], Callable[[dict, dict], dict]] | None = None
    lateness: int = 0  # how many days behind the highest accepted day a request may be

    def read(self, fleet: Fleet, params: dict, body: dict, query: dict) -> dict:
        parse = self.parse if self.parse_for is None else self.parse_for(fleet, params)
        return parse(body, query)

    def oldest_day(self, fleet: Fleet) -> int:
        """A request with an earlier `day` is `stale_time`."""
        if not self.lateness:
            return fleet.max_day
        return max(fleet.import_floor, fleet.max_day - self.lateness)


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


def _ecosystem(obj: dict) -> str:
    """The ecosystem a body or a row names; without the field it is `plain`."""
    value = obj.get("ecosystem", "plain")
    if value not in ECOSYSTEMS:
        raise invalid("ecosystem is one of " + ", ".join(ECOSYSTEMS))
    return value


def _package(obj: dict) -> Package:
    ecosystem = _ecosystem(obj)
    if not is_package_name(obj["package"]):
        raise invalid("package is not a valid name")
    return ecosystem, obj["package"]


def _version(ecosystem: str, value: object) -> Version:
    """`order` refuses, with 422, anything that is not a version of the ecosystem."""
    return Version(order(ecosystem, value), value)


def _ranges(ecosystem: str, value: object) -> tuple:
    rows = check_list(value, "ranges")
    if not 1 <= len(rows) <= MOST_RANGES:
        raise invalid(f"ranges holds 1 to {MOST_RANGES} ranges")
    ranges = []
    for row in rows:
        ranges.append(_range(ecosystem, row, "a range"))
    return tuple(ranges)


def _range(ecosystem: str, row: object, what: str) -> tuple:
    """(introduced, fixed): each a version of the ecosystem or None, in that order."""
    check_fields(row, ("introduced", "fixed"), what=what)
    low = None if row["introduced"] is None else _version(ecosystem, row["introduced"])
    high = None if row["fixed"] is None else _version(ecosystem, row["fixed"])
    if low is not None and high is not None and not low.key < high.key:
        raise invalid("introduced must be older than fixed")
    return low, high


def _requires(release: Package, value: object) -> tuple:
    rows = check_list(value, "requires")
    if len(rows) > MOST_REQUIREMENTS:
        raise invalid(f"requires holds at most {MOST_REQUIREMENTS} requirements")
    requirements: dict[Package, Requirement] = {}
    for row in rows:
        check_fields(row, ("package", "range"), what="a requirement")
        package = _package({"ecosystem": release[0], "package": row["package"]})
        if package == release:
            raise invalid("a release cannot require its own package")
        if package in requirements:
            raise invalid("a package is required twice")
        requirements[package] = Requirement(package, *_range(release[0], row["range"], "range"))
    return tuple(requirements.values())


def _as_of(value: str) -> int:
    """Digits only; whether the day can be read is for the handler to say."""
    if len(value) > MOST_DAY_DIGITS or not (value.isascii() and value.isdigit()):
        raise invalid("as_of is a day")
    return int(value)


def _scan_entry(ecosystem: object, name: object, text: object) -> tuple[Package, Version]:
    package = _package({"ecosystem": ecosystem, "package": name})
    return package, _version(package[0], text)


# Scans are most of a journal and name the same few thousand releases over and over, so a
# replay reads each entry once. A refused entry raises and so is never held; only strings
# come here, since other JSON values may be unhashable.
_known_scan_entry = lru_cache(maxsize=1 << 14)(_scan_entry)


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


def parse_yank(body: dict, query: dict) -> dict:
    check_fields(body, ("package", "version", "day"), ("ecosystem",))
    package = _package(body)
    return {"package": package, "version": _version(package[0], body["version"]),
            "day": _day(body)}


def parse_release(body: dict, query: dict) -> dict:
    check_fields(body, ("package", "version", "day"), ("ecosystem", "requires"))
    package = _package(body)
    return {"package": package, "version": _version(package[0], body["version"]),
            "requires": _requires(package, body.get("requires", [])), "day": _day(body)}


def parse_advisory(body: dict, query: dict) -> dict:
    check_fields(body, ("advisory_id", "package", "ranges", "severity", "likelihood", "day"),
                 ("ecosystem",))
    package = _package(body)
    return {"advisory_id": check_id(body["advisory_id"], "advisory_id"),
            "package": package,
            "ranges": _ranges(package[0], body["ranges"]),
            "severity": check_integer(body["severity"], "severity", 0, 100),
            "likelihood": check_integer(body["likelihood"], "likelihood", 0, 1000),
            "day": _day(body)}


def parse_day(body: dict, query: dict) -> dict:
    check_fields(body, ("day",))
    return {"day": _day(body)}


def amendment_parser(fleet: Fleet, params: dict) -> Callable[[dict, dict], dict]:
    """An amendment's ranges are read in the ecosystem of the advisory it amends."""
    ecosystem = fleet.advisory(params["advisory_id"]).package[0]

    def parse(body: dict, query: dict) -> dict:
        check_fields(body, ("day",), ("ranges", "severity"))
        if "ranges" not in body and "severity" not in body:
            raise invalid("an amendment needs ranges or severity")
        args = {"ranges": None, "severity": None, "day": _day(body)}
        if "ranges" in body:
            args["ranges"] = _ranges(ecosystem, body["ranges"])
        if "severity" in body:
            args["severity"] = check_integer(body["severity"], "severity", 0, 100)
        return args

    return parse


def parse_flag(body: dict, query: dict) -> dict:
    check_fields(body, ("day",), ("since",))
    day = _day(body)
    since = check_integer(body["since"], "since", 0, day) if "since" in body else None
    return {"since": since, "day": day}


def parse_scan(body: dict, query: dict) -> dict:
    check_fields(body, ("day", "packages"))
    packages = {}
    for row in check_list(body["packages"], "packages"):
        # Scans are most of a journal: a well-formed row skips the field-by-field check.
        if not (isinstance(row, dict) and row.keys() in _SCAN_ROWS):
            check_fields(row, ("package", "version"), ("ecosystem",), what="a package")
        ecosystem, name, text = row.get("ecosystem", "plain"), row["package"], row["version"]
        read = _known_scan_entry if type(ecosystem) is type(name) is type(text) is str \
            else _scan_entry
        package, version = read(ecosystem, name, text)
        if package in packages:
            raise invalid("a package is listed twice")
        packages[package] = version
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


def parse_freeze(body: dict, query: dict) -> dict:
    check_fields(body, ("deployment_id", "from", "until", "day"))
    day = _day(body)
    start = check_integer(body["from"], "from", 0)
    until = check_integer(body["until"], "until", 0)
    if start < day:
        raise invalid("from must be day or later")
    if until < start:
        raise invalid("until must be from or later")
    return {"deployment_id": check_id(body["deployment_id"], "deployment_id"),
            "from": start, "until": until, "day": day}


def parse_as_of(body: dict, query: dict) -> dict:
    """For the read that takes `as_of` and nothing else."""
    if not query:
        return {"as_of": None}
    if list(query) != ["as_of"] or len(query["as_of"]) != 1:
        raise invalid("this request takes only as_of, once")
    return {"as_of": _as_of(query["as_of"][0])}


def _moment_args(args: dict) -> dict:
    """`known` is read only with `as_of` (stage 4, "Reading what was known")."""
    if args["known"] is not None and args["as_of"] is None:
        raise invalid("known goes with as_of")
    return args


def parse_summary(body: dict, query: dict) -> dict:
    args: dict = {"as_of": None, "known": None}
    for name, values in query.items():
        if name not in args:
            raise invalid(f"unknown query parameter {name!r}")
        if len(values) != 1:
            raise invalid(f"{name} is given more than once")
        args[name] = _as_of(values[0])
    return _moment_args(args)


def parse_exposures(body: dict, query: dict) -> dict:
    args: dict = {"deployment_id": None, "after": None, "limit": DEFAULT_LIMIT,
                  "ecosystem": None, "as_of": None, "known": None}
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
        elif name in ("as_of", "known"):
            args[name] = _as_of(value)
        elif name == "ecosystem":
            if value not in ECOSYSTEMS:
                raise invalid("ecosystem is one of " + ", ".join(ECOSYSTEMS))
            args["ecosystem"] = value
        else:
            args["deployment_id"] = value
    return _moment_args(args)


# ---- handlers ----------------------------------------------------------------------------

def give_token(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    named = args["named"]
    holder = Caller(named["role"]) if "role" in named else Caller("team", named["team_id"])
    fleet.give_token(holder, args["token"])
    return 200, {"token": {**named, "day": args["day"]}}


def _release_record(package: Package, version: Version, day: int) -> dict:
    return {"ecosystem": package[0], "package": package[1], "version": version.text, "day": day}


def release(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    fleet.release(args["package"], args["version"], args["requires"])
    record = _release_record(args["package"], args["version"], args["day"])
    record["requires"] = [requirement.record() for requirement in args["requires"]]
    return 201, {"release": record}


def yank(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    released = fleet.yank(args["package"], args["version"])
    return 200, {"yank": _release_record(args["package"], released, args["day"])}


def freeze(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    fleet.freeze(args["deployment_id"], caller.team_id if caller.role == "team" else None,
                 args["from"], args["until"])
    return 201, {"freeze": {name: args[name]
                            for name in ("deployment_id", "from", "until", "day")}}


def publish(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    advisory = fleet.publish(args["advisory_id"], args["package"], args["ranges"],
                             args["severity"], args["likelihood"], args["day"])
    return 201, {"advisory": advisory.record()}


def flag_exploited(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    advisory = fleet.flag_exploited(params["advisory_id"], args["day"], args["since"])
    return 200, {"advisory": advisory.record()}


def amend(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    advisory = fleet.amend(params["advisory_id"], args["ranges"], args["severity"],
                           args["day"])
    return 200, {"advisory": advisory.record()}


def withdraw(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    advisory = fleet.withdraw(params["advisory_id"], args["day"])
    return 200, {"advisory": advisory.record()}


def read_advisory(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    return 200, {"advisory": fleet.advisory(params["advisory_id"]).record()}


def scan(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    deployment = fleet.scan(params["deployment_id"], args["packages"], args["day"])
    return 200, {"deployment": deployment.record()}


def _readable(fleet: Fleet, as_of: int, known: int | None = None) -> None:
    """`as_of` is a day the history holds (stage 3, "Reading the past"), and `known` a day
    from then on whose knowledge it holds (stage 4)."""
    if not fleet.history.floor <= as_of <= fleet.max_day:
        raise invalid(f"as_of is from {fleet.history.floor} to {fleet.max_day}")
    if known is not None and not max(as_of, fleet.import_floor) <= known <= fleet.max_day:
        raise invalid(f"known is from {max(as_of, fleet.import_floor)} to {fleet.max_day}")


def read_deployment(fleet: Fleet, caller: Caller, params: dict,
                    args: dict) -> tuple[int, dict]:
    if args["as_of"] is not None:
        _readable(fleet, args["as_of"])
        return 200, {"deployment": fleet.deployment_at(params["deployment_id"], args["as_of"])}
    return 200, {"deployment": fleet.deployment(params["deployment_id"]).record()}


def change(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    deployment = fleet.change(params["deployment_id"], args["criticality"], args["windows"],
                              args["day"])
    return 200, {"deployment": deployment.record()}


def read_exposures(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    team_id = caller.team_id if caller.role == "team" else None
    filters = (args["deployment_id"], args["after"], args["limit"], args["ecosystem"])
    if args["as_of"] is None:
        rows, has_more = fleet.exposures_page(team_id, *filters)
    else:
        _readable(fleet, args["as_of"], args["known"])
        rows, has_more = fleet.exposures_at(args["as_of"], args["known"], team_id, *filters)
    return 200, {"exposures": rows, "has_more": has_more}


def make_plan(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    day, slots = args["day"], args["slots"]
    if day in fleet.plans:
        raise ApiError(409, "already_planned", f"day {day} already has a plan")
    if "replay" in args:  # a restart or an import: restore the plan already given (D8)
        # A plan given by the stage-1 service names no ecosystem: its packages are plain.
        upgrades = [{"ecosystem": "plain", **upgrade}
                    for upgrade in args["replay"]["plan"]["upgrades"]]
    else:
        upgrades = planner.plan(fleet, day, slots)
    fleet.plans[day] = upgrades
    return 201, {"plan": {"day": day, "slots": slots,
                          "upgrades": [dict(upgrade) for upgrade in upgrades]}}


def read_summary(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    if args["as_of"] is None:
        return 200, fleet.summary()
    _readable(fleet, args["as_of"], args["known"])
    return 200, fleet.summary_at(args["as_of"], args["known"])


ROUTES: list[Route] = [
    Route("POST", "/tokens", OPS, True, no_ids, parse_token, give_token),
    Route("POST", "/releases", FEED, True, no_ids, parse_release, release),
    Route("POST", "/yanks", FEED, True, no_ids, parse_yank, yank),
    Route("POST", "/freezes", OPS_OR_TEAM, True, no_ids, parse_freeze, freeze),
    Route("POST", "/advisories", FEED, True, no_ids, parse_advisory, publish),
    Route("POST", "/advisories/{advisory_id}/exploited", FEED, True, known_advisory, parse_flag,
          flag_exploited),
    Route("POST", "/advisories/{advisory_id}/amendments", FEED, True, known_advisory, None,
          amend, parse_for=amendment_parser),
    Route("POST", "/advisories/{advisory_id}/withdrawal", FEED, True, known_advisory, parse_day,
          withdraw),
    Route("GET", "/advisories/{advisory_id}", OPS, False, known_advisory, no_query,
          read_advisory),
    Route("POST", "/deployments/{deployment_id}/scans", SCANNER, True, known_deployment,
          parse_scan, scan, lateness=MOST_LATE),
    Route("GET", "/deployments/{deployment_id}", OPS_OR_TEAM, False, known_deployment, parse_as_of,
          read_deployment),
    Route("POST", "/deployments/{deployment_id}/changes", OPS, True, known_deployment,
          parse_change, change),
    Route("GET", "/exposures", OPS_OR_TEAM, False, no_ids, parse_exposures, read_exposures),
    Route("POST", "/plans", OPS, True, no_ids, parse_plan, make_plan),
    Route("GET", "/summary", OPS, False, no_ids, parse_summary, read_summary),
]
