"""Run the event's check tool for one stage, one run at a time across the whole factory.

The seats share one Windows machine. The event's harness is run two ways:

* `--mode isolated` (the default, and how entries are judged): inside WSL, because the
  harness hands Linux containers the test paths it builds on the host, and Windows paths
  do not resolve there. The service runs on an internal network with no outbound access.
* `--mode host`: natively on Windows, quicker, with outbound network. For iteration only.

Every run takes the machine-wide heavy-work lock (see run_locked.py) and writes its logs and
report into a new folder under --checks, named after the label, stage, mode and time.

Usage:
    python factory_check.py --kickoff DIR --track TRACK --repo DIR (--stage N | --all)
                            [--mode isolated|host] [--checks DIR] [--label TEXT]

Exit status: the harness's own status (75 if the lock stayed busy).
"""
import argparse
import datetime
import os
import pathlib
import re
import subprocess
import sys

TOOLS = pathlib.Path(__file__).resolve().parent
PYTHON = pathlib.Path(sys.executable)
WSL_DISTRO = os.environ.get("FACTORY_WSL_DISTRO", "Ubuntu-24.04")
WSL_HARNESS = TOOLS / "wsl" / "harness.sh"


def wsl_path(path: pathlib.Path) -> str:
    """`C:\\a\\b` as WSL sees it: `/mnt/c/a/b`."""
    resolved = path.resolve()
    drive = resolved.drive.rstrip(":").lower()
    return f"/mnt/{drive}" + resolved.as_posix()[len(resolved.drive):]


def out_dir(checks: pathlib.Path, label: str, scope: str, mode: str) -> pathlib.Path:
    """A new, unique folder for this run's logs and report (the harness refuses existing ones)."""
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "check"
    return checks / f"{stamp}-{slug}-{scope}-{mode}"


def harness_command(args, out: pathlib.Path) -> tuple[list[str], pathlib.Path | None]:
    """The command that runs the harness in the requested mode, and its working directory."""
    scope = ["--all"] if args.all else ["--stage", str(args.stage)]
    if args.mode == "host":
        return ([str(PYTHON), "-m", "harness", "run", "--track", args.track, "--repo", str(args.repo),
                 *scope, "--out", str(out)], args.kickoff)
    return (["wsl.exe", "-d", WSL_DISTRO, "--", "bash", wsl_path(WSL_HARNESS), wsl_path(args.kickoff),
             "run", "--track", args.track, "--repo", wsl_path(args.repo), *scope, "--mode", "isolated",
             "--out", wsl_path(out)], None)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("--kickoff", type=pathlib.Path, required=True, help="the event's kickoff checkout")
    parser.add_argument("--track", required=True, help="the challenge track, e.g. the one the task names")
    parser.add_argument("--repo", type=pathlib.Path, required=True,
                        help="the result repository, or a worktree of it, that holds the stage folders")
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--stage", type=int, help="check this stage folder against its suites")
    scope.add_argument("--all", action="store_true", help="check every stage folder present")
    parser.add_argument("--mode", choices=("isolated", "host"), default="isolated")
    parser.add_argument("--checks", type=pathlib.Path, default=None,
                        help="where run folders go (default: a checks folder next to the repository)")
    parser.add_argument("--label", default="", help="who runs it and why, e.g. 'reviewer S2-W3'")
    args = parser.parse_args()
    for name in ("kickoff", "repo"):
        folder = getattr(args, name).resolve()
        if not folder.is_dir():
            parser.error(f"--{name} {folder} is not a folder")
        setattr(args, name, folder)
    checks = (args.checks or args.repo.parent / "checks").resolve()
    checks.mkdir(parents=True, exist_ok=True)
    out = out_dir(checks, args.label, "all" if args.all else f"s{args.stage}", args.mode)
    command, cwd = harness_command(args, out)
    env = dict(os.environ, PYTHONUTF8="1", MSYS_NO_PATHCONV="1")
    locked = [str(PYTHON), str(TOOLS / "run_locked.py"),
              "--label", f"{args.label or 'check'} ({'all' if args.all else f'stage {args.stage}'}, {args.mode})"]
    if cwd is not None:
        locked += ["--cwd", str(cwd)]
    print(f"[factory_check] report folder: {out}", flush=True)
    return subprocess.run([*locked, "--", *command], env=env, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
