# Stage 2 — requirements ledger

Source: `starfield-buildathon-2026/challenges/exposure/spec/stage-2.md`. "The stage-1
requirements continue to apply, with the changes below" — every S1-R item of
`stage-1/REQUIREMENTS.md` still holds here (with "package" meaning a package in its
ecosystem), and the stage-1 contract suite must keep passing except where stage 2 changes the
rule. Decisions D1–D13 carry over; stage-2 decisions start at D14 in `DECISIONS.md`.

## Requirements

### Ecosystems
- **S2-R1** "Every package belongs to an **ecosystem**: `plain`, `wren`, `heron` or `crane`. A package is its ecosystem and its name together … each with its own releases and advisories. A deployment may run both." — W2
- **S2-R2** "A release, an advisory and each entry of a scan's `packages` may carry `"ecosystem"`. Without it, the package is in `plain`. Any other value is `422 validation_failed`. Wherever §1-§14 speak of a package, they mean a package in its ecosystem." — W2
- **S2-R3** "Every record that names a package carries its ecosystem beside it" (release, advisory, deployment `packages`, exposure, plan upgrade). — W2, W5
- **S2-R4** "A deployment's `packages` are in order of ecosystem name, then package name, each compared as a string (§3)." — W2
- **S2-R5** "`GET /exposures` takes one more optional query parameter, `ecosystem`: only the exposures of packages in that ecosystem. Any other value is `422 validation_failed`." — W2

### Versions
- **S2-R6** "Where a version is expected (a release, a range, a scan), text that is not a version of the package's ecosystem, or is longer than 64 characters, is `422`. A range's bounds are in its advisory's ecosystem." — W1, W2
- **S2-R7** "Two versions are **the same version** when neither is older than the other, even when they are written differently. Every rule that compares versions uses this order, and every rule about a released version means the same version, not the same text." — W1, W2, W5
- **S2-R8** "Records keep a version as the request that gave it wrote it: a release as released, ranges as published, a deployment's `packages` and an exposure's `version` as the latest scan wrote them, and an upgrade as the plan wrote it." — W2, W5
- **S2-R9** number = "non-negative integer written in decimal with at most 9 digits and no leading zero". `plain` "As §3". — W1
- **S2-R10** `wren` syntax and order (spec "wren": MAJOR.MINOR.PATCH, `-` pre-release, `+` build; rules 1–4; numeric pre-release identifiers must be numbers; build metadata ignored). — W1
- **S2-R11** `heron` syntax and order (optional epoch `N!`, release of 1–5 numbers, at most one suffix `aN`/`bN`/`rcN`/`.postN`/`.devN`; order epoch, release zero-padded, suffix `.dev` < `a` < `b` < `rc` < none < `.post`, then suffix number). — W1
- **S2-R12** `crane` syntax and order (optional epoch `N:`, upstream starting with a digit, optional `-revision`; chars `0-9A-Za-z.+~`; digit runs ≤ 9 digits, leading zeros allowed; missing revision is `0`; alternating non-digit/digit runs; `~` < end of run < letters < `.` < `+`; digit runs as numbers, empty = 0). — W1

### Plans
- **S2-R13** "the upgrades of one `wren`, `heron` or `crane` package to the same version take one slot together, on however many deployments. Each upgrade of a `plain` package takes a slot of its own." Rule 3: "A plan's upgrades take at most `slots` slots, with at most one upgrade per deployment and package." Rule 4: "A plan's upgrades take fewer than `slots` slots only when no further upgrade allowed by 3 would close an open exposure." — W5

### Yanks
- **S2-R14** `POST /yanks` (feed) `{"ecosystem"?, "package", "version", "day"}` → `200 {"yank": {ecosystem, package, version (as released), day}}`. "A version that has not been released is `409 unknown_release`; a release already yanked is `409 already_yanked`. A yank takes an `Idempotency-Key` as in §12." — W2
- **S2-R15** "From the yank on, no plan upgrades to the yanked release … A scan may still report a yanked release." — W2, W5

### Freezes
- **S2-R16** `POST /freezes` (team own deployments, ops) `{"deployment_id", "from", "until", "day"}` → `201 {"freeze": {...}}`. "`from` is a day, at least `day`; `until` is a day, at least `from`. An unknown deployment, or another team's to a team, is `404 not_found`. A freeze takes an `Idempotency-Key`." — W2
- **S2-R17** "A deployment is frozen on every day from `from` to `until` of each of its freezes. On a day it is frozen, a plan has no upgrade of it, whatever its windows." — W2, W5

### Upgrades (state transfer from stage 1)
- **S2-R18** "`POST /_test/import` also accepts a document exported by the stage-1 service. Every package in it is in `plain`, and the quarter continues from where the export left it. A response completed before the export is repeated exactly as it was." — W4

