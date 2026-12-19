"""The HTTP shell, driven over sockets with a small stand-in domain.

Names carry the requirement IDs of REQUIREMENTS.md that each test proves.
"""
import gzip
import hashlib
import http.client
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable

from exposure.core import ApiError, Caller
from exposure.journal import Journal
from exposure.server import App, Server


# ---- the stand-in domain: notes that callers add, and a decision taken once a day -------

class History:
    floor = 0


class Fleet:
    import_floor = 0

    def __init__(self, tokens):
        self.history = History()
        self.tokens = tokens
        self.max_day = 0
        self.notes = []
        self.decisions = {}
        self.decided = 0      # how often a decision was actually taken

    @classmethod
    def from_reset(cls, body):
        if set(body) != {"tokens"}:
            raise ApiError(422, "validation_failed", "bad reset")
        return cls(dict(body["tokens"]))

    def caller_for_token(self, token):
        who = self.tokens.get(token)
        if who is None:
            return None
        return Caller("team", who[5:]) if who.startswith("team:") else Caller(who)


@dataclass(frozen=True)
class Route:
    method: str
    pattern: str
    roles: frozenset
    idempotent: bool
    check_path: Callable
    parse: Callable
    handle: Callable


def anything(fleet, caller, params):
    pass


def known_box(fleet, caller, params):
    if params["box_id"] != "b1":
        raise ApiError(404, "not_found", "no such box")


def parse_note(body, query):
    if set(body) != {"text", "day"} or not isinstance(body["text"], str) \
            or type(body["day"]) is not int:
        raise ApiError(422, "validation_failed", "text and day")
    return dict(body)


def add_note(fleet, caller, params, args):
    if args["text"] in fleet.notes:
        raise ApiError(409, "already_noted", "")
    fleet.notes.append(args["text"])
    return 201, {"note": {"text": args["text"], "number": len(fleet.notes)}}


def parse_day(body, query):
    return {"day": body["day"]}


def decide(fleet, caller, params, args):
    day = args["day"]
    if "replay" in args:
        choice = args["replay"]["choice"]
    else:
        fleet.decided += 1
        choice = len(fleet.notes)
    fleet.decisions[day] = choice
    return 201, {"choice": choice}


def read_notes(fleet, caller, params, args):
    return 200, {"notes": fleet.notes, "day": fleet.max_day,
                 "decisions": sorted(fleet.decisions.items())}


FEED = frozenset({"feed"})
ROUTES = [
    Route("POST", "/boxes/{box_id}/notes", FEED, True, known_box, parse_note, add_note),
    Route("POST", "/decisions", frozenset({"ops"}), True, anything, parse_day, decide),
    Route("GET", "/notes", frozenset({"ops", "team"}), False, anything,
          lambda body, query: {}, read_notes),
]
RESET = {"tokens": {"f": "feed", "o": "ops", "t": "team:t1", "s": "scanner"}}
NOTES = "/boxes/b1/notes"


class Service:
    """The app on a free port, over a journal that outlives it."""

    def __init__(self, path):
        self.app = App(ROUTES, Fleet.from_reset, Journal(path))
        self.server = Server(("127.0.0.1", 0), self.app)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.05,))
        self.thread.start()
        self.port = self.server.server_address[1]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.app.journal.close()

    def call(self, method, path, body=None, token=None, key=None, raw=None, connection=None):
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if key is not None:
            headers["Idempotency-Key"] = key
        if body is not None:
            raw = json.dumps(body).encode()
        owned = connection is None
        connection = connection or http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request(method, path, body=raw, headers=headers)
        response = connection.getresponse()
        data = response.read()
        if owned:
            connection.close()
        return response.status, json.loads(data) if data else None


class ServerCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "journal.jsonl")
        self.service = Service(self.path)
        self.addCleanup(lambda: self.service.stop())
        self.assertEqual(self.call("POST", "/_test/reset", RESET)[0], 204)

    def call(self, *args, **kwargs):
        return self.service.call(*args, **kwargs)

    def note(self, text, day=0, key=None, token="f", path=NOTES):
        return self.call("POST", path, {"text": text, "day": day}, token=token,
                         key=text if key is None else key)

    def notes(self):
        return self.call("GET", "/notes", token="o")[1]

    def restart(self):
        self.service.stop()
        self.service = Service(self.path)

    def assertError(self, got, status, code):
        self.assertEqual((got[0], got[1]["error"]["code"]), (status, code), got)
        self.assertIsInstance(got[1]["error"]["message"], str)


