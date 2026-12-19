# Stage-1 contract suite (S1-W3, Reviewer)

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