### Dashboard
- **S2-R19** "`GET /dashboard` serves a page for the operations team and needs no token. It is served by the service itself and loads nothing from any other host." — W3
- **S2-R20** `data-testid`s: `dashboard-token`, `dashboard-open`, `dashboard-refresh` (keeps token and filter), `dashboard-error` ("Visible, with a message, when the token is not the ops token. No part of the fleet is shown with it. Absent or hidden otherwise"), `summary-day|open-exposures|overdue|exploited-open|risk` ("each as a plain decimal integer"), `exposures-ecosystem` (`select`, five options: "" and the four ecosystems), `exposures` (children = "the first 50 exposures of `GET /exposures` in the chosen ecosystem, in that order"), `exposure-{d}/{a}`, `-package` (`heron libz`), `-version`, `-due` (fix_by), `-state` (`exploited` / else `overdue` / else `open`). — W3
- **S2-R21** "Before `dashboard-open` succeeds, no `summary-*` or `exposure-*` element is visible." — W3
- **S2-R22** App rubric: "a UI that is coherent, presentation-ready, responsive and clear in the states the stage-2 spec identifies, over code another developer could maintain". — W3

### Starting policy
- **S2-R23** "The policy of §14 applies, with every package in its ecosystem, every version compared in that ecosystem's order, slots counted as in "Plans", no deployment frozen on the plan's day and no yanked release. The version an upgrade moves to is the oldest that closes the exposure and leaves the plan's upgrades taking at most `slots` slots; an exposure that no such version closes is passed over … The upgrade it adds names the release as it was released." — W5 (baseline in tools), W5 (improve)

## Work items

| Item | Seat | Owns | Covers | Acceptance |
|---|---|---|---|---|
| S2-W1 Ecosystem versions | Builder A | `stage-2/exposure/versions.py`, `stage-2/tests/test_versions*.py` | R6, R7, R9–R12 | interface in the S2 handoff; unit tests for every syntax and order rule, written from the spec text; keeps the stage-1 functions working for `plain` |
| S2-W2 Ecosystem domain, yanks, freezes | Builder B | `stage-2/exposure/domain.py`, `routes.py`, `stage-2/tests/test_domain*.py` | R1–R8, R14–R17 | every stage-1 test still green; new unit tests; planner accessors for yanked releases and frozen days posted in the room |
| S2-W3 Dashboard | Builder A (after W1) | `stage-2/exposure/dashboard.py`, `stage-2/exposure/static/*`, the `/dashboard` route in `server.py`, `stage-2/tests/test_dashboard*.py` | R19–R22 | all test ids; states (before open, loading, error, empty, data); responsive; no external hosts; browser-tested |
| S2-W4 Stage-1 import | Builder A | `stage-2/exposure/journal.py`, `server.py` | R18 | a stage-1 service's export (from `stage-1/` at b891f40) imports; quarter continues; repeated keys return the stage-1 responses byte-identical |
| S2-W5 Planner and baseline | Optimizer | `stage-2/exposure/planner.py`, `stage-2/tests/test_planner.py`, `stage-2/tools/` | R13, R15, R17, R23 | §-stage-2 starting policy as the in-process baseline; candidate beats it on `world_2` seeds with audit clean; slot rules unit-tested; plan < 1 s at full volume |
| S2-W6 Stage-2 contract and browser suite | Reviewer | `stage-2/tests/contract/` | all | black-box checks from the stage-2 text, incl. Playwright checks of the dashboard |

## Status

| Item | Status | Commit → merge | Evidence |
|---|---|---|---|
| S2-W1 | merged | da16962 → 411d477 | Reviewer PASS: 0 disagreements vs independent oracle (120k strings, 240k pairs) |
| S2-W2 | merged | 649ec5a (via c569f15) → 068bc10 | Reviewer PASS: contract 522/524 (2 by design) with W5a |
| S2-W3 | merged | bb3d66b → 6581bf7 | Reviewer PASS: 8 Chromium dashboard checks, 0 foreign requests |
| S2-W4 | merged | 2740e24 → 64217c7 | Reviewer PASS (re-verified on proper trial): contract 523/2 with stage-1 import; kill probe 3,611 acknowledged writes, 0 lost |
| S2-W5a | merged | c569f15 → 068bc10 | Reviewer PASS: slot rules code read, model-checked months |
| S2-W5b | merged | 8909859/fbc3b41 → 23d63a4 | Reviewer PASS: untuned seeds default 61.9, small 37.6, largest 69.6; audit clean |
| S2-W5c | closed, no change | | gains flattened (Optimizer) |
| S2-W6 | merged | c31a8de → c8ddefa; f1a5c66 → a026721 | contract + browser suite, 525 checks |
| S2-W7 | merged | d2cb828 → 7bdf359; 6dbefd8 → ab9c1fd | 15 gap requirements tested, all pass |
| S2-W8 | merged | 755092c → see merge | Reviewer PASS: contract 523/2; kill probe 3,398 writes 0 lost; untuned seeds 204–206 slowest 63/157/94 ms, scores 54.1/60.5/64.1 |
| S2-W9 | merged | c964cf9 | Reviewer PASS: RUN.md followed in clean build; state kept across kill/start and new container |
| Stage | **STAGE PASS** (Reviewer) | main 5ccac00 (+ S2-W9 RUN.md) | isolated factory_check: stage 1 8/8, stage 2 12/12, claimed stage 2 (checks/20261219-192308-reviewer-s2-gate-5ccac00-s2-isolated); contract 521 + 4 skipped (2 by design, 2 restart passed separately); dashboard by hand at 1366/375 px; spec walk R1–R23 |
