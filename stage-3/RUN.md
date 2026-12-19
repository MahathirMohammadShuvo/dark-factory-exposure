# Exposure, stage 3

Dependencies between packages and reading the past, on top of ecosystems, yanks, freezes and
the operations dashboard.

Build and start the service on port 8080 (run in this folder; needs only Docker):

```sh
docker build -t exposure-stage-3 . && docker run -e PORT=8080 -p 8080:8080 -v exposure-stage-3-data:/data exposure-stage-3
```

`GET http://localhost:8080/health` answers `200` when it is ready.

- Dashboard: open `http://localhost:8080/dashboard` in a browser and paste the ops token.
- Dependencies: a release may list what it `requires`; each exposure's `via` names the
  top-level packages that bring the vulnerable one in.
- Reading the past: `GET /exposures`, `GET /summary` and `GET /deployments/{id}` take
  `as_of=<day>` and show the fleet as it stood at the end of that day, up to the highest
  accepted day.
- Stage-2 and stage-1 import: send that service's `GET /_test/export` document to
  `POST /_test/import`. The past then begins at the highest day the document had accepted:
  an earlier `as_of` is `422`.
- `PORT` is the port the service listens on, on all interfaces.
- State is kept in `$DATA_DIR` (default `/data`), here the volume `exposure-stage-3-data`. It
  survives a restart of the container, including a kill, and a new container on the same
  volume. To start empty, remove the volume (`docker volume rm exposure-stage-3-data`).
- Nothing is fetched at run time: the service uses only the Python standard library, and the
  dashboard loads nothing from any other host.

## Layout

| Path | What |
|---|---|
| `exposure/server.py` | HTTP, check order, retries, state transfer |
| `exposure/journal.py` | the write-ahead journal (durability and export) |
| `exposure/routes.py`, `domain.py` | the endpoints and the rules |
| `exposure/versions.py` | each ecosystem's version text and order |
| `exposure/history.py` | the dated record behind `as_of` |
| `exposure/planner.py` | the patch plan |
| `exposure/dashboard.py`, `static/` | the dashboard page |
| `tools/` | load test and plan measurement (not part of the service) |

## Tests

The tests need `pytest` and `httpx` on the machine that runs them (they are not in the image,
and the service does not use them). The dashboard tests also need `playwright` with its
Chromium, and skip without it. Run these in this folder:

```sh
python -m pip install pytest httpx playwright && python -m playwright install chromium

# unit, service and dashboard tests: they start what they need
python -m pytest tests --ignore=tests/contract -p no:cacheprovider

# black-box contract checks: against a running service (see above)
python -m pytest tests/contract -p no:cacheprovider --base-url http://127.0.0.1:8080
```

For the contract checks of the imports, start a stage-1 and a stage-2 service too and add
`--stage1-url` and `--stage2-url`, each `http://127.0.0.1:<its port>`.

`python tools/load.py` builds the image, fills it to the full data volume and times import,
export, restart and every request against their limits (needs Docker; takes some minutes).
