"""The HTTP shell: routing, the check order of spec §4, retries (§12), days (§3), state
transfer (§13) and durability.

The domain is given to `App` as a route table and a fleet factory. A route has `method`,
`pattern`, `roles`, `idempotent`, `check_path(fleet, caller, params)`,
`parse(body, query) -> args` and `handle(fleet, caller, params, args) -> (status, json)`.
It may also have `read(fleet, params, body, query) -> args`, used instead of `parse` where
reading a body depends on what the path names, and `oldest_day(fleet)`, the earliest `day`
it accepts (without it: the highest accepted one).
A fleet has `caller_for_token(token)` and `max_day`.

On replay (restart or import) the successful requests run through `handle` again, with
`args["replay"]` holding the response first given, so a handler whose result is a decision
(a plan) can restore that decision without taking it again.
"""
from __future__ import annotations

import base64
import gc
import json
import math
import sys
import threading
import traceback
from collections.abc import Mapping
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote

from . import dashboard, routes_extra
from .core import ApiError, Caller
from .journal import VERSION, Journal, decode, encode, export_document, read_document

SUCCESS = (200, 201)
FLOORS = ("floor", "import_floor")   # journal entries an import of an earlier stage adds
KEY_LIMIT = 200                      # spec §12
BODY_LIMIT = 512 * 1024 * 1024       # an import document is the largest body
_INVALID = object()                  # a body that is not JSON


@dataclass(frozen=True)
class Record:
    """A response kept for retries, with what identifies the request it answered."""

    fingerprint: tuple
    status: int
    response: str


class State:
    """Everything a reset replaces: the fleet and the recorded responses."""

    def __init__(self, fleet=None):
        self.fleet = fleet
        self.records: dict[tuple[str, str], Record] = {}


@dataclass(frozen=True)
class Reply:
    """A response, and the journal position that must be on disk before it is sent."""

    status: int
    body: bytes = b""
    position: int = 0
    content_type: str = "application/json"
    headers: tuple[tuple[str, str], ...] = ()


class Recorded(Mapping):
    """A recorded response as `args["replay"]`, parsed only if a handler reads it."""

    def __init__(self, text: str):
        self._text, self._value = text, None

    def _parsed(self) -> dict:
        if self._value is None:
            self._value = json.loads(self._text)
        return self._value

    def __getitem__(self, name):
        return self._parsed()[name]

    def __iter__(self):
        return iter(self._parsed())

    def __len__(self):
        return len(self._parsed())


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("number out of range")
    return value


def _refuse_constant(text: str):
    raise ValueError(f"{text} is not JSON")


def parse_json(raw: bytes):
    """The value of a JSON body, or `_INVALID`."""
    try:
        return json.loads(raw.decode("utf-8"), parse_float=_finite,
                          parse_constant=_refuse_constant)
    except (ValueError, RecursionError):
        return _INVALID


def _text(value) -> str:
    return json.dumps(value, separators=(",", ":"))


def _envelope(error: ApiError) -> str:
    return _text({"error": {"code": error.code, "message": error.message}})


def error_reply(error: ApiError, position: int = 0) -> Reply:
    """The response of a refusal."""
    return Reply(error.status, _envelope(error).encode("utf-8"), position)


def _invalid(message: str) -> ApiError:
    return ApiError(422, "validation_failed", message)


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "no such resource")


def _arguments(route, fleet, params: dict, body: dict, query: dict) -> dict:
    read = getattr(route, "read", None)
    return route.parse(body, query) if read is None else read(fleet, params, body, query)


def _oldest_day(route, fleet) -> int:
    """The lowest `day` the request may carry (§3; a scan may be late, D35)."""
    oldest = getattr(route, "oldest_day", None)
    return fleet.max_day if oldest is None else oldest(fleet)


def _bearer(header: str | None) -> str | None:
    """The token of an `Authorization: Bearer <token>` header."""
    if header is None:
        return None
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    try:     # header bytes arrive decoded as latin-1
        return token.encode("latin-1").decode("utf-8")
    except UnicodeError:
        return token


