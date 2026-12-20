"""Run one command while holding the machine-wide lock for heavy work.

The seats of a factory share one machine. Image builds, the event's check tool, browser
tests and long simulations overload it when they overlap, and an overloaded check can fail
on timing alone. Every heavy run therefore goes through this script: it waits for the lock,
runs the command with its output streamed, and releases the lock when the command ends.
The operating system drops the lock if the process dies, so a crash never leaves it stuck.

Usage:
    python run_locked.py [--cwd DIR] [--label TEXT] [--max-wait SECONDS] -- COMMAND [ARG ...]

Exit status: the command's own status, or 75 when the lock was not free within --max-wait.
"""
import argparse
import datetime
import os
import pathlib
import subprocess
import sys
import time

LOCK = pathlib.Path(os.environ.get("FACTORY_LOCK", pathlib.Path(__file__).with_name("heavy.lock")))
HOLDER = LOCK.with_name(LOCK.name + ".holder")
POLL_SECONDS = 5
EX_TEMPFAIL = 75


def try_lock(handle) -> bool:
    """Take an exclusive lock on the first byte of `handle` without blocking."""
    try:
        if os.name == "nt":
            import msvcrt  # pylint: disable=import-outside-toplevel
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl  # pylint: disable=import-outside-toplevel
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def holder() -> str:
    """Who holds the lock, as the holder recorded it."""
    try:
        return HOLDER.read_text(encoding="utf-8").strip() or "unknown"
    except OSError:
        return "unknown"


def wait_for_lock(handle, max_wait: float) -> bool:
    """Block until the lock is ours or `max_wait` seconds have passed."""
    deadline = time.monotonic() + max_wait
    announced = False
    while not try_lock(handle):
        if time.monotonic() >= deadline:
            return False
        if not announced:
            print(f"[run_locked] waiting for the heavy-work lock, held by: {holder()}", flush=True)
            announced = True
        time.sleep(POLL_SECONDS)
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--cwd", default=None, help="directory to run the command in")
    parser.add_argument("--label", default="", help="who is running what, shown to waiting seats")
    parser.add_argument("--max-wait", type=float, default=3600, help="seconds to wait for the lock")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="the command, after --")
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("give the command to run after --")
    LOCK.touch(exist_ok=True)
    with open(LOCK, "r+b") as handle:
        if not wait_for_lock(handle, args.max_wait):
            print(f"[run_locked] lock still held after {args.max_wait:.0f}s by: {holder()}", flush=True)
            return EX_TEMPFAIL
        started = datetime.datetime.now().isoformat(timespec="seconds")
        HOLDER.write_text(f"{args.label or ' '.join(command)[:120]} (pid {os.getpid()}, since {started})",
                          encoding="utf-8")
        print(f"[run_locked] lock taken at {started}", flush=True)
        try:
            return subprocess.run(command, cwd=args.cwd, check=False).returncode
        finally:
            HOLDER.write_text("", encoding="utf-8")
            print("[run_locked] lock released", flush=True)


if __name__ == "__main__":
    sys.exit(main())
