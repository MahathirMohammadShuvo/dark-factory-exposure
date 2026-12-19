"""The shell asks each route how old a request may be and how to read it (S4, D35, D36),
shown with a small stand-in domain."""
import json
from types import SimpleNamespace

from exposure.core import ApiError, Caller
from exposure.journal import Journal
from exposure.server import App


class Fleet:
    def __init__(self):
        self.max_day, self.seen = 0, []

    @classmethod
    def from_reset(cls, body):
        return cls()

    def caller_for_token(self, token):
        return Caller("scanner")


def keep(fleet, caller, params, args):
    fleet.seen.append(args["day"])
    return 200, {"day": args["day"], "read": args.get("read")}


def route(pattern, **more):
    return SimpleNamespace(method="POST", pattern=pattern, roles={"scanner"}, idempotent=True,
                           check_path=lambda *_: None,
                           parse=lambda body, query: {"day": body["day"]}, handle=keep, **more)


def read_by_path(fleet, params, body, query):
    if params["thing"] != "known":
        raise ApiError(422, "validation_failed", "not read for this one")
    return {"day": body["day"], "read": params["thing"]}


ROUTES = [route("/late", oldest_day=lambda fleet: fleet.max_day - 14), route("/strict"),
          route("/read/{thing}", read=read_by_path)]


def service(path):
    app = App(ROUTES, Fleet.from_reset, Journal(str(path)))
    keys = iter(range(1000))

    def post(day, target="/late"):
        reply = app.dispatch("POST", target, "Bearer s", f"k{app.journal.position}-{next(keys)}",
                             json.dumps({"day": day}).encode())
        return reply.status

    return app, post


def test_S4_D35_a_route_says_how_late_it_takes_a_request(tmp_path):
    app, post = service(tmp_path / "journal")
    assert app.dispatch("POST", "/_test/reset", None, None, b"{}").status == 204
    assert post(30) == 200
    assert [post(day) for day in (16, 15, 29, 30)] == [200, 409, 200, 200]
    assert post(29, "/strict") == 409 and post(30, "/strict") == 200
    assert app._state.fleet.max_day == 30            # a late request never raises it
    app.journal.close()
    again, _ = service(tmp_path / "journal")         # replayed: late ones are taken again
    assert again._state.fleet.seen == [30, 16, 29, 30, 30]
    again.journal.close()


def test_S4_D36_a_route_may_read_its_body_by_what_the_path_names(tmp_path):
    app, post = service(tmp_path / "journal")
    assert app.dispatch("POST", "/_test/reset", None, None, b"{}").status == 204
    assert post(1, "/read/known") == 200 and post(1, "/read/other") == 422
    app.journal.close()
    again, _ = service(tmp_path / "journal")
    assert again._state.fleet.seen == [1]
    again.journal.close()
