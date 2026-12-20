# FACTORY.md: a five-seat software factory in Band Desktop

One seat plans and integrates, two seats build in parallel, one seat verifies independently, and one seat owns
the numbers. Work moves only through the room, as small work items that each trace to quoted requirement text,
and nothing reaches the main branch until a seat that did not write it has built it, run it and passed it. The
human posts one task and then stays out of the room.

Everything below is measured from the submitted run (room `Factory`, 19-20 Dec 2026), its room log
(`room.json`), its Git history and `usage.json`. Times are UTC.

## Seats

| Seat | Handle | Model | Owns | Never does |
|---|---|---|---|---|
| Lead | `@shuvo1728/lead` | claude-opus-5-5 | the task as written, the requirements ledger, the work plan, rulings on unclear text, merges, stage copies, reports | write product code |
| Builder A | `@shuvo1728/builder-a` | claude-sonnet-5-5 | assigned work items and their tests, on its own branch and worktree | touch main, other seats' files or a finished stage |
| Builder B | `@shuvo1728/builder-b` | claude-sonnet-5-5 | same as Builder A; two builders let independent items run in parallel | same |
| Reviewer | `@shuvo1728/reviewer` | claude-opus-5-5 | verdicts (PASS or numbered findings), an acceptance suite written from the requirements, the judged-mode stage gate | change product code |
| Optimizer | `@shuvo1728/optimizer` | claude-sonnet-5-5 | measurable objectives the spec defines: a reproducible measurement, the baseline, improvement work items | trade a rule for a better number |

Every seat runs **Claude Code** at effort **high**. Each mandate starts with its `Harness`, `Model` and `Effort`
lines. The mandates are generic: they say how a seat works, never what the track asks.

## How a stage flows

1. **Ledger.** The Lead opens only the current stage's spec and writes `stage-N/REQUIREMENTS.md`: every
   requirement as `S<stage>-R<n>` with its quoted source text, grouped into work items `S<stage>-W<n>`, each with
   acceptance criteria and the files it owns. Rulings on ambiguous text go to `stage-N/DECISIONS.md` (D1-D43 in
   this run).
2. **Assignment.** Each handoff carries the complete task and stage requirements text, the work item, its
   acceptance criteria, absolute paths and the branch name. Items are split so no two seats edit the same files.
3. **Build.** A builder works in its own Git worktree on `<seat>/<work item>`, writes tests named after the
   requirement IDs, runs them and the event's checks in judged (isolated) mode, and hands over the commit with its
   numbers.
4. **Review.** The Reviewer rebuilds the commit from a clean `git archive`, runs its own acceptance suite (written
   from the requirement text, especially what the shipped checks never ask), the builder's tests and the event's
   checks, reads the diff for code written to the checks, and posts PASS or numbered findings.
5. **Merge.** Only passed work is merged, with merge commits, and every merge is posted with its hash.
6. **Measure.** Where the spec defines a score, the Optimizer measures the baseline and every improvement over
   fixed seeds and profiles and hands improvements through the same review.
7. **Stage gate.** The Reviewer builds the merged folder from a clean container following `RUN.md`, runs the
   judged check, confirms it claims this stage and not the next, and walks the ledger.
8. **Carry forward.** The Lead records the stage as passed, copies the finished folder to the next stage (no
   nested `.git`) and only then opens the next spec. Finished folders do not change again.

## Design choices and what they cost

- **Strong model where judgment is, cheaper model where volume is.** The Lead and the Reviewer (planning, rulings,
  verdicts) run Opus; the Builders and the Optimizer (implementation, measurement) run Sonnet. The Sonnet seats
  wrote 65% of the output tokens for 44% of the list-price cost. An all-Opus factory in practice runs used the
  subscription's weekly limit too fast for a 12-hour run.
- **Two builders, not one.** Independent work items run in parallel; it costs a second context per stage and a
  merge step. File ownership in the ledger keeps the builders apart.