class App:
    """The service without its sockets: one request in, one `Reply` out.

    One lock orders all requests, so each sees the state left by those before it.
    """

    def __init__(self, routes, fleet_from_reset, journal: Journal):
        self.journal = journal
        self._from_reset = fleet_from_reset
        self._routes = [(route, route.pattern.split("/"))
                        for route in (*routes, *routes_extra.ROUTES)]
        self._lock = threading.Lock()
        self._state = self._replay(journal.lines)

    # ---- dispatch --------------------------------------------------------------------

    def dispatch(self, method: str, target: str, authorization: str | None,
                 key: str | None, raw: bytes, gzip_ok: bool = False) -> Reply:
        """Answer one request. Send the reply only after `journal.sync(reply.position)`."""
        path, _, query = target.partition("?")
        segments = [unquote(part) for part in path.split("/")]
        try:
            if method == "GET" and path == "/health":
                return Reply(200, b'{"status":"ok"}')
            if method == "GET" and path == "/dashboard":      # needs no token
                return Reply(200, dashboard.PAGE, content_type=dashboard.CONTENT_TYPE,
                             headers=dashboard.HEADERS)
            if method == "POST" and path == "/_test/reset":
                return self._reset(raw)
            if method == "POST" and path == "/_test/import":
                return self._import(raw)
            if method == "GET" and path == "/_test/export":
                return self._export(gzip_ok)
            route, params = self._match(method, segments)
            token = _bearer(authorization)
            query = parse_qs(query, keep_blank_values=True)
            with self._lock:
                try:
                    caller = self._authenticate(route, token)
                    if route.idempotent:
                        return self._write(route, params, caller, segments, query, key, raw)
                    return self._read(route, params, caller, query)
                except ApiError as error:
                    return error_reply(error, self.journal.position)
        except ApiError as error:
            return error_reply(error)

    def _match(self, method: str, segments: list[str]):
        for route, pattern in self._routes:
            if route.method != method or len(pattern) != len(segments):
                continue
            params = {}
            for want, got in zip(pattern, segments):
                if want.startswith("{") and got:
                    params[want[1:-1]] = got
                elif want != got:
                    break
            else:
                return route, params
        raise _not_found()

    def _authenticate(self, route, token: str | None) -> Caller:
        fleet = self._state.fleet
        caller = fleet.caller_for_token(token) if fleet is not None and token else None
        if caller is None:
            raise ApiError(401, "unauthenticated", "a known bearer token is required")
        if caller.role not in route.roles:
            raise ApiError(403, "forbidden", "this caller may not make this call")
        return caller

    def _read(self, route, params, caller, query) -> Reply:
        fleet = self._state.fleet
        route.check_path(fleet, caller, params)
        args = _arguments(route, fleet, params, {}, query)
        status, result = route.handle(fleet, caller, params, args)
        return Reply(status, _text(result).encode("utf-8"), self.journal.position)

    def _write(self, route, params, caller, segments, query, key, raw) -> Reply:
        """A request with an Idempotency-Key: §4's order, and the first response kept."""
        state = self._state
        body = parse_json(raw)
        if body is _INVALID:
            canonical, is_raw = base64.b64encode(raw).decode("ascii"), True
        else:
            canonical, is_raw = json.dumps(body, sort_keys=True, separators=(",", ":")), False
        path = "/".join(quote(part, safe="_.:-") for part in segments)
        fingerprint = (route.method, path, is_raw, canonical)
        key_ok = key is not None and 1 <= len(key) <= KEY_LIMIT
        slot = (caller.scope, key)
        # A repeat of an answered request gets that answer before anything else looks at it:
        # an identical request cannot have failed an earlier step the first time, and the
        # answer may be one an earlier stage gave, which is repeated exactly as it was.
        record = state.records.get(slot) if key_ok else None
        if record is not None and record.fingerprint == fingerprint:
            return Reply(record.status, record.response.encode("utf-8"), self.journal.position)
        try:
            route.check_path(state.fleet, caller, params)
            if not isinstance(body, dict):
                raise _invalid("the body must be a JSON object")
            args = _arguments(route, state.fleet, params, body, query)
            if not key_ok:
                raise _invalid("an Idempotency-Key of 1 to 200 characters is required")
            if record is not None:      # another body or path: §4 checks those first
                raise ApiError(409, "idempotency_key_reuse",
                               "this key was used for a different request")
            day = args.get("day")
            if day is not None and day < _oldest_day(route, state.fleet):
                raise ApiError(409, "stale_time", "the day is too far behind those accepted")
            status, result = route.handle(state.fleet, caller, params, args)
            self._accept_day(state.fleet, status, day)
            response = _text(result)
        except ApiError as error:
            status, response = error.status, _envelope(error)
        if key_ok and slot not in state.records:
            self.journal.append(encode({
                "kind": "request", "method": route.method, "path": path, "key": key,
                "role": caller.role, "team_id": caller.team_id, "raw": is_raw,
                "status": status}, canonical, response))
            state.records[slot] = Record(fingerprint, status, response)
        return Reply(status, response.encode("utf-8"), self.journal.position)

    @staticmethod
    def _accept_day(fleet, status: int, day: int | None) -> None:
        if day is not None and status in SUCCESS:
            fleet.max_day = max(fleet.max_day, day)

    # ---- state -----------------------------------------------------------------------

    @staticmethod
    def _object(raw: bytes) -> dict:
        body = parse_json(raw)
        if not isinstance(body, dict):
            raise _invalid("the body must be a JSON object")
        return body

    def _reset(self, raw: bytes) -> Reply:
        body = self._object(raw)
        with self._lock:
            state = State(self._from_reset(body))
            canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
            self.journal.replace([encode({"kind": "reset"}, canonical)])
            self._state = state
            return Reply(204, position=self.journal.position)

    def _export(self, gzip_ok: bool) -> Reply:
        with self._lock:
            position = self.journal.position
            if gzip_ok:      # ready already: nothing to build or compress on the way out
                return Reply(200, self.journal.gzipped(), position,
                             headers=(("Content-Encoding", "gzip"),))
            quoted, digest = self.journal.snapshot()
        return Reply(200, export_document(quoted, digest).encode("ascii"), position)

    def _import(self, raw: bytes) -> Reply:
        document = self._object(raw)
        with self._lock:
            try:
                lines, version = read_document(document)
                state = self._replay(lines)
                lines = lines + self._floors(state, version)
            except Exception as error:      # anything wrong means it is not our document
                raise _invalid("not an export of this service") from error
            self.journal.replace(lines)
            self._state = state
            return Reply(204, position=self.journal.position)

    def _replay(self, lines: list[str]) -> State:
        """The state that a journal's entries describe."""
        collecting = gc.isenabled()
        gc.disable()          # nothing built here is garbage, so collecting only costs time
        try:
            state = State()
            for line in lines:
                header, texts = decode(line)
                if header["kind"] == "reset":
                    state = State(self._from_reset(json.loads(texts[0])))
                elif header["kind"] == "request":
                    self._replay_request(state, header, *texts)
                elif header["kind"] in FLOORS:
                    self._set_floor(state, header["kind"], header["day"])
                else:
                    raise ValueError("unknown entry")
            return state
        finally:
            if collecting:
                # What replay built lives as long as the state and holds no cycles: set it
                # aside, or the first collection afterwards walks all of it.
                gc.freeze()
                gc.enable()

    def _floors(self, state: State, version: int) -> list[str]:
        """What importing a document of an earlier stage closes off, set on `state` and
        returned as journal lines, so that it holds after a restart and in our own export.

        The highest day the document records becomes the earliest day a late scan or `known`
        may name (stage 4). Stages 1 and 2 kept no history either, so for them it is also the
        earliest `as_of` (D29)."""
        if version >= VERSION or state.fleet is None:
            return []
        day = state.fleet.max_day
        kinds = ["import_floor"] + (["floor"] if version == 1 else [])
        for kind in kinds:
            self._set_floor(state, kind, day)
        return [encode({"kind": kind, "day": day}) for kind in kinds]

    @staticmethod
    def _set_floor(state: State, kind: str, day: int) -> None:
        if kind == "floor":
            state.fleet.history.floor = day
        else:
            state.fleet.import_floor = day

    def _replay_request(self, state: State, header: dict, body: str, response: str) -> None:
        caller = Caller(header["role"], header["team_id"])
        status = header["status"]
        if status in SUCCESS:     # a refusal changed nothing: only its response is kept
            segments = [unquote(part) for part in header["path"].split("/")]
            route, params = self._match(header["method"], segments)
            args = _arguments(route, state.fleet, params, json.loads(body), {})
            args["replay"] = Recorded(response)
            route.check_path(state.fleet, caller, params)
            replayed, _ = route.handle(state.fleet, caller, params, args)
            if replayed != status:
                raise ValueError("replay diverged")
            self._accept_day(state.fleet, status, args.get("day"))
        fingerprint = (header["method"], header["path"], header["raw"], body)
        state.records[(caller.scope, header["key"])] = Record(fingerprint, status, response)


