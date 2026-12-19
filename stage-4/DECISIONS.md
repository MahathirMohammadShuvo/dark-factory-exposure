# Stage 1 — decisions

Each decision quotes the requirement text it rests on. The lead records it; every seat follows it.

## D1 Stack and module boundary
**Decision.** Python 3.12, standard library only (`http.server.ThreadingHTTPServer`, HTTP/1.1
keep-alive), in-memory state, one process. Package `stage-1/exposure/`.
**Why.** "Language, framework and storage are unrestricted"; "Outbound network … none at run
time" — no runtime dependencies to fetch; 300 deployments / 600 advisories fit in memory.
**Boundary (so two builders work in parallel without touching the same files):**
- `exposure/core.py` (Builder A; exact content fixed in the S1-W1/W2 assignments):
  `ApiError(status, code, message)` and `Caller(role, team_id)` with `Caller.scope`.
- `exposure/routes.py` (Builder B) exports `ROUTES: list[Route]`. Each `Route` has `method`,
  `pattern` (e.g. `/deployments/{deployment_id}/scans`), `roles` (subset of
  `{"feed","scanner","ops","team"}`), `idempotent` (bool), `check_path(fleet, caller, params)`
  (raises 404), `parse(body, query)` (validates, raises 422, returns args; `args["day"]` present
  when the request carries a day) and `handle(fleet, caller, params, args) -> (status, json)`
  (state checks and mutation).
- `exposure/domain.py` (Builder B) exports `Fleet` with `Fleet.from_reset(body)` (raises 422),
  `fleet.caller_for_token(token) -> Caller | None` and `fleet.max_day`.
- `exposure/server.py`, `journal.py` (Builder A) run the §4 order: route match → token (401) →
  role (403) → `check_path` (404) → `parse` + Idempotency-Key header (422) → repeated key
  (replay / 409 `idempotency_key_reuse`) → `stale_time` (409, `args["day"] < fleet.max_day`)
  → `handle`. On `200`/`201` with a day, `fleet.max_day = max(fleet.max_day, day)`.
- The domain is deterministic (no clock, no randomness, iteration in sorted order) so the journal
  can rebuild state by replaying requests.

## D2 Durability = write-ahead journal
**Decision.** Every reset, import and every idempotent request whose response is recorded is
appended to a journal file under `$DATA_DIR` (default `/data`) and `fsync`ed **before** the
response is sent. Start-up replays the journal; a torn last line is dropped (it was never
answered).
**Why.** "every response the service has sent stays true after it", "including one that gives
the process no chance to shut down"; "A repeat is recognised after a restart".

## D3 `POST /tokens` body
**Decision.** The body is `token`, `day` and exactly one of `role` (value `"feed"` or
`"scanner"`) or `team_id`. Anything else (both, neither, `role: "ops"`, other fields) is 422.
The answer names the caller the same way: `{"token": {"team_id": "t1", "day": 12}}` or
`{"token": {"role": "feed", "day": 0}}`.
**Why.** "The body names exactly one of `role`, `feed` or `scanner`, and `team_id`; anything
else is `422 validation_failed`" — read as: exactly one of `role` (`feed` or `scanner`) and
`team_id`. "The answer does not repeat the token."
**Also.** "A token that any caller holds or has held" includes the tokens of the reset and
every token given since, for every caller.

## D4 Which responses are recorded for retries
**Decision.** For an idempotent route, once the caller is authenticated and the
`Idempotency-Key` header is valid, the response is recorded under `(caller.scope, key)` with the
method, path and canonical body (JSON parsed, keys sorted; raw bytes when unparseable) —
whether it was a success or a refusal at the path, body, stale or state step. A later request
with the same scope and key: same path and body → the recorded status and body; different
path or body → `409 idempotency_key_reuse`.
**Why.** "Repeating a request with the same key and the same body returns the first response
again, status and body … That includes a first response that was a refusal." Recording refusals
from earlier steps keeps the §4 order true too: if the path or body still fails, that is the
same response; if it now passes, the repeat is recognised next.

