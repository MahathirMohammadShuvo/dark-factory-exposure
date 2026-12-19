# Stage 3 — requirements ledger

Source: `starfield-buildathon-2026/challenges/exposure/spec/stage-3.md`. "The stage-1 and
stage-2 requirements continue to apply, with the changes below" — every S1-R and S2-R item
(see `stage-1/REQUIREMENTS.md`, `stage-2/REQUIREMENTS.md`) still holds, and the stage-2
contract suite must keep passing except where stage 3 changes a rule. Decisions D1–D23 carry
over; stage-3 decisions start at D24 in `DECISIONS.md`.

## Requirements

### Requirements on releases
- **S3-R1** "A release may carry `"requires"`: a list of up to 10 requirements, each naming another package of the same ecosystem and a range of its versions" (`{"package", "range": {"introduced", "fixed"}}`). — W1
- **S3-R2** "A release without `requires` requires nothing. Ranges are as in §3, in the ecosystem's order. A requirement names a package other than the release's own, at most once per release. The package it names need not have a release yet. The release record always shows `requires`, `[]` when there is none." — W1
- **S3-R3** "A package **requires** another on a deployment when the release of the version the deployment runs lists it. The requirement **holds** when the deployment runs the required package at a version inside the requirement's range." — W1 (domain), W4 (planner)

### Top-level packages
- **S3-R4** "A package a deployment runs is **top-level** when no other package the deployment runs requires it. Every exposure gains `via`: the top-level packages from which the exposure's package can be reached by following requirements between packages the deployment runs, including the package itself when it is top-level. Each is named by its package name, in package order, without repeats; the list is empty when no top-level package reaches it." — W1

### Plans
- **S3-R5** Rule 3 addition: "After a deployment's upgrades in a plan are carried out together, every requirement of an upgraded package holds, and so does every requirement on an upgraded package." — W1 (validator), W4
- **S3-R6** Rule 4 replaced: "A plan's upgrades take fewer than `slots` slots only when no set of upgrades of one deployment, which rule 3 allows to be added to the plan together, would close an open exposure." "A deployment's upgrades on one day are carried out at the same time." (worked example: api/worker/libz) — W4

### Reading the past
- **S3-R7** "`GET /exposures` and `GET /summary` accept an `as_of` query parameter: a day, an integer from 0 to the highest accepted `day`. Anything else is `422 validation_failed`, checked after `limit` and `after`." — W2
- **S3-R8** "With `as_of`, the response shows the fleet as it stood at the end of that day, after every request whose `day` was at most `as_of`, and nothing later": exposures open at the end of that day "with the `version` and `via` they had then"; "`exploited` is whether the advisory's `exploited_day` is at most `as_of`, and `overdue` whether `as_of` is greater than `fix_by`"; summary `day` is `as_of`, counts and risk "with weights on that day (§11)". "Every other query parameter of `GET /exposures` applies as without `as_of`." — W2
- **S3-R9** "`GET /deployments/{deployment_id}` accepts `as_of` too … the criticality and windows it had then, what its latest scan up to that day reported, and that scan's `day` as `last_scan_day` (`null` when there was none)." — W2

### Upgrades
- **S3-R10** "`POST /_test/import` also accepts a document exported by the stage-2 service. Its releases require nothing, every package keeps its ecosystem, and the quarter continues … A response completed before the export is repeated exactly as it was. After such an import, `as_of` must also be at least the highest `day` the document records; earlier is `422 validation_failed`." — W3

### Starting policy
- **S3-R11** §14 with: "an upgrade is added only when rule 3 allows it … the version it moves to is the oldest that closes the exposure and that rule 3 allows. … When a walk adds an upgrade, walk the list again. When a walk adds nothing, take the first exposure on the list that a set of upgrades of its deployment, which rule 3 allows to be added to the plan together, would close; add such a set with the fewest upgrades and walk again. Stop when there is none." — W4 (baseline in tools), W4 (improve)

