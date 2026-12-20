"""Assemble one mandate per seat from its role text and the shared factory rules.

The role texts live in src/roles/, the rules every seat follows in src/rules.md, and the
roster (seat name, harness, model, effort) in seats.json. Edit those, then run this script;
never edit mandates/ by hand.
"""
import json
import pathlib

HERE = pathlib.Path(__file__).resolve().parent


def mandate(harness: str, seat: dict, rules: str) -> str:
    """The full mandate text for one seat."""
    role = (HERE / "src" / "roles" / f"{seat['role']}.md").read_text(encoding="utf-8")
    header = f"Harness: {harness}\nModel: {seat['model']}\nEffort: {seat['effort']}\n\n"
    return header + role.replace("{seat_name}", seat["name"]).rstrip() + "\n\n" + rules


def main() -> None:
    roster = json.loads((HERE / "seats.json").read_text(encoding="utf-8"))
    rules = (HERE / "src" / "rules.md").read_text(encoding="utf-8")
    out = HERE / "mandates"
    out.mkdir(exist_ok=True)
    for old in out.glob("*.md"):
        old.unlink()
    for seat in roster["seats"]:
        path = out / f"{seat['handle']}.md"
        path.write_text(mandate(roster["harness"], seat, rules), encoding="utf-8", newline="\n")
        print(f"wrote {path.name}")


if __name__ == "__main__":
    main()
