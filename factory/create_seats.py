"""Create the factory's Band seats and team from seats.json.

Each seat is a Band-run (headless) Claude Code agent whose standing instructions are exactly its
mandate file: permission mode bypass (unattended), only Band's own MCP server, no Band library
skills, and the Skill, WebFetch and WebSearch tools disabled. Each seat gets its own home folder,
so no two seats share a working directory or a Claude Code project memory.

Usage:
    python create_seats.py            create every seat in seats.json and the team "Factory"
"""
import json
import pathlib
import re
import subprocess

BAND = pathlib.Path(r"C:\Users\User\AppData\Local\Band\band.exe")
SEAT_HOMES = pathlib.Path(r"C:\Users\User\df\seats")
HERE = pathlib.Path(__file__).resolve().parent
OWNER = "shuvo1728"
TEAM = "Factory"
TEAM_DESCRIPTION = "Lead plans and integrates, two Builders implement, Reviewer verifies, Optimizer improves"
DISABLED_TOOLS = ("Skill", "WebFetch", "WebSearch")


def band(*args: str, cwd: pathlib.Path | None = None) -> str:
    """Run the band CLI and fail loudly."""
    done = subprocess.run([str(BAND), *args], capture_output=True, text=True, cwd=cwd, check=False)
    if done.returncode != 0:
        raise SystemExit(f"band {' '.join(args)} failed:\n{done.stdout}{done.stderr}")
    return done.stdout


def create_seat(seat: dict) -> str:
    """Create one seat and return its Band agent id."""
    home = SEAT_HOMES / seat["handle"]
    home.mkdir(parents=True, exist_ok=True)
    args = ["agent", "create", "--json", "--name", seat["name"], "--handle", seat["handle"],
            "--description", seat["description"], "--transport", "claude-code-cli",
            "--claude-context-mode", "local_config", "--claude-permission-mode", "bypassPermissions",
            "--claude-strict-mcp-config", "--runtime-model", seat["model"],
            "--runtime-effort", seat["effort"], "--runtime-auth", "subscription", "--cwd", str(home),
            "--instructions-file", str(HERE / "mandates" / f"{seat['handle']}.md")]
    for tool in DISABLED_TOOLS:
        args += ["--claude-disallowed-tool", tool]
    created = json.loads(band(*args, cwd=home))
    if not created.get("ok"):
        raise SystemExit(f"{seat['handle']}: {created.get('error')}")
    band("agent", "skills", "none", "--as", f"{OWNER}/{seat['handle']}")
    return created["created"]["peer"]["agent_id"]


def main() -> None:
    roster = json.loads((HERE / "seats.json").read_text(encoding="utf-8"))
    ids = []
    for seat in roster["seats"]:
        ids.append(create_seat(seat))
        print(f"created {seat['name']} (@{seat['handle']}) {ids[-1]}")
    members = [part for agent_id in ids for part in ("--agent", agent_id)]
    team = band("team", "create", TEAM, "--description", TEAM_DESCRIPTION, *members)
    print(f"team {TEAM}: {re.search(r'[0-9a-f-]{36}', team).group(0)}")


if __name__ == "__main__":
    main()
