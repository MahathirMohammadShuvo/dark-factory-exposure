"""Accepted risk (S4, D40, D41): the store, and POST /acceptances through the shell."""
import json

import pytest

from exposure.acceptances import Acceptances
from exposure.domain import Fleet
from exposure.journal import Journal
from exposure.routes import ROUTES
from exposure.server import App


def test_S4_D41_the_highest_until_covering_the_day():
    store = Acceptances()
    assert store.accepted_until("d1", "A1", 0) is None
    store.add("d1", "A1", 5, 9)
    store.add("d1", "A1", 7, 20)
    store.add("d1", "A1", 30, 30)
    assert [store.accepted_until("d1", "A1", day) for day in (4, 5, 6, 7, 9, 10, 20, 21, 30)] \
        == [None, 9, 9, 20, 20, 20, 20, None, 30]
    assert store.accepted_until("d1", "A2", 7) is None
    assert store.accepted_until("d2", "A1", 7) is None
    store.add("d2", "A1", 6, 8)
    assert sorted(store.accepted_on(7)) == [("d1", "A1", 20), ("d2", "A1", 8)]
    assert store.accepted_on(25) == []


class Service:
    """d1 (team t1) exposed to A1 from day 2; d2 (team t2) not exposed."""

    def __init__(self, path):
        self.path, self.keys = path, 0
        self.app = App(ROUTES, Fleet.from_reset, Journal(str(path)))
        ok = lambda reply: reply[0] in (200, 201, 204)
        assert ok(self.post("/_test/reset", None, {
            "teams": [{"team_id": "t1", "token": "t1"}, {"team_id": "t2", "token": "t2"}],
            "deployments": [{"deployment_id": f"d{n}", "team_id": f"t{n}", "criticality": 3,
                             "windows": [0]} for n in (1, 2)],
            "feed_token": "feed", "scanner_token": "scanner", "ops_token": "ops"}))
        for version in ("1.0.0", "1.1.0"):
            assert ok(self.post("/releases", "feed",
                                {"package": "libz", "version": version, "day": 0}))
        assert ok(self.post("/advisories", "feed", {
            "advisory_id": "A1", "package": "libz",
            "ranges": [{"introduced": None, "fixed": "1.1.0"}],
            "severity": 50, "likelihood": 1, "day": 1}))
        assert ok(self.post("/deployments/d1/scans", "scanner", {
            "day": 2, "packages": [{"package": "libz", "version": "1.0.0"}]}))

    def post(self, path, token, body, key=None):
        self.keys += 1
        reply = self.app.dispatch("POST", path, token and f"Bearer {token}",
                                  f"k{self.keys}" if key is None else key,
                                  json.dumps(body).encode())
        return reply.status, json.loads(reply.body) if reply.body else None

    def accept(self, token="t1", key=None, **changes):
        body = {"deployment_id": "d1", "advisory_id": "A1", "until": 40, "day": 12, **changes}
        return self.post("/acceptances", token, body, key)

    def code(self, **changes):
        status, body = self.accept(**changes)
        return status, body["error"]["code"]

    def restart(self):
        self.app.journal.close()
        self.app = App(ROUTES, Fleet.from_reset, Journal(str(self.path)))

    def store(self):
        return self.app._state.fleet.acceptances


@pytest.fixture
def service(tmp_path):
    made = Service(tmp_path / "journal")
    yield made
    made.app.journal.close()


def test_S4_D40_a_team_or_ops_accepts_an_open_exposure(service):
    wanted = {"acceptance": {"deployment_id": "d1", "advisory_id": "A1", "from": 12,
                             "until": 40}}
    assert service.accept() == (201, wanted)
    assert service.accept(token="ops", until=12) == (
        201, {"acceptance": {**wanted["acceptance"], "until": 12}})
    assert service.store().accepted_until("d1", "A1", 12) == 40


def test_S4_D40_who_may_not_and_what_is_not_exposed(service):
    for token in ("feed", "scanner"):
        assert service.code(token=token) == (403, "forbidden")
    assert service.code(token="t2") == (404, "not_found")          # another team's
    assert service.code(deployment_id="none") == (404, "not_found")
    assert service.code(advisory_id="A9") == (409, "not_exposed")  # unknown advisory
    assert service.code(token="ops", deployment_id="d2") == (409, "not_exposed")


@pytest.mark.parametrize("changes", [
    {"until": 11}, {"until": "40"}, {"until": 40.0}, {"until": True}, {"day": -1},
    {"deployment_id": "a b"}, {"advisory_id": 7}, {"advisory_id": ""}, {"extra": 1}])
def test_S4_D40_a_bad_body_is_422(service, changes):
    assert service.code(**changes) == (422, "validation_failed")


def test_S4_D40_a_missing_field_is_422(service):
    for gone in ("deployment_id", "advisory_id", "until", "day"):
        body = {"deployment_id": "d1", "advisory_id": "A1", "until": 40, "day": 12}
        del body[gone]
        status, answer = service.post("/acceptances", "ops", body)
        assert (status, answer["error"]["code"]) == (422, "validation_failed"), gone


def test_S4_D40_the_order_is_body_then_stale_then_state(service):
    assert service.accept(day=20, until=30)[0] == 201                # the highest day is 20
    assert service.code(deployment_id="none", day=5, until=4) == (422, "validation_failed")
    assert service.code(deployment_id="none", day=5) == (409, "stale_time")
    assert service.code(deployment_id="none", day=20) == (404, "not_found")


def test_S4_D40_a_repeat_returns_the_first_answer_and_adds_nothing(service):
    first = service.accept(key="again")
    refused = service.accept(key="no", advisory_id="A9")
    assert service.accept(key="again") == first
    assert service.accept(key="no", advisory_id="A9") == refused
    assert service.code(key="again", until=50) == (409, "idempotency_key_reuse")
    assert service.store().accepted_on(12) == [("d1", "A1", 40)]
    service.restart()
    assert service.accept(key="again") == first
    assert service.store().accepted_on(12) == [("d1", "A1", 40)]


def test_S4_D40_acceptances_survive_a_transfer(service):
    service.accept()
    exported = service.app.dispatch("GET", "/_test/export", None, None, b"").body
    service.accept(until=60)
    assert service.post("/_test/import", None, json.loads(exported))[0] == 204
    assert service.store().accepted_on(12) == [("d1", "A1", 40)]
