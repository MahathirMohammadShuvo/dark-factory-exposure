"""Deny every runtime permission request from the factory's seats, as soon as it appears.

Claude Code still asks before a few operations even in bypass mode (for example a recursive delete
of a path built from a variable). Band then waits up to half an hour for a human to answer, which
stalls the band and would make the human part of the run. Band does not let an owned runtime run
with Claude Code's own `--permission-prompts none`, so this policy loop does the same thing from
outside: anything that would prompt is refused within seconds, the seat sees the refusal, and its
mandate (rule 9) tells it to do the work another way. Every refusal is logged.

Usage:
    python deny_permissions.py --log <file> [--every SECONDS]
"""
import argparse
import datetime
import json
import pathlib
import subprocess
import time

BAND = pathlib.Path(r"C:\Users\User\AppData\Local\Band\band.exe")
ROSTER = pathlib.Path(r"C:\Users\User\df\factory\seats.json")
OWNER = "shuvo1728"


def band(*args: str) -> str:
    """Run the band CLI; an error yields empty output so one failed poll never stops the loop."""
    done = subprocess.run([str(BAND), *args], capture_output=True, text=True, check=False)
    return done.stdout if done.returncode == 0 else ""


def pending(handle: str) -> list[dict]:
    """The seat's permission requests that still wait for an answer."""
    try:
        listed = json.loads(band("permissions", "list", "--json", "--as", handle) or "[]")
    except json.JSONDecodeError:
        return []
    return [item["request"] for item in listed if isinstance(item, dict) and isinstance(item.get("request"), dict)
            and str(item.get("status", "")).lower() == "pending"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("--log", type=pathlib.Path, required=True)
    parser.add_argument("--every", type=float, default=10)
    args = parser.parse_args()
    seats = [f"{OWNER}/{s['handle']}" for s in json.loads(ROSTER.read_text(encoding="utf-8"))["seats"]]
    while True:
        for handle in seats:
            for request in pending(handle):
                band("permissions", "deny", str(request.get("id")), "--as", handle)
                line = {"at": datetime.datetime.now().isoformat(timespec="seconds"), "seat": handle,
                        "id": request.get("id"), "action": request.get("action"),
                        "detail": str(request.get("description") or "")[:300]}
                with args.log.open("a", encoding="utf-8") as log:
                    log.write(json.dumps(line) + "\n")
                print(f"denied {handle} {request.get('action')}", flush=True)
        time.sleep(args.every)


if __name__ == "__main__":
    main()