- **A reviewer that never fixes code.** Rejections are visible in the room and the author fixes its own work; it
  costs a round trip per finding.
- **Tests from the spec, not from the checks.** The shipped checks are a sample of what is judged; the Reviewer's
  acceptance suite covers what the sample does not.
- **A seat for the numbers.** Score improvements need a measurement the band trusts; the Optimizer builds it while
  the builders build the service.
- **Branch per work item, merge commits only.** Every line of code traces to a work item, a handoff and a review in
  the room; history is never rewritten.
- **One heavy run at a time.** All seats share one laptop (4 cores, 12 GB RAM). Builds, judged checks and
  simulations go through a machine-wide lock (`factory/tools/run_locked.py`); overlapping checks fail on timing
  alone.
- **No seat waits for a human.** Claude Code still asks for a few shell commands in bypass mode, and Band would hold
  the seat for 30 minutes waiting for an answer. `factory/tools/deny_permissions.py` refuses every such request at
  once (3 refusals in this run), and the mandates tell seats to work around a refusal.

## How the factory catches bad work (examples from this run)

- **A stage folder that would have damaged its data.** At the stage-3 gate (18:30) the Reviewer posted finding 1:
  `stage-3/RUN.md` was still stage 2's. It built the stage-2 image tag and mounted stage 2's data volume, so
  following the two RUN.md files in turn would have started stage 3 on stage 2's journal. The finding went to the
  Lead and Builder A through the room; Builder A rewrote RUN.md for stage 3 (S3-W9, `aefac75`) and finished S3-W10
  (`342a297`, `aba442d`); the Reviewer re-ran the gate on `aba442d` (18:53, judged mode, claimed stage 3) and only
  then did the Lead close stage 3 (`9dfe965`, 19:04).
- **Failing work never reached main.** Builder B's S3-W1 (13:39) and Builder A's S3-W3 (14:13) failed stage 3's
  suite in judged mode on their own branches. Neither was merged until it passed; the Optimizer's S3-W4 passed
  stages 1-3 at 15:17.
- **Every merge was reviewed.** The Reviewer posted 37 PASS verdicts, each after rebuilding the commit from a clean
  archive, and numbered findings where work fell short.
- **Unclear text became a ruling, not a guess.** Where the spec could be read two ways, the seat that found it asked
  in the room and the Lead ruled (e.g. D43 in stage 4, after the Reviewer's reading of the import rule; the
  Reviewer's test for it is S4-W5).
- **The run survived an interruption.** The laptop slept from 11:20 to 11:51; the seats resumed by themselves.

## Measured time and spend

| Stage | Opened | Closed (ledger) | Wall clock | Judged-mode gate |
|---|---|---|---|---|
| 1 | 08:29 (task posted) | 10:51 `b891f40` | 2 h 22 m | Reviewer, `84bbe25`, 10:46: claimed stage 1 |
| 2 | 10:51 | 13:29 `473af03` | 2 h 38 m (incl. 31 m laptop sleep) | Reviewer, `5ccac00`, 13:23: claimed stage 2 |
| 3 | 13:29 | 19:04 `9dfe965` | 5 h 35 m | Reviewer, `aba442d`, 18:53: claimed stage 3 |
| 4 | 19:04 | not closed: stopped at 20:40 | 1 h 36 m | Builder B `S4-W1` 19:28 and Builder A `S4-W3` 20:07: suites 1-4 pass; operator's final check of main `fe28bb8` on a fresh clone (20 Dec): claimed stage 4 |

Delivery time from the room log (first to last seat event): 08:29:10 to 20:40:44, **12 h 11 m**.

Tokens from `usage.json`, priced at the event's list prices (USD per million tokens: Opus 4.00 input, 5.00 cache
write, 0.20 cache read, 20.00 output; Sonnet 2.00, 2.50, 0.10, 10.00):

