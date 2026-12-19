# Stage 1 — requirements ledger

Source: `starfield-buildathon-2026/challenges/exposure/spec/stage-1.md` (the spec governs; quotes
below are verbatim excerpts). Status: `open` → `built` (commit) → `passed` (reviewer evidence).

## Requirements

### General (§1, §2, §3)
- **S1-R1** "What a deployment runs is what its latest scan reported. Nothing else changes it." — W2
- **S1-R2** "A deployment is exposed to an advisory exactly while it runs the advisory's package at a version inside one of the advisory's ranges." — W2
- **S1-R3** "A plan upgrades only deployments whose windows include the plan's day, only packages the deployment runs, and only to a released version newer than the one it runs. It makes at most `slots` upgrades and at most one per deployment and package." — W2, W5
- **S1-R4** "A plan makes fewer than `slots` upgrades only when no further upgrade allowed by 3 would close an open exposure." — W2, W5
- **S1-R5** "An exposure's fix-by day is set when the exposure opens and never changes." — W2
- **S1-R6** The rules above "apply to all operations, including concurrent requests and retries". — W1, W2
- **S1-R7** "Deliver an HTTP service, a `Dockerfile` and a `RUN.md` with a command that builds and starts the service without manual setup." Image "started with `-e PORT=<port>`"; "Runtime networking has no outbound access." — W1
- **S1-R8** Limits: 2 vCPU, 3 GiB, "Start to first healthy response 60 s", "up to 50 in flight", data volume "up to 20 teams, 300 deployments, 100 packages, 3,000 releases, 600 advisories, 30 packages per deployment and 180 days", "Per-request timeout 1 s (10 s for `POST /_test/reset` and `POST /_test/import`)". — W1, W2, W5
- **S1-R9** "State survives a restart of the container, including one that gives the process no chance to shut down: every response the service has sent stays true after it." — W1
- **S1-R10** Days: "Every request that changes state carries `day`, an integer 0 or more. The service takes the day from the request and never from its own clock. A request whose `day` is lower than the highest `day` the service has accepted is refused with `409 stale_time`, changing nothing. The highest accepted `day` rises only with a `200` or `201` response. A day `d` is in a deployment's windows when `d mod 7` is one of its `windows`." — W1 (stale check, max day), W2 (windows)
- **S1-R11** Versions: "`MAJOR.MINOR.PATCH`: three non-negative integers of at most 9 digits each, separated by dots, with no leading zero (`0` itself is allowed) and nothing else. Versions compare component by component, as numbers … Any other text where a version is expected is `422 validation_failed`." — W2
- **S1-R12** Ranges: "`{"introduced": <version or null>, "fixed": <version or null>}`. A version `v` is inside it when `introduced` is null or `v` is at least `introduced`, and `fixed` is null or `v` is older than `fixed`. When both are versions, `introduced` is older than `fixed`." (violations are 422) — W2
- **S1-R13** Names: package `^[a-z0-9][a-z0-9-]{0,63}$`; ids `^[A-Za-z0-9_.:-]{1,64}$`; "Wherever names or ids give an order, they compare as strings, character by character." — W2

### Runtime contract (§4)
- **S1-R14** "`GET /health` returns `200` once the service is ready." — W1
- **S1-R15** "Errors are `{"error": {"code": "<code>", "message": "<text>"}}`". "A malformed body, a missing field, a wrong type or a value out of range is `422 validation_failed`. A request body, or an object inside it, with a field that is not named for it is `422 validation_failed`. An unknown id in a path is `404 not_found`." — W1 (envelope, malformed JSON), W2 (per-endpoint bodies)
- **S1-R16** Check order: "the token, what the caller may do, the ids in the path, the body, a repeated key (§12), `stale_time` (§3), then the state the request needs." — W1 (pipeline), W2 (path/body/state functions)
- **S1-R17** "`POST /_test/reset` replaces all state with the body below and returns `204`. An invalid body is `422 validation_failed` and changes nothing." Body: teams[{team_id, token}], deployments[{deployment_id, team_id, criticality, windows}], feed_token, scanner_token, ops_token. "Ids and tokens are unique non-empty strings. `criticality` is an integer from 1 to 5. `windows` is a non-empty list of distinct integers from 0 to 6. Every deployment's `team_id` is a listed team. After a reset the highest accepted `day` is 0 and there are no releases, advisories, scans or plans." — W1 (endpoint), W2 (validation, `Fleet.from_reset`)

