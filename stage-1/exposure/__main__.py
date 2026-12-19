"""`python -m exposure`: serve on $PORT, keeping state under $DATA_DIR."""
from __future__ import annotations

import os
import signal

from .domain import Fleet
from .journal import Journal
from .routes import ROUTES
from .server import App, Server


def main() -> None:
    """Rebuild the state from the journal, then serve."""
    port = int(os.environ.get("PORT") or 8080)
    data_dir = os.environ.get("DATA_DIR") or "/data"
    os.makedirs(data_dir, exist_ok=True)
    app = App(ROUTES, Fleet.from_reset, Journal(os.path.join(data_dir, "journal.jsonl")))
    server = Server(("0.0.0.0", port), app)
    # Every answered request is already on disk, so stopping needs no clean-up.
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    print(f"exposure listening on 0.0.0.0:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