## D5 Export document
**Decision.** `GET /_test/export` returns `{"format": "exposure-journal", "version": 1,
"entries": [...], "digest": "<sha256 of the canonical entries>"}`. Import checks format,
version and digest and replays the entries into a fresh state; any mismatch is 422 and changes
nothing.
**Why.** "The format of the document is the service's own. An import of a document the service
did not produce is `422 validation_failed` and changes nothing."

## D6 Changes and plans use the values in force on the day
**Decision.** A deployment change applies from its `day`. Because `day` never goes below the
highest accepted day, the latest values are the ones in force for any later request (plans,
summary, records). Open exposures keep their `fix_by`.
**Why.** "From the change's `day` on, the deployment has the new values … A change does not
move the fix-by day of an exposure already open."

## D7 Unknown routes
**Decision.** A path no route matches, or a method a path does not support, is
`404 not_found` with the error envelope.
**Why.** The spec defines no other code; "An unknown id in a path is `404 not_found`".

## D2a Reset and import replace the journal (refines D2, proposed by Builder A)
**Decision.** A reset or an import atomically replaces the journal file (write a new file,
fsync, rename) instead of appending. The journal is therefore always the last reset or import
followed by the recorded requests, which are exactly the export's entries.
**Why.** "`POST /_test/reset` replaces all state"; the export must hold "the completed responses
of §12" and nothing from before the reset.

## D8 Replay restores plans, it does not recompute them (proposed by Builder A)
**Decision.** When the journal or an import is replayed, the server passes the first response
in `args["replay"]`. The `/plans` handler then restores the recorded plan's upgrades and does
not call the planner. Every other handler re-applies its request as usual.
**Why.** "every response the service has sent stays true after it" and "After an import, the
service behaves as the exporting one would have" — a plan already given must stay exactly as it
was, even if the planner later changes or is slow; replay must also fit "Start to first healthy
response 60 s" and the 10 s import limit.

## D9 A rescan that stays inside an advisory's ranges keeps the exposure (Reviewer reading a)
**Decision.** If a scan changes the version of a package but the new version is still inside a
range of the advisory (the same or another range), the exposure stays open: same `opened_day`,
same `fix_by`; its `version` shows the new version.
**Why.** "It opens on the day rule 2 starts to hold … and closes on the day it stops holding" —
rule 2 never stopped holding; "`version` is the version the deployment runs"; rule 5.

## D10 An edited export document is foreign (Reviewer reading b)
**Decision.** Any document whose digest does not match its content, or whose format/version is
not ours, is 422 and changes nothing.
**Why.** "An import of a document the service did not produce is `422 validation_failed` and
changes nothing."

## D11 Numbers must be JSON integers (Reviewer reading c)
**Decision.** Where an integer is expected, `true`/`false`, fractions and `3.0` are a wrong type
(422).
**Why.** "a wrong type or a value out of range is `422 validation_failed`"; "Days are integers".

## D12 Query parameters are strict (Builder B reading 1)
**Decision.** On `GET /exposures`, a query parameter other than `deployment_id`, `limit` and
`after`, or one given twice, is 422.
**Why.** "A request body, or an object inside it, with a field that is not named for it is
`422 validation_failed`" — the query is a GET request's input; a repeated parameter has no
single value "named for it".

## D13 A malformed team_id in a token request is 422, an unknown one 404 (Builder B reading 2)
**Decision.** `POST /tokens` with a `team_id` that does not match the id pattern is 422 (body
step); a well-formed `team_id` with no such team is 404 (state step).
**Why.** §4 order: "the body … then the state the request needs"; §3 names the id pattern;
§5 "An unknown team is `404 not_found`".

---

# Stage 2 — decisions (D1–D13 above carry over)

## D14 Version interface (S2-W1 → S2-W2, S2-W5)
`exposure/versions.py` exports `ECOSYSTEMS = ("plain", "wren", "heron", "crane")` and
`order(ecosystem, text) -> tuple`: a key that sorts in the ecosystem's order (equal keys = the
same version), raising `ApiError(422, "validation_failed")` for a non-string, text longer than
64 characters, or text that is not a version of that ecosystem. Everything that compares,
matches or ranges versions goes through `order`. Implemented from the spec text only; the kit's
simulator is a measuring tool, not a source.