class CheckOrder(ServerCase):
    def test_r14_health_needs_no_token(self):
        self.assertEqual(self.call("GET", "/health")[0], 200)

    def test_r15_unknown_route_or_method_is_404(self):
        for method, path in (("GET", "/nothing"), ("PUT", "/notes"), ("DELETE", NOTES),
                             ("BREW", "/notes"), ("GET", "/_test/reset"), ("GET", "/notes/")):
            self.assertError(self.call(method, path, token="o"), 404, "not_found")

    def test_r18_token_then_role(self):
        for token in (None, "nobody", ""):
            self.assertError(self.call("GET", "/notes", token=token), 401, "unauthenticated")
        self.assertError(self.call("GET", "/notes", token="f"), 403, "forbidden")
        self.assertEqual(self.call("GET", "/notes", token="t")[0], 200)

    def test_r16_token_before_role_before_path_before_body(self):
        bad = "/boxes/none/notes"
        self.assertError(self.call("POST", bad, raw=b"{", key="k"), 401, "unauthenticated")
        self.assertError(self.call("POST", bad, raw=b"{", key="k", token="o"), 403, "forbidden")
        self.assertError(self.call("POST", bad, raw=b"{", key="k", token="f"), 404, "not_found")
        self.assertError(self.call("POST", NOTES, raw=b"{", key="k2", token="f"),
                         422, "validation_failed")

    def test_r15_r16_bodies_that_are_not_objects_are_422(self):
        for number, raw in enumerate((b"", b"{", b"[]", b"1", b"null", b"\xff", b'{"day":NaN}',
                                      b'{"day":1e999}', b"[" * 100000,
                                      b'{"day":' + b"9" * 6000 + b"}")):
            self.assertError(self.call("POST", NOTES, raw=raw, token="f", key=f"k{number}"),
                             422, "validation_failed")

    def test_r34_the_key_must_have_1_to_200_characters(self):
        for key in (None, "", "k" * 201):
            self.assertError(self.call("POST", NOTES, {"text": "a", "day": 0}, token="f",
                                       key=key), 422, "validation_failed")
        self.assertEqual(self.note("a", key="k" * 200)[0], 201)

    def test_r10_stale_day_changes_nothing_and_refusals_do_not_raise_the_day(self):
        self.assertEqual(self.note("a", day=5)[0], 201)
        self.assertError(self.note("b", day=4), 409, "stale_time")
        self.assertError(self.note("a", day=9, key="again"), 409, "already_noted")
        self.assertEqual(self.notes(), {"notes": ["a"], "day": 5, "decisions": []})
        self.assertEqual(self.note("c", day=5)[0], 201)

    def test_r16_stale_time_is_checked_before_state(self):
        self.note("a", day=5)
        self.assertError(self.note("a", day=4, key="new"), 409, "stale_time")


class Retries(ServerCase):
    def test_r35_a_repeat_returns_the_first_response_and_changes_nothing(self):
        first = self.note("a")
        self.assertEqual(first, (201, {"note": {"text": "a", "number": 1}}))
        self.note("b")
        self.assertEqual(self.note("a"), first)
        self.assertEqual(self.notes()["notes"], ["a", "b"])

    def test_r35_the_same_body_written_differently_is_the_same_body(self):
        first = self.note("a")
        raw = b'{ "day" : 0,\n "text" : "a" }'
        self.assertEqual(self.call("POST", NOTES, raw=raw, token="f", key="a"), first)

    def test_r35_another_body_or_path_is_a_reuse(self):
        self.note("a", key="k")
        self.assertError(self.note("b", key="k"), 409, "idempotency_key_reuse")
        self.assertError(self.note("a", day=1, key="k"), 409, "idempotency_key_reuse")
        self.assertEqual(self.notes(), {"notes": ["a"], "day": 0, "decisions": []})
        self.assertEqual(self.note("a", key="k")[0], 201)     # the first stays recorded

    def test_r35_refusals_are_repeated_too(self):
        self.note("a", day=3)
        stale = self.note("b", day=1, key="stale")
        taken = self.note("a", day=3, key="taken")
        missing = self.note("z", path="/boxes/none/notes", key="missing")
        for got, again in ((stale, self.note("b", day=1, key="stale")),
                           (taken, self.note("a", day=3, key="taken")),
                           (missing, self.note("z", path="/boxes/none/notes", key="missing"))):
            self.assertEqual(got, again)
        invalid = self.call("POST", NOTES, {"text": 1}, token="f", key="invalid")
        self.assertEqual(self.call("POST", NOTES, {"text": 1}, token="f", key="invalid"), invalid)
        self.assertError(self.note("new", key="invalid"), 409, "idempotency_key_reuse")

    def test_r35_a_repeat_is_recognised_before_stale_time(self):
        first = self.note("a", day=1)
        self.note("b", day=8)
        self.assertEqual(self.note("a", day=1), first)

    def test_r35_keys_belong_to_the_caller(self):
        self.note("a", key="k")
        status, body = self.call("POST", "/decisions", {"day": 0}, token="o", key="k")
        self.assertEqual((status, body), (201, {"choice": 1}))

    def test_r6_r35_concurrent_repeats_apply_once(self):
        with ThreadPoolExecutor(50) as pool:
            got = list(pool.map(lambda _: self.note("a"), range(200)))
        self.assertEqual({json.dumps(one) for one in got}, {json.dumps(got[0])})
        self.assertEqual(got[0][0], 201)
        self.assertEqual(self.notes()["notes"], ["a"])

    def test_r8_fifty_callers_on_kept_alive_connections(self):
        def client(number):
            connection = http.client.HTTPConnection("127.0.0.1", self.service.port, timeout=10)
            statuses = []
            for turn in range(10):
                statuses.append(self.call("POST", NOTES, {"text": f"{number}-{turn}", "day": 0},
                                          token="f", key=f"{number}-{turn}",
                                          connection=connection)[0])
            connection.close()
            return statuses

        with ThreadPoolExecutor(50) as pool:
            got = list(pool.map(client, range(50)))
        self.assertEqual(got, [[201] * 10] * 50)
        self.assertEqual(len(self.notes()["notes"]), 500)


