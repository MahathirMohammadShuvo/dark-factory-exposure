# Exposure, stage 2: ecosystems and the dashboard

Build and start the service on port 8080 (run in this folder; needs only Docker):

```sh
docker build -t exposure-stage-2 . && docker run --rm -e PORT=8080 -p 8080:8080 exposure-stage-2
```

`GET http://localhost:8080/health` answers `200` when it is ready.

- The operations dashboard is at `http://localhost:8080/dashboard`. The page needs no token;
  enter the ops token in it to read the fleet.
- A stage-1 service's state is taken over by sending its `GET /_test/export` document to this
  service's `POST /_test/import`. Its packages are then in the `plain` ecosystem.
- `PORT` is the port the service listens on, on all interfaces.
- State is kept in `$DATA_DIR` (default `/data`). It survives a restart of the container,
  including a kill; a new container starts empty.
- Nothing is fetched at run time: the service uses only the Python standard library, and the
  dashboard loads nothing from any other host.

## Layout

| Path | What |
|---|---|
| `exposure/server.py` | HTTP, check order, retries, state transfer |
| `exposure/journal.py` | the write-ahead journal (durability and export) |
| `exposure/routes.py`, `domain.py` | the endpoints and the rules |
| `exposure/versions.py` | each ecosystem's version text and order |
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

For the contract checks of the stage-1 import, start a stage-1 service too and add
`--stage1-url http://127.0.0.1:<its port>`.

`python tools/load.py` builds the image, fills it to the full data volume and times import,
export, restart and every request against their limits (needs Docker; takes some minutes).