## D15 A release that is the same version as an existing one is already released
**Why.** "every rule about a released version means the same version, not the same text" —
`heron libz 2.0.0` after `2.0` is `409 already_released`. A scan, a yank or an upgrade that
names a released version in other text matches that release.

## D16 Records keep the text they were given
Releases keep the released text, ranges the published text, a deployment's packages and an
exposure's `version` the latest scan's text, an upgrade and a yank answer the release's text.
Every stage-2 record carries `ecosystem`, also for `plain`. **Why.** "Records keep a version as
the request that gave it wrote it"; "Every record that names a package carries its ecosystem".

## D17 Range bounds
A range whose `introduced` is not older than its `fixed` (including the same version written
differently) is 422. **Why.** §3 "When both are versions, `introduced` is older than `fixed`",
compared in the advisory's ecosystem.

## D18 Freeze checks
`from`, `until` and `day` are integers ≥ 0; `from < day` or `until < from` is 422 (body step).
The `deployment_id` is in the body, not the path, so an unknown one — or another team's, to a
team — is `404 not_found` at the state step, after the key and `stale_time` checks.
**Why.** §4 order lists "the ids in the path" before the body; this id is not in the path.

## D19 Scans list a package once per ecosystem
The same ecosystem and name twice in one scan is 422; the same name in two ecosystems is two
packages. **Why.** "A package is its ecosystem and its name together"; §8 "A package listed
twice is `422`".

## D20 Stage-1 documents import unchanged
A stage-1 export imports as is: its packages are `plain`, and its recorded responses (which have
no `ecosystem` fields) are repeated byte for byte. A stage-2 export keeps the request-log format
so the next stage can import it too. **Why.** "A response completed before the export is
repeated exactly as it was."

## D21 Empty or null ecosystems; malformed ids in a freeze (Builder B readings)
`GET /exposures?ecosystem=` (empty) is 422, and so is `"ecosystem": null` in a body; a freeze
whose `deployment_id` does not match the id pattern is 422, a well-formed unknown one 404.
**Why.** "Any other value is `422 validation_failed`" — the empty string and null are not one
of the four ecosystems; "Without it, the package is in `plain`" covers only an absent field;
§3 id pattern at the body step, D18 for the 404. The dashboard omits `ecosystem` when its
select is on "every ecosystem".

## D22 An identical repeat is answered before the path and body checks (Builder A, S2-W4)
After the token and role checks, a request whose (caller, key, path, body) match a recorded
response gets that response, before the path and body steps run again. Within one stage this
gives the same answer D4 gave (the same path and body fail or pass the same way); across an
import from stage 1 it keeps a stage-1 refusal from being reworded by stage-2 rules.
**Why.** "A response completed before the export is repeated exactly as it was"; §12 "returns
the first response again, status and body".

## D23 Durability point is the OS write; fsync waits are capped (refines D2; Builder A, S2-W8)
Each journal line is written to the operating system before the response is sent; a flusher
thread fsyncs, and a response waits for that fsync at most 100 ms.
**Why.** §2: "State survives a restart of the container, including one that gives the process
no chance to shut down" — a killed process's written data survives in the kernel, so a
container kill or restart loses nothing. Measured fsync stalls of 150–280 ms risked the 1 s
per-request limit, and one late answer breaks a whole quarter. Only a whole-machine power loss
during a stall could drop a line, which the spec's restart model does not include.

---

# Stage 3 — decisions (D1–D23 above carry over)

## D24 `requires` is strict
`requires` is a list of 0–10 objects with exactly `package` and `range`; `range` has exactly
`introduced` and `fixed`, each a version of the release's ecosystem or null, `introduced`
older than `fixed` when both are versions (D17). A requirement naming the release's own
package, or naming a package twice, is 422; `"requires": null` is 422 (D21). The release record
shows the requirements as given (texts kept, D16) and `[]` when absent.