# ---- sockets -------------------------------------------------------------------------

REASONS = {200: "OK", 201: "Created", 204: "No Content", 400: "Bad Request",
           401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 409: "Conflict",
           422: "Unprocessable Entity", 500: "Internal Server Error"}


class Handler(BaseHTTPRequestHandler):
    """Reads a request, asks the app, and sends the reply once it is durable."""

    protocol_version = "HTTP/1.1"      # keep-alive
    disable_nagle_algorithm = True
    timeout = 120                      # an idle connection is dropped

    def do_GET(self):  # pylint: disable=invalid-name
        """Every method takes the same path; unsupported ones end as 404."""
        self._serve()

    do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = do_GET

    def _serve(self) -> None:
        try:
            raw = self._body()
        except ValueError:
            self.close_connection = True      # the rest of the stream cannot be trusted
            self._send(error_reply(_invalid("unreadable request body")))
            return
        app: App = self.server.app
        try:
            reply = app.dispatch(self.command, self.path, self.headers.get("Authorization"),
                                 self.headers.get("Idempotency-Key"), raw,
                                 "gzip" in (self.headers.get("Accept-Encoding") or "").lower())
            app.journal.sync(reply.position)
        except Exception:  # pylint: disable=broad-exception-caught
            traceback.print_exc()
            reply = error_reply(ApiError(500, "internal_error", "the request failed"))
        self._send(reply)

    def _body(self) -> bytes:
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            return self._chunked()
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 <= length <= BODY_LIMIT:
            raise ValueError("bad length")
        return self._exactly(length)

    def _chunked(self) -> bytes:
        parts, total = [], 0
        while True:
            size = int(self.rfile.readline(1024).split(b";")[0].strip(), 16)
            total += size
            if size < 0 or total > BODY_LIMIT:
                raise ValueError("bad chunk")
            if size == 0:
                while self.rfile.readline(1024) not in (b"\r\n", b"\n", b""):
                    pass                      # trailers
                return b"".join(parts)
            parts.append(self._exactly(size))
            self.rfile.readline(8)

    def _exactly(self, length: int) -> bytes:
        data = self.rfile.read(length) if length else b""
        if len(data) != length:
            raise ValueError("body cut short")
        return data

    def _send(self, reply: Reply) -> None:
        head = [f"HTTP/1.1 {reply.status} {REASONS.get(reply.status, 'Response')}"]
        body = reply.body
        if reply.status != 204:
            head.append(f"Content-Type: {reply.content_type}")
            head.append(f"Content-Length: {len(body)}")
        head.extend(f"{name}: {value}" for name, value in reply.headers)
        if self.close_connection:
            head.append("Connection: close")
        data = ("\r\n".join(head) + "\r\n\r\n").encode("latin-1")
        if self.command != "HEAD":
            data += body
        self.wfile.write(data)

    def send_error(self, code, message=None, explain=None):
        """The base class's own refusals (bad request line, unknown method)."""
        self.close_connection = True
        error = _not_found() if code == 501 else ApiError(code, "validation_failed",
                                                           message or "bad request")
        self._send(error_reply(error))

    def log_message(self, format, *args):  # pylint: disable=redefined-builtin
        """No access log."""


class Server(ThreadingHTTPServer):
    """A thread per connection, with room for a burst of new ones."""

    daemon_threads = True
    request_queue_size = 256

    def __init__(self, address, app: App):
        self.app = app
        super().__init__(address, Handler)

    def handle_error(self, request, client_address):
        """A client that goes away is not news."""
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)
