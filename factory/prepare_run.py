"""Prepare a fresh factory run: workspace, result repository, task text and (for practice) the room.

A run lives in its own workspace so nothing carries over from an earlier run:

    <root>/<name>/band-work/result      the result repository (branch main, no line-ending conversion)
    <root>/<name>/band-work/worktrees   one worktree per seat, created by the seats
    <root>/<name>/band-work/checks      harness run folders
    <root>/<name>/dispatch.md           the task to post to the Lead

With --send (practice only) it also creates a Band room as the stand-in Operator identity, adds the
seats, and posts the task. For the judged run the human posts dispatch.md in Band Desktop instead.

Usage:
    python prepare_run.py --name toy-2 --track toy [--send]
    python prepare_run.py --name final --track exposure --root C:/Users/User/df --fresh-kit
"""
import argparse
import json
import pathlib
import re
import shutil
import subprocess

DF = pathlib.Path(r"C:\Users\User\df")
KIT = DF / "starfield-buildathon-2026"
KIT_URL = "https://github.com/band-ai/starfield-buildathon-2026.git"
BAND = pathlib.Path(r"C:\Users\User\AppData\Local\Band\band.exe")
OPERATOR = "shuvo1728/operator"
OPERATOR_HOME = DF / "seats" / "operator"
HERE = pathlib.Path(__file__).resolve().parent
SETUP_AUTHOR = ("-c", "user.name=Factory setup", "-c", "user.email=setup@factory.invalid")


def run(args: list, cwd: pathlib.Path | None = None) -> str:
    """Run a command, fail loudly, return its output."""
    done = subprocess.run([str(a) for a in args], cwd=cwd, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise SystemExit(f"{' '.join(map(str, args))} failed:\n{done.stdout}{done.stderr}")
    return done.stdout


def init_result(result: pathlib.Path, kit: pathlib.Path, track: str) -> str:
    """Create the result repository; the practice track starts from the event scaffold."""
    (result / "stage-1").mkdir(parents=True)
    run(["git", "init", "-q", "-b", "main"], result)
    # The main working tree is the Lead's; every other seat sets its own name in its worktree's config.
    for key, value in (("core.autocrlf", "false"), ("extensions.worktreeConfig", "true"),
                       ("user.name", "Lead"), ("user.email", "lead@factory.invalid")):
        run(["git", "config", key, value], result)
    if track == "toy":
        for item in (kit / "scaffold").iterdir():
            shutil.copy2(item, result / "stage-1" / item.name)
        run(["git", "add", "-A"], result)
        run(["git", *SETUP_AUTHOR, "commit", "-q", "-m", "Start from the event scaffold"], result)
        return "; stage-1/ holds the event's starter service"
    run(["git", *SETUP_AUTHOR, "commit", "-q", "--allow-empty", "-m", "Empty result repository"], result)
    return "; it is empty"


def dispatch_text(fields: dict) -> str:
    """The task text with every placeholder filled."""
    text = (HERE / "dispatch-template.md").read_text(encoding="utf-8")
    for key, value in fields.items():
        text = text.replace("{" + key + "}", str(value))
    missing = re.findall(r"\{[A-Z_]+\}", text)
    if missing:
        raise SystemExit(f"unfilled placeholders: {missing}")
    return text


def open_room(task_file: pathlib.Path) -> str:
    """Create a practice room as the Operator, add the seats, and post the task."""
    seats = [f"shuvo1728/{s['handle']}" for s in json.loads((HERE / "seats.json").read_text())["seats"]]
    room = re.search(r"[0-9a-f-]{36}", run([BAND, "chat", "new", "--as", OPERATOR], OPERATOR_HOME)).group(0)
    run([BAND, "chat", "add", room, *seats, "--as", OPERATOR], OPERATOR_HOME)
    local = OPERATOR_HOME / task_file.name
    shutil.copy2(task_file, local)
    run([BAND, "send", room, "--as", OPERATOR, "--body-file", local.name], OPERATOR_HOME)
    return room


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("--name", required=True)
    parser.add_argument("--track", required=True, choices=("toy", "exposure"))
    parser.add_argument("--root", type=pathlib.Path, default=DF / "practice")
    parser.add_argument("--fresh-kit", action="store_true", help="clone the kickoff kit into the workspace")
    parser.add_argument("--send", action="store_true", help="practice: open a room and post the task")
    parser.add_argument("--note", default="", help="practice: one extra line appended to the task")
    args = parser.parse_args()
    workspace = args.root / args.name
    if workspace.exists():
        raise SystemExit(f"{workspace} exists; every run gets a fresh workspace")
    work = workspace / "band-work"
    for sub in ("checks", "worktrees"):
        (work / sub).mkdir(parents=True)
    kit = KIT
    if args.fresh_kit:
        kit = workspace / "starfield-buildathon-2026"
        run(["git", "-c", "core.autocrlf=false", "clone", "-q", KIT_URL, kit])
    note = init_result(work / "result", kit, args.track)
    fields = {"MENTION": "@shuvo1728/lead" if args.send else "@Lead", "TRACK": args.track,
              "WORKSPACE": workspace, "KIT": kit, "RESULT": work / "result", "RESULT_NOTE": note,
              "WORKTREES": work / "worktrees", "CHECKS": work / "checks",
              "PYTHON": DF / ".venv" / "Scripts" / "python.exe", "TOOLS": DF / "tools"}
    task_file = workspace / "dispatch.md"
    text = dispatch_text(fields) + (f"\n{args.note}\n" if args.note else "")
    task_file.write_text(text, encoding="utf-8", newline="\n")
    print(f"workspace ready: {workspace}\ntask: {task_file}")
    if args.send:
        room = open_room(task_file)
        (workspace / "room-id.txt").write_text(room, encoding="utf-8")
        print(f"room {room}: seats added, task posted to the Lead")


if __name__ == "__main__":
    main()