class FilledCase(ServerCase):
    """A service with accepted and refused writes to carry over a restart or a transfer."""

    def fill(self):
        self.answers = [self.note("a", day=2), self.note("a", day=2, key="taken"),
                        self.call("POST", "/decisions", {"day": 3}, token="o", key="d")]
        self.note("b", day=4)
        self.seen = self.notes()

    def same(self):
        self.assertEqual(self.notes(), self.seen)
        self.assertEqual([self.note("a", day=2), self.note("a", day=2, key="taken"),
                          self.call("POST", "/decisions", {"day": 3}, token="o", key="d")],
                         self.answers)
        self.assertError(self.note("c", day=3), 409, "stale_time")
        self.assertEqual(self.service.app._state.fleet.decided, 0)    # restored, not retaken


class Durability(FilledCase):
    def test_r9_r35_state_and_responses_survive_a_restart(self):
        self.fill()
        self.restart()
        self.same()

    def test_r9_a_half_written_last_line_is_dropped(self):
        self.fill()
        self.service.stop()
        with open(self.path, "ab") as file:
            file.write(b'{"kind":"requ')
        self.service = Service(self.path)
        self.same()
        self.assertEqual(self.note("after", day=4)[0], 201)     # and appending works again
        self.restart()
        self.assertIn("after", self.notes()["notes"])

    def test_r17_reset_replaces_everything_and_survives_a_restart(self):
        self.fill()
        self.assertEqual(self.call("POST", "/_test/reset", RESET)[0], 204)
        self.restart()
        self.assertEqual(self.notes(), {"notes": [], "day": 0, "decisions": []})
        self.assertEqual(self.note("x", key="a")[0], 201)

    def test_r17_an_invalid_reset_changes_nothing(self):
        self.fill()
        for raw in (b"{", b"[]", b'{"teams": []}'):
            self.assertError(self.call("POST", "/_test/reset", raw=raw), 422,
                             "validation_failed")
        self.assertEqual(self.notes(), self.seen)