### Callers (§5)
- **S1-R18** "Every endpoint except `/health` and the `/_test/` endpoints requires `Authorization: Bearer <token>`. A missing or unknown token is `401 unauthenticated`. A token that is known but not allowed to make the call is `403 forbidden`." Role table: feed (releases, advisories, exploited), scanner (scans), team (own deployments and their exposures), ops (plans, changes, tokens, read every deployment, exposure, advisory, summary). — W1 (401/403), W2 (role table per route)
- **S1-R19** "Another team's deployment is `404 not_found` to a team, not `403`." — W2
- **S1-R20** `POST /tokens` (ops) `{"team_id"|"role"|…, "token", "day"}` → `200 {"token": {"team_id": "t1", "day": 12}}`. "The body names exactly one of `role`, `feed` or `scanner`, and `team_id`; anything else is `422`. An unknown team is `404 not_found`. A token that any caller holds or has held is `409 token_taken`. From then on the caller's old token is unknown and the new one acts as that caller. The answer does not repeat the token." — W2 (see DECISIONS D3)

### Feed (§6, §7)
- **S1-R21** `POST /releases` (feed) `{"package","version","day"}` → `201 {"release": {"package","version","day"}}`. "A package exists once it has a release. Releasing a package and version that are already released is `409 already_released`." — W2
- **S1-R22** `POST /advisories` (feed): "`ranges` holds 1 to 10 ranges. `severity` is an integer from 0 to 100 and `likelihood` an integer from 0 to 1,000 … The package need not have a release yet. A known `advisory_id` is `409 already_exists`." → `201 {"advisory": {advisory_id, package, ranges, severity, likelihood, published_day, exploited_day: null}}` — W2
- **S1-R23** `POST /advisories/{advisory_id}/exploited` (feed) `{"day"}` → `200 {"advisory": {..., "exploited_day"}}`. "An advisory already flagged is `409 already_exploited`." `GET /advisories/{advisory_id}` (ops) → `{"advisory": {...}}`. — W2

### Deployments and scans (§8)
- **S1-R24** `POST /deployments/{id}/scans` (scanner) `{"day","packages":[{package,version}]}` → `200 {"deployment": {...}}`. "The list replaces everything the deployment runs; an empty list means it runs nothing. A package listed twice is `422`. A package and version that have not been released is `409 unknown_release`." — W2
- **S1-R25** `GET /deployments/{id}` (team own, ops) → `{"deployment": {deployment_id, team_id, criticality, windows, packages, last_scan_day}}`; "`packages` is in package order. `last_scan_day` is `null` before the first scan." — W2
- **S1-R26** `POST /deployments/{id}/changes` (ops): "carries `day` and at least one of `criticality` and `windows` … From the change's `day` on, the deployment has the new values: its record, its weights (§11) and the plans asked for after the change (§10) use them. A change does not move the fix-by day of an exposure already open." — W2

### Exposures (§9)
- **S1-R27** Exposure lifecycle: "opens on the day rule 2 starts to hold, through a scan or through the advisory's publication, and closes on the day it stops holding. An exposure that closes and later holds again is a new exposure." — W2
- **S1-R28** Record `{deployment_id, advisory_id, package, version, opened_day, fix_by, exploited, overdue}`; "`fix_by = opened_day + 7` for `severity` 90 or more, `+ 30` for 70 to 89, `+ 90` for 40 to 69 and `+ 180` below 40"; "`exploited` is true once the advisory has an `exploited_day`"; "`overdue` is true when the highest accepted `day` is greater than `fix_by`." — W2
- **S1-R29** `GET /exposures` → `{"exposures": [...], "has_more": bool}`: "the open exposures in `deployment_id` order, then `advisory_id`. A team sees only its own deployments' exposures; ops sees all." Query `deployment_id`, `limit` (1–500, default 100), `after` (`<deployment_id>/<advisory_id>`). Unknown / other team's `deployment_id` → 404; bad `limit` or `after` → 422. — W2

### Plans (§10)
- **S1-R30** `POST /plans` (ops) `{"day","slots"}` → `201 {"plan": {"day","slots","upgrades":[{deployment_id, package, version}]}}`; "`slots` is an integer from 0 to 1,000. … There is one plan per day: asking for a plan for a day that already has one is `409 already_planned`." "An upgrade closes an exposure when the advisory's ranges do not contain the upgrade's version. A plan changes nothing a deployment runs." — W2

