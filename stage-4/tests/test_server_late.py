"""The shell's day check for late scans (S4, D35), with a small stand-in domain."""
import json
from types import SimpleNamespace

from exposure.core import Caller
from exposure.journal import Journal
from exposure.server import SCANS, App


class Fleet:
    late_days = 14

    def __init__(self):
        self.max_day, self.import_floor, self.seen = 0, 0, []

    @classmethod
    def from_reset(cls, body):
        return cls()

    def caller_for_token(self, token):
        return Caller("scanner")


def keep(fleet, caller, params, args):
    fleet.seen.append(args["day"])
    return 200, {"day": args["day"]}


def route(pattern):
    return SimpleNamespace(method="POST", pattern=pattern, roles={"scanner"}, idempotent=True,
                           check_path=lambda *_: None,
                           parse=lambda body, query: {"day": body["day"]}, handle=keep)


ROUTES = [route(SCANS), route("/other")]


def service(tmp_path):
    app = App(ROUTES, Fleet.from_reset, Journal(str(tmp_path / "journal")))
    assert app.dispatch("POST", "/_test/reset", None, None, b"{}").status == 204
    keys = iter(range(1000))

    def post(day, path="/deployments/d/scans"):
        return app.dispatch("POST", path, "Bearer s", f"k{next(keys)}",
                            json.dumps({"day": day}).encode()).status

    return app, post


def test_S4_D35_a_scan_may_be_fourteen_days_late_and_nothing_else_may(tmp_path):
    app, post = service(tmp_path)
    assert post(30) == 200
    assert [post(day) for day in (16, 15, 29, 30)] == [200, 409, 200, 200]
    assert post(29, "/other") == 409 and post(30, "/other") == 200
    assert app._state.fleet.max_day == 30            # a late scan never raises it
    assert post(31) == 200 and post(16) == 409
    app.journal.close()


def test_S4_R13_a_late_scan_never_reaches_behind_an_import(tmp_path):
    app, post = service(tmp_path)
    assert post(30) == 200
    app._state.fleet.import_floor = 25
    assert [post(day) for day in (24, 25)] == [409, 200]
    app.journal.close()


def test_S4_D35_a_domain_without_late_scans_takes_none(tmp_path, monkeypatch):
    monkeypatch.setattr(Fleet, "late_days", 0)
    app, post = service(tmp_path)
    assert post(30) == 200 and post(29) == 409
    app.journal.close()