| Model | Seats | Input | Cache write | Cache read | Output | List-price cost |
|---|---|---|---|---|---|---|
| claude-opus-5-5 | Lead, Reviewer | 1,846 | 1,422,444 | 316,186,232 | 561,163 | $81.58 |
| claude-sonnet-5-5 | Builder A, Builder B, Optimizer | 2,284 | 3,508,767 | 441,553,544 | 1,034,157 | $63.27 |
| **Total** | | 4,130 | 4,931,211 | 757,739,776 | 1,595,320 | **$144.85** |

The seats ran on a Claude Max subscription, so the list price is what the same work would cost through the API,
about $12 an hour of factory time.

Work per seat, from the room log and Git:

| Seat | Room messages | Tool calls | Commits |
|---|---|---|---|
| Lead | 84 | 214 | 64 |
| Reviewer | 48 | 460 | 32 |
| Builder A | 36 | 431 | 43 |
| Builder B | 29 | 294 | 31 |
| Optimizer | 24 | 423 | 35 |

Handoffs went in every direction: for example Lead to Reviewer 79 messages and Reviewer to Lead 46, Lead to each
builder 52, builders to the Reviewer 18 and 16, and the builders to each other 11 and 10.

## What we tried that failed

- **Turning permission prompts off in Band** (`--permission-prompts none`) broke seat start-up; the seats had to be
  recreated. The refusal loop above replaced it.
- **The harness's judged mode on native Windows** fails on backslash test paths; judged checks run inside WSL 2
  (`factory/tools/wsl/`).
- **`harness usage` on Windows paths** finds nothing; `factory/tools/wsl/usage.sh` copies only the seats' logs and
  runs it in WSL.
- **One model everywhere** (all Opus) worked in practice but used the plan's weekly limit too fast; hence the split.
- **Checks running side by side** on a 4-core laptop failed on timing; hence the lock.
- **Carrying a folder forward copies its RUN.md too.** The stage-3 RUN.md finding above came from that; the gate
  caught it, but a carry-forward checklist item would catch it earlier.
- **The run did not finish stage 4.** The operator had to stop the seats at 20:40 (the laptop was needed for other
  work and the plan's weekly limit was nearly used). Three stage-4 items were open: S4-W3 (Builder A), S4-W4
  (Optimizer) and S4-W5 (Reviewer); their branches are in this repository. Nothing was posted in the room to stop
  it: the seats' processes were stopped.

## Stand the factory up

Everything the factory uses is in `factory/` (the scripts use this laptop's paths, `C:\Users\User\df\...`; change
them to yours).

1. **Seats.** Band Desktop (0.6.2 here), signed in. `factory/seats.json` lists the five seats (name, handle, model,
   effort); `factory/create_seats.py` creates them as Band-run Claude Code agents whose live-linked instructions are
   their mandates, in permission mode *bypass*, with no library skills, no MCP servers besides Band's own, and the
   `Skill`, `WebFetch` and `WebSearch` tools disabled, so a seat's standing instructions are exactly its mandate.
2. **Mandates.** `factory/build_mandates.py` assembles `mandates/<seat>.md` from `factory/src/roles/*.md` and the
   shared rules in `factory/src/rules.md`. Change the roles or rules, never a mandate by hand.
3. **A run.** `factory/prepare_run.py --name <run> --track <track>` makes a fresh workspace and an empty result
   repository and writes the task text from `factory/dispatch-template.md`. Post that text once, addressed to
   `@lead`, in a fresh room with the five seats, and stay out of the room.
4. **Tools the seats call.** `factory/tools/factory_check.py` runs the event harness for one stage (judged mode in
   WSL 2 through `factory/tools/wsl/harness.sh`, set up by `factory/tools/wsl/setup.sh`; host mode natively) and
   takes the lock itself; `factory/tools/run_locked.py` wraps any other heavy command.
5. **Operator tools.** `factory/tools/deny_permissions.py` (the refusal loop), `factory/tools/watch_run.sh` (a
   read-only log of commits, checks and room activity) and `factory/tools/wsl/usage.sh` (`usage.json`).