### Risk (§11)
- **S1-R31** "weight = criticality × severity × (10 if the advisory's exploited_day ≤ d else 1) × (5 if d > fix_by else 1) with the criticality the deployment has on day `d`". — W2
- **S1-R32** `GET /summary` (ops) → `{"day","open_exposures","overdue","exploited_open","risk"}` "as of the highest accepted `day`". — W2
- **S1-R33** "A quarter's **loss** is the sum, over its days, of the weights of the exposures that hold once that day's plan has been carried out." (objective; lower is better than §14's starting policy) — W4, W5

### Retries (§12)
- **S1-R34** Releases, advisories, exploited, scans, changes, tokens and plans "require an `Idempotency-Key` header of 1 to 200 characters; a missing or invalid one is `422 validation_failed`." — W1
- **S1-R35** "Keys are scoped to the caller, not to its token … Repeating a request with the same key and the same body returns the first response again, status and body, and changes nothing … That includes a first response that was a refusal. The same key with a different body or on a different path is `409 idempotency_key_reuse`. A repeat is recognised before the `stale_time` check … A repeat is recognised after a restart of the container." — W1

### State transfer (§13)
- **S1-R36** "`GET /_test/export` returns a JSON document from which `POST /_test/import` restores the service: the teams, deployments and tokens of the reset, every release, advisory, scan, change, new token, exposure and plan, the highest accepted `day`, and the completed responses of §12. A successful import returns `204`. After an import, the service behaves as the exporting one would have. … An import of a document the service did not produce is `422 validation_failed` and changes nothing." — W1

### Starting policy (§14)
- **S1-R37** The §14 policy is "a starting point, not a requirement"; "A service that plans better than this policy ends the same quarter with a lower [loss]." — W2 (baseline), W4/W5 (improve)

## Work items

| Item | Seat | Owns | Covers | Acceptance |
|---|---|---|---|---|
| S1-W1 HTTP shell, durability, retries, transfer | Builder A | `stage-1/Dockerfile`, `stage-1/RUN.md`, `stage-1/exposure/core.py`, `server.py`, `journal.py`, `__main__.py`, `stage-1/tests/test_server*.py` | R6–R10 (stale/max day), R14–R18 (envelope, order, 401/403), R34–R36 | image builds and serves `/health` < 60 s; check order exactly as §4; idempotent repeat incl. refusals, after `docker kill` restart; 50 concurrent requests < 1 s; export→import→identical behaviour; foreign document 422 changes nothing |
| S1-W2 Domain: fleet, feed, scans, exposures, summary, baseline plan | Builder B | `stage-1/exposure/domain.py`, `versions.py`, `routes.py`, `planner.py` (until W5), `stage-1/tests/test_domain*.py`, `test_versions.py`, `test_planner.py` | R1–R5, R10 (windows), R11–R13, R15 (bodies), R17 (reset validation), R19–R33, R37 | unit tests for every rule above; route table complete for every §5–§11 endpoint; planner obeys rules 3/4 |
| S1-W3 Spec contract suite (black box) | Reviewer | `stage-1/tests/contract/` | all R | black-box HTTP checks derived from the spec text (not from shipped checks), runnable against any base URL |
| S1-W4 Loss measurement tooling | Optimizer | `stage-1/tools/` | R33, R37 | plays `world_1` quarters against two URLs (baseline build vs candidate), prints loss and `held.quarter_score`; audit passes |
| S1-W5 Planner improvement | Optimizer (after W2 merges) | `stage-1/exposure/planner.py`, `stage-1/tests/test_planner.py` | R3, R4, R33 | lower mean loss than the §14 baseline on ≥ 5 seeds, audit clean, rules 3/4 unit-tested, plan < 1 s at full data volume |

## Status

| Item | Status | Commit → merge | Evidence |
|---|---|---|---|
| S1-W1 | merged | e48256d → 8e2b2eb | Reviewer PASS (shell): unit 23/23 |
| S1-W2 | merged | ccb6ad0/e0cfe25 → b23d700 | Reviewer PASS: contract 349/349 in container; isolated check claimed 1 |
| S1-W3 | merged | 0fd4775 → fb1229a; e9475f0 → 7d30f11; e20dc8f → 8ca6fee | contract suite 349 checks + perf probe |
| S1-W4 | merged | 4f6ca21 → 82ecfcb | Reviewer PASS: in-process §14 baseline = service loss (seed 101 small/default) |
| S1-W7 | merged | 649f1c8 → 2196a09 | Reviewer PASS: 50 in flight max 0.297 s (was 1.547 s, 22/50 over) |
| S1-W8 | merged | 34ebfab → 34b9037 | Reviewer PASS: 9,992-entry import 2.59 s |
| S1-W6 | merged | ba21596 → 493a7ce | Reviewer PASS: export 0.34 s, import 2.59 s, kill→healthy 4.09 s |
| S1-W5 | merged | 23781d4 → see merge | Reviewer PASS: unseen seeds 201–205 mean score default 54.2, small 33.6; audit clean; plan 0.235 s worst |
| Stage | **STAGE PASS** (Reviewer) | main 84bbe25 | isolated factory_check claimed stage 1, 8/8 (checks/20261219-164657-reviewer-s1-gate-84bbe25-s1-isolated); clean RUN.md build healthy < 0.5 s; contract 347 + 2 restart-skipped (349/349 with restart on identical code); spec walk R1–R37 no findings |

Known, not blocking: journal `_load` accepts a newline-terminated line that is corrupt mid-way and would fail at start-up instead of being cut off (needs a tear inside an fsynced line).
