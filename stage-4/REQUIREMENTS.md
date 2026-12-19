# Stage 4 — requirements ledger

Source: `starfield-buildathon-2026/challenges/exposure/spec/stage-4.md`. "The requirements of
stages 1 to 3 continue to apply, with the changes below" — every S1/S2/S3-R item still holds,
and the stage-3 contract suite must keep passing except where stage 4 changes a rule.
Decisions D1–D33 carry over; stage-4 decisions start at D34 in `DECISIONS.md`.

## Requirements

### Amendments and withdrawals
- **S4-R1** `POST /advisories/{id}/amendments` (feed) `{"day", "ranges"?, "severity"?}` → 200 `{"advisory"}`: "carries `day` and at least one of `ranges` and `severity`, each as in §7. From then on, the advisory has the new values." — W1
- **S4-R2** `POST /advisories/{id}/withdrawal` (feed) `{"day"}` → 200: "From then on, the advisory exposes nothing." Both idempotent (§12). "Amending, withdrawing or flagging (§7) a withdrawn advisory is `409 withdrawn`." — W1
- **S4-R3** "The advisory record shows its current `ranges` and `severity`, and always carries `amended_day` (the day of its last amendment, or `null`) and `withdrawn_day` (or `null`)." — W1

### Exploits found late
- **S4-R4** A flag "may carry `since`: … an integer from 0 to the flag's `day`. Anything else is `422`. A `since` earlier than the advisory's `published_day` is `409 before_publication`. The advisory's `exploited_day` becomes `since`; without it, the flag's `day`." — W1

### Exposures over time
- **S4-R5** "Requests are ordered by `day`, and requests with the same `day` by the order the service accepted them." Run at a moment = last scan up to it; advisory at a moment = last amendment up to it (or as published); "covers nothing before its publication or after its withdrawal"; "An exposure … runs from the moment rule 2 starts to hold until the moment it stops. Its `opened_day` is the day of its first moment." — W1
- **S4-R6** Rule 5: "an exposure's `fix_by` is its `opened_day` plus the days §9 gives for the advisory's `severity` on the day read: the highest accepted `day`, or `as_of`." — W1
- **S4-R7** "An open exposure is one that holds now. "Reading the past" shows each day as it is known now, including what a late scan received afterwards says about it." — W1

### Late scans
- **S4-R8** "A scan's `day` may be up to 14 lower than the highest accepted `day`. Any lower is `409 stale_time`. Every other request keeps §3's rule. A scan with a lower `day` than another scan of the same deployment changes what that deployment runs only until the later scan. `last_scan_day` is the highest `day` among the deployment's scans." — W1

### Reading what was known
- **S4-R9** "`GET /exposures` and `GET /summary` also accept `known` together with `as_of`: a day from `as_of` up to the highest accepted `day`. Anything else, or `known` without `as_of`, is `422`, checked after `as_of`. With `known`, the response shows day `as_of` as the service knew it at the end of day `known`: as if the only requests made were those it accepted before it first accepted a request with a `day` greater than `known`." — W1

### Accepted risk
- **S4-R10** `POST /acceptances` (team own deployments, ops) `{"deployment_id","advisory_id","until","day"}` → 201 `{"acceptance": {deployment_id, advisory_id, from: day, until}}`; "`until` is a day, at least `day`. An unknown deployment, or another team's to a team, is `404`. An advisory to which the deployment has no open exposure, including an unknown one, is `409 not_exposed`. An acceptance is idempotent as in §12." — W2
- **S4-R11** "An exposure is **accepted** on a day when an acceptance of its deployment and advisory has `from` at most that day and `until` at least that day. Every exposure record carries `accepted_until`: the highest `until` among the acceptances covering the day read, or `null`. On a day it is accepted, an exposure is not `overdue` and its weight (§11) is 0. Rule 4 does not count an exposure accepted on the plan's day." — W1 (records, weight), W2 (store), W4 (rule 4)

### Upgrades that fail
- **S4-R12** "A team may fail to carry out an upgrade of a plan. The deployment then runs what it ran before, and the scanner reports a change only when there is one." — W4 (planning around it)

### Upgrades (state transfer)
- **S4-R13** "`POST /_test/import` also accepts a document exported by the stage-3 service. Its advisories were never amended or withdrawn, there are no acceptances, and the quarter continues … A response completed before the export is repeated exactly as it was. After such an import, a scan dated before the highest `day` the document records is `409 stale_time`, and `known` must also be at least that day; earlier is `422`." — W3

### Starting policy
- **S4-R14** "The policy of stage 3 applies, with every open exposure accepted on the plan's day left off the list." — W4

## Work items

| Item | Seat | Owns | Covers | Acceptance |
|---|---|---|---|---|
| S4-W1 Temporal core | Builder B | `domain.py`, `routes.py`, `history.py` (ownership moves to Builder B for stage 4), `tests/test_domain*.py`, `tests/test_history*.py` | R1–R9, R11 (records/weight) | moments per D34; late scans; amendments/withdrawals/`since`; dynamic `fix_by`; `as_of` and `known` views exact; stage-1–3 tests green; reads ≤ 0.3 s at full volume |
| S4-W2 Acceptances + RUN.md | Builder A | `exposure/acceptances.py`, `exposure/routes_extra.py` (registered by `server.py`), `tests/test_acceptances*.py`, `stage-4/RUN.md` | R10, R11 (store) | interface per D41; RUN.md retitled for stage 4 (tag, volume, new features) in this item |
| S4-W3 Stage-3 import, floors, speed | Builder A | `journal.py`, `server.py`, `tests/test_server*.py` | R13 | stage-3 export (`stage-3/` at 9dfe965) imports byte-identical; scan and `known` floors; import ≤ 6 s and restart ≤ 10 s at full volume under load; export ≤ 0.5 s |
| S4-W4 Planner and baseline | Optimizer | `planner.py`, `bundles.py`, `tests/test_planner.py`, `tools/` | R11 (rule 4), R12, R14 | stage-4 baseline; beats it on untuned `world_4` seeds in all PROFILES incl. `interrupted`; whole-plan deadline kept (D33) |
| S4-W5 Stage-4 contract suite | Reviewer | `stage-4/tests/contract/` | all | bi-temporal model check of `as_of`/`known`, late scans, amendments, acceptances |

## Status

| Item | Status | Commit → merge | Evidence |
|---|---|---|---|
| S4-W1 | assigned | | |
| S4-W2 | assigned | | |
| S4-W3 | assigned | | |
| S4-W4 | assigned | | |
| S4-W5 | assigned | | |
