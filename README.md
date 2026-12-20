# Shuvo Agent Factory: Starfield x BAND Dark Factory

**Team:** Mahathir Mohammad Shuvo (solo) · **Track:** Exposure · **Band Desktop:** five Claude Code seats
(Lead and Reviewer on claude-opus-5-5; Builder A, Builder B and Optimizer on claude-sonnet-5-5)

A five-seat software factory in Band Desktop took one human task and built the Exposure service through all four
stages in about 12 hours. Every line of code under `stage-N/` came out of the room: the Lead planned and merged, two
builders built in parallel, the Reviewer passed or rejected every merge, and the Optimizer owned the numbers.

## Results

| Stage | Folder | Closed by the Lead | Judged-mode (isolated) check |
|---|---|---|---|
| 1 | `stage-1/` | 10:51 UTC, `b891f40` | Reviewer's gate on `84bbe25`: claimed stage 1 |
| 2 | `stage-2/` | 13:29 UTC, `473af03` | Reviewer's gate on `5ccac00`: claimed stage 2 |
| 3 | `stage-3/` | 19:04 UTC, `9dfe965` | Reviewer's re-gate on `aba442d`: claimed stage 3 |
| 4 | `stage-4/` | not closed: the run was stopped at 20:40 UTC | final check of `main` (`fe28bb8`) on a fresh clone: suites 1-4 pass, **claimed stage 4** |

**Highest stage reached: 4** on the shipped checks (the shipped checks are a part of what is judged).

## The run

- **One human input:** the task, posted at 08:29 UTC on 19 Dec 2026 (the first message in `room.json`). No other
  human message is in the room.
- **Delivery time:** 12 h 11 m from the first to the last seat event (08:29 to 20:40 UTC), including 31 minutes
  when the laptop slept and the seats waited.
- **Stopped during stage 4:** the operator had to stop the seats at 20:40 UTC (the laptop was needed for other work
  and the plan's weekly limit was nearly used). Nothing was posted in the room; the seats' processes were stopped.
  The stage-4 folder on `main` is submitted as the band left it; three stage-4 items were still open on their
  branches (`builder-a/S4-W3`, `optimizer/S4-W4`, `reviewer/S4-W5`).
- **Spend:** 1.6 million output tokens, $144.85 at the event's list prices (details in `FACTORY.md`).
- **History:** 205 commits by the seats across `main` and 53 seat branches, with 70 merge commits on `main`; nothing was
  amended, rebased or squashed. The first commit is the empty repository the factory starts from; the last one adds
  this documentation.

## How to read this repository

| Path | What it is |
|---|---|
| `FACTORY.md` | The factory: seats, how a stage flows, design choices and their cost, how it caught bad work, measured time and spend, what failed, how to stand it up |
| `mandates/` | One mandate per seat, named after the seat; each starts with its harness, model and effort |
| `room.json` | The Band room of the submitted run, downloaded from the Band console (full room transcript). One value is redacted: a seat printed the operator's Git configuration, which holds a personal e-mail address; it reads `[REDACTED]`. Nothing else was changed. |
| `usage.json` | Tokens per model from `python -m harness usage`, read from the five seats' session logs |
| `stage-1/` ... `stage-4/` | One complete service per stage: `Dockerfile`, `RUN.md`, source (`exposure/`), tests, tools, the requirements ledger (`REQUIREMENTS.md`) and the rulings (`DECISIONS.md`) |
| `factory/` | What stands the factory up: the seat roster, the role texts and rules the mandates are built from, and the tools the seats and the operator used |

## Run a stage

Each `stage-N/RUN.md` builds and serves that stage from a clean container. The event harness checks a stage with
`python -m harness run --repo <this repository> --stage N` from the event kit, and
`python -m harness check <this repository> --track exposure` reports no problems for this repository.
