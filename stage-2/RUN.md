# Exposure, stage 1

Build and start the service on port 8080 (run in this folder; needs only Docker):

```sh
docker build -t exposure-stage-1 . && docker run --rm -e PORT=8080 -p 8080:8080 exposure-stage-1
```

`GET http://localhost:8080/health` answers `200` when it is ready.

- `PORT` is the port the service listens on, on all interfaces.
- State is kept in `$DATA_DIR` (default `/data`). It survives a restart of the container,
  including a kill; a new container starts empty.
- Nothing is fetched at run time: the service uses only the Python standard library.

## Layout

| Path | What |
|---|---|
| `exposure/server.py` | HTTP, check order, retries, state transfer |
| `exposure/journal.py` | the write-ahead journal (durability and export) |
| `exposure/routes.py`, `domain.py` | the endpoints and the rules |
| `exposure/planner.py` | the patch plan |

## Tests

The tests need `pytest` and `httpx` on the machine that runs them (they are not in the image,
and the service does not use them). Run both commands in this folder:

```sh
python -m pip install pytest httpx

# unit and service tests: they start what they need
python -m pytest tests --ignore=tests/contract -p no:cacheprovider

# black-box contract checks: against a running service (see above)
python -m pytest tests/contract -p no:cacheprovider --base-url http://127.0.0.1:8080
```

`python tools/load.py` builds the image, fills it to the full data volume and times import,
export, restart and every request against their limits (needs Docker; takes some minutes).
