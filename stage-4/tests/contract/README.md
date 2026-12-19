# Stage-4 contract suite (Reviewer)

Carried from stages 1-3 and extended for stage 4.

Carried from stage 1 (S1-W3) and extended for stage 2.

Black-box HTTP checks written from `spec/stage-1.md` alone — not from the implementation and
not from the shipped sample checks. Runs against any base URL.

```sh
# build and start the service (from the stage-1 folder)
docker build -t exposure-s1 stage-1
docker run -d --name exp-s1 -e PORT=8080 -p 18080:8080 exposure-s1

# run (EXPOSURE_RESTART_CMD enables the kill-and-restart checks)
EXPOSURE_RESTART_CMD="docker kill exp-s1 && docker start exp-s1" \
  C:/Users/User/df/.venv/Scripts/python.exe -m pytest stage-1/tests/contract \
  -p no:cacheprovider -q --base-url http://127.0.0.1:18080
```

| File | Covers |
|---|---|
| `test_auth_order.py` | §4 check order, §5 401/403/404 role table, `POST /tokens` |
| `test_validation.py` | §3 versions, ranges, names; every body's 422 cases; reset validation; Idempotency-Key header |
| `test_domain.py` | §6–§11 releases, advisories, exploited, scans, records, changes, exposure lifecycle, fix_by, overdue, summary, ordering, pagination |
| `test_plans.py` | §10 / §1 rules 3–4, one plan per day, windows, and a model-checked random month (every exposure list, summary and plan checked against the spec's own account) |
| `test_retries_transfer.py` | §12 replays (incl. refusals, after token rotation, concurrent), §13 export/import and foreign documents, §2 restart, 50 in flight, full data volume < 1 s |

## Stage 2 additions

`vorder.py` is the reviewer's own reading of the four ecosystems' version text and order, written
from the stage-2 spec only; the checks below use it as their oracle.

| File | Covers |
|---|---|
| `test_s2_versions.py` | valid/invalid text per ecosystem everywhere a version is taken, 64-char limit, unknown ecosystems, the same version written two ways (already_released, scan text kept, range bounds, yank answer), order pairs, a random 40-version order matrix per ecosystem |
| `test_s2_records.py` | `ecosystem` on every record (also plain), text kept as given, package order, a name in two ecosystems, `GET /exposures?ecosystem=`, `POST /yanks` and `POST /freezes` errors, roles, order, retries |
| `test_s2_plans.py` | slots shared per (ecosystem, package, version) and plain one each, rule 4 by slots, yanked never planned, frozen never planned, and a model-checked random month in four ecosystems |
| `test_s2_import.py` | a stage-1 export imports; every recorded response repeats byte for byte; the quarter continues (needs `--stage1-url`) |
| `test_s2_dashboard.py` | `/dashboard` in Chromium: no token needed, nothing shown before open, error for any non-ops token, summary fields, first 50 rows in order with package/version/due/state, ecosystem filter, refresh keeps token and filter, nothing loaded from other hosts |

```sh
python -m pytest stage-2/tests/contract -p no:cacheprovider -q --base-url http://127.0.0.1:18080 \
  --stage1-url http://127.0.0.1:18081
```

## Stage 3 additions

| File | Covers |
|---|---|
| `test_s3.py` | `requires` validation and records (D24), `via` (chains, diamonds, cycles, ecosystems, recomputation without reopening), rule 3 with requirements and the new rule 4 (the spec's api/worker/libz example at 2, 3 and 4 slots; brute-force search for any allowed closing set per deployment), `as_of` validation and semantics, and a model-checked random month whose every past day is read back with `as_of` (exposures, summary, deployment records, filters, team view) |
| `test_s3_import.py` | a stage-2 export imports, every recorded response (including a stage-2 refusal of a stage-3 body) repeats byte for byte, `as_of` below the document's highest day is 422 and the floor survives a re-export (needs `--stage2-url`) |

## Stage 4 additions

| File | Covers |
|---|---|
| `test_s4.py` | amendments and withdrawals (records, coverage from their moment, fix_by from the severity on the day read, `409 withdrawn`, every 422, roles, keys, stale), `since` (bounds, `before_publication` after `already_exploited`), late scans (the 14-day window, no rise of the highest day, effect between scans, `last_scan_day`), `known` (validation and hiding later knowledge), acceptances (answer, `accepted_until`, no overdue and zero weight while accepted, errors, rule 4 ignoring accepted), and a bitemporal model month whose every day is read back under several `known` values |
| `test_s4_import.py` | a stage-3 export imports, responses repeat byte for byte, nothing amended/withdrawn/accepted, scans and `as_of` below the document's highest day refused, the quarter continues with stage-4 requests, floor kept across re-export (needs `--stage3-url`) |

Carried checks updated: exposures carry `accepted_until`, advisories `amended_day` and `withdrawn_day`, and a stale scan is one more than 14 days late.
