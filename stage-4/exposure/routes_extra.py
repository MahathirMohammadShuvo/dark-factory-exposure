"""`POST /acceptances` (stage 4, "Accepted risk"; D40): a team, for its own deployments, or
ops accepts the risk of an open exposure until a day.

The check order is the shell's (§4): the body here, then the key and `stale_time`, then the
state checks in `accept`, the unknown deployment first (D18).
"""
from __future__ import annotations

from .acceptances import Acceptances
from .core import ApiError, Caller
from .domain import Fleet, check_fields, check_id, check_integer
from .routes import OPS_OR_TEAM, Route, no_ids


def parse_acceptance(body: dict, query: dict) -> dict:
    check_fields(body, ("deployment_id", "advisory_id", "until", "day"))
    day = check_integer(body["day"], "day", 0)
    return {"deployment_id": check_id(body["deployment_id"], "deployment_id"),
            "advisory_id": check_id(body["advisory_id"], "advisory_id"),
            "until": check_integer(body["until"], "until", day), "day": day}


def accept(fleet: Fleet, caller: Caller, params: dict, args: dict) -> tuple[int, dict]:
    deployment_id, advisory_id = args["deployment_id"], args["advisory_id"]
    team = caller.team_id if caller.role == "team" else None
    deployment = fleet.deployment(deployment_id, team)
    if advisory_id not in deployment.exposures:       # open now; unknown advisories too
        raise ApiError(409, "not_exposed",
                       "the deployment has no open exposure to that advisory")
    store = getattr(fleet, "acceptances", None)
    if store is None:                                 # until the fleet makes its own
        store = fleet.acceptances = Acceptances()
    store.add(deployment_id, advisory_id, args["day"], args["until"])
    return 201, {"acceptance": {"deployment_id": deployment_id, "advisory_id": advisory_id,
                                "from": args["day"], "until": args["until"]}}


ROUTES: list[Route] = [
    Route("POST", "/acceptances", OPS_OR_TEAM, True, no_ids, parse_acceptance, accept),
]