## D25 Which release a deployment runs
A deployment runs the release that is the same version as its scanned text (D15); that
release's `requires` decide what the package requires on the deployment.

## D26 Top-level and `via`
"requires" means the running release lists the package, whether or not the requirement
holds; a listed package the deployment does not run is ignored for top-level. `via` names
package names (the same ecosystem as the exposure's package), sorted as strings, no repeats.
A package in a requirement cycle that no top-level package reaches has `via: []`. `via` is
recomputed whenever the deployment's running set changes; a change of `via` or `version` alone
does not close the exposure (D9).

## D27 Rule 3 with requirements
For one deployment, take the running versions after all of that day's planned upgrades of the
deployment. For every upgraded package, every requirement of its new release must hold, and
every requirement naming it — from every package the deployment runs, at its post-upgrade
version — must hold. A requirement on a package the deployment does not run does not hold
("holds when the deployment runs the required package at a version inside the requirement's
range"). Requirements among packages none of which is upgraded are not checked.

## D28 `as_of` parsing
`as_of` is digits only (no sign, no spaces), given once, with value ≤ the highest accepted day
and ≥ the history floor (D29); anything else is 422, checked after `limit` and `after`.
The same `as_of` rules apply to `GET /deployments/{id}` (team: own deployments only).

## D29 History floor after an import
Importing a stage-1 or stage-2 document sets the floor to the highest day that document
records; `as_of` below the floor is 422. The floor is part of the state: it survives restart
and is carried by this service's own export.

## D30 History interface (S3-W2 ↔ S3-W1)
`exposure/history.py` (Builder A) keeps, per deployment, the dated values of criticality,
windows, scanned packages and `last_scan_day`, and per exposure its open day, close day and
dated `version`/`via`. Builder B's domain calls its recorder at every mutation with the request's
`day`; Builder A's query functions answer `exposures_at`, `summary_at` and `deployment_at`. Exact
method names are agreed between the two builders in the room and posted before either merges.
"End of day d" means after every request with `day ≤ d`; an exposure is shown when it opened on
or before d and had not closed by the end of d.

## D31 Deployment views are replaced, never edited in place (Reviewer note on S3-W6)
`domain.py` replaces a deployment's `packages` and `via` dicts on every change and never
mutates them in place; `history.py` finds what changed by comparing the previous dicts with the
new ones. Any later change to `domain.py` must keep this invariant (and keep its tests).
**Why.** "with the `version` and `via` they had then" — the past must be exact, and the
recorder's change detection depends on it.

## D32 The rule-4 set search may be bounded only by time, never on small cases (S3-W4)
The planner's search for a set of one deployment's upgrades that rule 3 allows and that closes
an exposure must be exhaustive whenever it can finish in the request's time budget; a work cap
exists only so that a plan always answers within 1 s, and it must not trigger on any deployment
whose closing sets involve a handful of packages (as in every example and check). The cap and
its trigger size are documented in `planner.py` and covered by a test that shows an exhaustive
search on the largest graph below the trigger.
**Why.** Rule 4 is a correctness rule ("only when no set … would close an open exposure"), and
§2's 1 s limit is one too; when they collide, answering late breaks the whole quarter, while
the cap can only matter on graphs far denser than any the spec describes.

## D33 A plan always answers in time (refines D32, Reviewer finding 1 on S3-W4)
The planner's wall-clock limit covers the whole plan computation, fill included: about 0.45 s
after the plan starts it stops adding and answers with what it has. On fleets far denser than
the spec's own examples this can leave closable exposures under rule 4; it can never answer late.
**Why.** §2 "Per-request timeout 1 s", and one late answer breaks a whole quarter; rule 4 can
only be missed past the deadline, which D32 already allows for tangles beyond the full-search
size.

---

# Stage 4 — decisions (D1–D33 above carry over)

## D34 Moments and knowledge
Every accepted request gets a sequence number in acceptance (journal) order. A moment is
`(day, seq)`. Its **record day** is the highest accepted `day` once it is accepted, i.e.
`max(previous highest day, its day)`; the requests known at the end of day `k` are exactly those
with record day ≤ `k` (a prefix of the journal). Only scans can have `day` below the record day;
amendments, withdrawals, acceptances and changes keep §3's rule, so their record day is their day.
A flag's `since` is valid-time information recorded on the flag's `day`.

## D35 Late scans
A scan is accepted when `day ≥ highest − 14` and `day ≥` the import floor (D29/S4-R13);
otherwise `409 stale_time`. A late scan never raises the highest day. Its effect runs from
its moment to the next scan of that deployment by moment order. `last_scan_day` = highest scan
`day` (as known at the reading). All exposures of that deployment are recomputed from the scan's
moment on; `opened_day` can move earlier, `fix_by` follows it.

## D36 Advisory state over time
Amendments (ranges and/or severity) and withdrawal apply from their moment. A withdrawn
advisory covers nothing from that moment and its record keeps showing its last ranges/severity
with `withdrawn_day`. Amend / withdraw / flag of a withdrawn advisory: `409 withdrawn` (state
step); of an unknown advisory: 404 (path). An amendment body is `day` plus at least one of
`ranges` (1–10 valid ranges of the advisory's ecosystem, D17) and `severity` (0–100); any other
field — `likelihood` included — is 422. `amended_day` is the day of the last amendment.

## D37 `since`
`since` is an integer 0 ≤ since ≤ day (else 422, body step); `since < published_day` is
`409 before_publication` (state step, after `already_exploited`/`withdrawn`). Under `as_of` /
`known`, an exposure is `exploited` when the flag is known at the reading (record day ≤ known,
or always without `known`) and `exploited_day ≤` the day read.

## D38 `fix_by` and weight on the day read
`fix_by = opened_day + band(severity of the advisory on the day read, as known at the reading)`.
`overdue` = day read > fix_by and not accepted that day. Weight per §11 with that `fix_by`, 0
when accepted that day. The current view reads day = highest accepted day.

## D39 `known`
Digits only, given once, `as_of ≤ known ≤ highest`, and `known ≥` the import floor; `known`
without `as_of`, or any other value, is 422, checked after `as_of`. `GET /deployments/{id}`
does not take `known` (422, D12).

## D40 Acceptances
Body exactly `deployment_id`, `advisory_id`, `until`, `day`; ids match §3 and `until ≥ day`
(else 422). Unknown deployment, or another team's to a team: 404 at the state step (D18).
Unknown advisory, or no exposure of that deployment to it that holds now: `409 not_exposed`.
Answer `{"acceptance": {deployment_id, advisory_id, from: day, until}}`, 201. An acceptance
belongs to the (deployment, advisory) pair, so it also covers a later exposure of the same pair
on days inside `[from, until]`.

## D41 Acceptance interface (S4-W2 → S4-W1, S4-W4)
`exposure/acceptances.py` (Builder A) exports a store with `add(deployment_id, advisory_id,
from_day, until)` and `accepted_until(deployment_id, advisory_id, day) -> int | None` (highest
`until` among acceptances with `from ≤ day ≤ until`). Acceptances are never late, so `known`
filtering is `from ≤ known`. Builder B's records and weights and Optimizer's rule 4 call it.

## D42 Failed upgrades
The service does nothing special: a deployment runs what its scans say. The planner may plan
the same upgrade again on a later day.

## D43 Floors after importing a stage-3 document (Builder A reading, S4-W3)
After importing a document exported by the stage-3 service, the floors are those stage 4
names: a scan dated before the document's highest day is `409 stale_time`, and `known` below
it is 422. `as_of` alone has no floor for such a document: it carries its history, which the
stage-3 service already answered for those days. Documents from stage 1 or 2 keep D29's `as_of`
floor.
**Why.** Stage 4: "a scan dated before the highest `day` the document records is
`409 stale_time`, and `known` must also be at least that day" — it names exactly these two;
an `as_of` floor would make the `known` clause redundant (`known ≥ as_of`). Stage 3's `as_of`
floor was stated for "a document exported by the stage-2 service".