class Transfer(FilledCase):
    def test_r36_import_restores_state_and_responses(self):
        self.fill()
        status, document = self.call("GET", "/_test/export")
        self.assertEqual(status, 200)
        self.call("POST", "/_test/reset", RESET)
        self.note("other", day=9)
        self.assertEqual(self.call("POST", "/_test/import", document)[0], 204)
        self.same()
        self.restart()
        self.same()

    def test_r36_exports_follow_the_journal(self):
        self.note("a")
        first = self.call("GET", "/_test/export")[1]
        self.note("b")
        second = self.call("GET", "/_test/export")[1]
        self.assertEqual(second["entries"][:-1], first["entries"])
        self.assertNotEqual(second["digest"], first["digest"])
        self.assertEqual(self.call("POST", "/_test/import", second)[0], 204)
        self.assertEqual(self.call("GET", "/_test/export")[1], second)

    def test_r36_a_sealed_document_of_bad_entries_is_refused(self):
        self.fill()
        _, document = self.call("GET", "/_test/export")
        entries = document["entries"]
        for bad in ([entries[0], "{}"], [entries[0], "not json"], [entries[0] + "\n"],
                    [entries[0].replace("\t", " ")], entries[1:]):
            seal = hashlib.sha256(("version 3\n" + "".join(line + "\n" for line in bad))
                                  .encode()).hexdigest()
            self.assertError(self.call("POST", "/_test/import",
                                       {**document, "entries": bad, "digest": seal}),
                             422, "validation_failed")
        self.assertEqual(self.notes(), self.seen)

    def test_r36_a_large_export_is_compressed_for_a_client_that_accepts_it(self):
        for number in range(40):
            self.assertEqual(self.note(f"{number}-" + "x" * 30000, key=str(number))[0], 201)
        plain = self.raw_export({})
        packed = self.raw_export({"Accept-Encoding": "gzip"})
        self.assertIsNone(plain.getheader("Content-Encoding"))
        self.assertEqual(packed.getheader("Content-Encoding"), "gzip")
        self.assertEqual(gzip.decompress(packed.data), plain.data)

    def raw_export(self, headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.service.port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("GET", "/_test/export", headers=headers)
        response = connection.getresponse()
        response.data = response.read()
        return response

    def test_S3_R10_an_earlier_stages_export_sets_the_history_floor(self):
        self.fill()
        _, document = self.call("GET", "/_test/export")
        self.assertEqual(document["version"], 3)
        # Stages 1 and 2 wrote the same lines as version 1, sealed by the lines alone.
        lines = document["entries"]
        seal = hashlib.sha256("".join(line + "\n" for line in lines).encode()).hexdigest()
        earlier = {**document, "version": 1, "digest": seal}
        floor = lambda: self.service.app._state.fleet.history.floor
        self.assertEqual(self.service.app._state.fleet.import_floor, 0)
        self.assertEqual(floor(), 0)
        self.assertEqual(self.call("POST", "/_test/import", earlier)[0], 204)
        self.assertEqual(floor(), 4)              # the highest day `fill` reaches
        self.same()
        self.note("later", day=9)
        self.restart()
        self.assertEqual(floor(), 4)
        _, again = self.call("GET", "/_test/export")
        self.call("POST", "/_test/reset", RESET)
        self.assertEqual(floor(), 0)
        self.assertEqual(self.call("POST", "/_test/import", again)[0], 204)
        self.assertEqual(floor(), 4)

    def test_S4_R13_a_stage_3_export_closes_the_scans_and_known_before_it_ends(self):
        self.fill()
        _, document = self.call("GET", "/_test/export")
        lines = document["entries"]
        sealed = "version 2\n" + "".join(line + "\n" for line in lines)
        stage_3 = {**document, "version": 2,
                   "digest": hashlib.sha256(sealed.encode()).hexdigest()}
        floors = lambda: (self.service.app._state.fleet.import_floor,
                          self.service.app._state.fleet.history.floor)
        self.assertEqual(self.call("POST", "/_test/import", stage_3)[0], 204)
        self.assertEqual(floors(), (4, 0))        # its history came with it: `as_of` stays
        self.same()
        self.note("later", day=9)
        self.restart()
        self.assertEqual(floors(), (4, 0))
        _, again = self.call("GET", "/_test/export")
        self.call("POST", "/_test/reset", RESET)
        self.assertEqual(floors(), (0, 0))
        self.assertEqual(self.call("POST", "/_test/import", again)[0], 204)
        self.assertEqual(floors(), (4, 0))

    def test_r36_an_empty_service_exports_and_imports(self):
        self.service.stop()
        self.service = Service(self.path + ".empty")
        status, document = self.call("GET", "/_test/export")
        self.assertEqual(status, 200)
        self.assertEqual(self.call("POST", "/_test/import", document)[0], 204)

    def test_r36_a_document_the_service_did_not_make_is_refused(self):
        self.fill()
        _, document = self.call("GET", "/_test/export")
        altered = json.loads(json.dumps(document))
        altered["entries"][1] = altered["entries"][1].replace('"status":201', '"status":200')
        self.assertNotEqual(altered, document)
        cut = {**document, "entries": document["entries"][:-1]}
        for bad in ({}, [], altered, cut, {**document, "extra": 1}, {**document, "version": 4},
                    {**document, "version": 1}, {**document, "version": 2},
                    {**document, "digest": "0" * 64}, {**document, "entries": "no"}):
            self.assertError(self.call("POST", "/_test/import", bad), 422, "validation_failed")
        self.assertError(self.call("POST", "/_test/import", raw=b"{"), 422, "validation_failed")
        self.assertEqual(self.notes(), self.seen)


if __name__ == "__main__":
    unittest.main()