## Work items

| Item | Seat | Owns | Covers | Acceptance |
|---|---|---|---|---|
| S3-W1 Requires, via, rule-3 validator | Builder B | `stage-3/exposure/domain.py`, `routes.py`, `tests/test_domain*.py` | R1–R5 | strict `requires` parsing; `via` on every exposure, kept current on every scan; `fleet.upgrade_set_allowed(deployment, {package: Version})` implementing rule 3 incl. the new sentence; history hook calls per D30 |
| S3-W2 History and `as_of` | Builder A | `stage-3/exposure/history.py`, `tests/test_history*.py` (+ `as_of` parsing in `routes.py` via Builder B) | R7–R9 | interface per D30; exact past views for exposures, summary and deployments; fast at full volume (≤ 0.3 s per call at 180 days) |
| S3-W3 Stage-2 import and `as_of` floor | Builder A | `stage-3/exposure/journal.py`, `server.py`, `tests/test_server*.py`; dashboard `via` (optional) | R10 | a stage-2 export (`stage-2/` at 473af03) imports, responses byte-identical, `as_of` floor enforced and kept across restart and re-export |
| S3-W4 Planner and baseline | Optimizer | `stage-3/exposure/planner.py`, `tests/test_planner.py`, `tools/` | R5, R6, R11 | rules 3 and 4 (set form) hold and are tested incl. the spec's api/worker/libz example; baseline = stage-3 starting policy; beats it on untuned `world_3` seeds over all PROFILES; plan < 1 s at full volume |
| S3-W5 Stage-3 contract suite | Reviewer | `stage-3/tests/contract/` | all | black-box checks from the stage-3 text incl. a model-checked past |

## Status

| Item | Status | Commit → merge | Evidence |
|---|---|---|---|
| S3-W1 | merged | 66ffb38 (via bb1247e) → f007e89 | Reviewer PASS (non-plan), then joint: contract 575/2 |
| S3-W2/W3 | merged | 66f34f7 (via bb1247e) → f007e89 | Reviewer PASS: stage-2 import 9 responses byte-identical, floor kept; history months 3/3 vs model |
| S3-W6 | merged | 51e59b6 + d30c31f = bb1247e → f007e89; b1779f3 → ecd608a | Reviewer PASS: import 3.70–4.75 s, kill→healthy ~4.2 s; D31 guard test |
| S3-W4 | merged | 57f3f73 → 9725674 | Reviewer PASS on rules: contract 575/2 incl. spec example and two rule-4 attacks; untuned seeds 201–202 mean 68.2 |
| S3-W4b | merged | d2ca8c6 | Reviewer PASS: contract 575/2; dense fleet 1000 slots 0.50–0.52 s (was 1.24–1.45 s), 3 deadline cuts logged; untuned seed 201 mean 68.8 |
| S3-W5 | merged | a93ab8e → afac582; ec682ce → 8fd0180; 2fbcb9f → 8ced108 | contract suite + attacks |
| S3-W7 | merged | 798358f → 44daadd | Reviewer PASS: 9 gap tests, no defect |
| S3-W8 | merged | e608cc7 → cea3f58 | Reviewer PASS: dashboard 8/8, via readable at 320/1366 px |
| S3-W9 | merged | aefac75 → a3dcc9e | Reviewer PASS: RUN.md followed from clean archive, state kept |
| S3-W10 | merged | aba442d | Reviewer PASS: export median 0.16 s at 96 % host load (was 0.83 s) |
| Stage | **STAGE PASS** (Reviewer) | main 724b9dc + S3-W9/W10 (aba442d) | isolated factory_check stage 1 8/8, stage 2 12/12, stage 3 6/6, claimed 3 (checks/20261220-005312-reviewer-s3-regate-aba442d-s3-isolated); contract 575/2; load median import 4.12 s, restart ~4.4 s, export 0.16 s; spec walk R1–R11 |
