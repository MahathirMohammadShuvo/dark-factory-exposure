"""In-process loss lab: the kit's simulator playing against the service's own domain model and a
planner, with no HTTP. Same loss arithmetic as a real run, many times faster, so planner rules
can be compared over many seeds. It does not audit a service: `measure.py` does that.

    python lab.py --planner current --seeds 1-5 --profiles default,scarce --jobs 2

A planner is `baseline` (spec §14), `current` (the service's `exposure.planner`) or the name of
a module in `tools/policies/`, with optional `@name=value,...` parameters; each provides
`plan(fleet, day, slots)`. `--service` names the
folder that holds the `exposure` package (default: the stage folder this file sits in).
"""
import argparse
import importlib
import os
import pathlib
import statistics
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import kit

sim = kit.world(1)
SERVICE = pathlib.Path(os.environ.get("EXPOSURE_SERVICE",
                                      pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(SERVICE))


def planner(name: str):
    if name == "current":
        return importlib.import_module("exposure.planner").plan
    # `module@name=value,...` runs a research module with those parameters.
    module, _, settings = name.partition("@")
    os.environ["POLICY"] = settings
    return importlib.reload(importlib.import_module(f"policies.{module}")).plan


class Stub:
    """Applies the simulator's requests straight to a `Fleet`."""

    def __init__(self, choose):
        self.domain = importlib.import_module("exposure.domain")
        self.versions = importlib.import_module("exposure.versions")
        self.core = importlib.import_module("exposure.core")
        self.choose, self.fleet, self.slowest = choose, None, 0.0

    def reset(self, body):
        self.fleet = self.domain.Fleet.from_reset(body)

    def post(self, path, _token, body, _key):
        fleet, parse, day = self.fleet, self.versions.parse_version, body["day"]
        parts, answer, status = path.strip("/").split("/"), {}, 200
        if path == "/releases":
            fleet.release(body["package"], parse(body["version"]))
            status = 201
        elif path == "/advisories":
            ranges = tuple(tuple(None if r[k] is None else parse(r[k])
                                 for k in ("introduced", "fixed")) for r in body["ranges"])
            fleet.publish(body["advisory_id"], body["package"], ranges, body["severity"],
                          body["likelihood"], day)
            status = 201
        elif parts[0] == "advisories":
            fleet.flag_exploited(parts[1], day)
        elif parts[0] == "deployments" and parts[2] == "scans":
            fleet.scan(parts[1], {p["package"]: parse(p["version"]) for p in body["packages"]},
                       day)
        elif parts[0] == "deployments":
            fleet.change(parts[1], body.get("criticality"), body.get("windows"))
        elif path == "/plans":
            started = time.perf_counter()
            upgrades = self.choose(fleet, day, body["slots"])
            self.slowest = max(self.slowest, time.perf_counter() - started)
            fleet.plans[day] = upgrades
            answer, status = {"plan": {**body, "upgrades": upgrades}}, 201
        elif path == "/tokens":
            fleet.give_token(self.core.Caller(body.get("role", "team"), body.get("team_id")),
                             body["token"])
        fleet.max_day = max(fleet.max_day, day)
        return status, answer


class LabWorld(sim.World):
    """The kit's world without the daily read-back of exposures. Rules 3 and 4 are still held
    to every plan."""

    def compare(self):
        pass


def play(name: str, seed: int, profile: str) -> dict:
    stub = Stub(planner(name))
    world = LabWorld(kit.quarter(seed, profile), stub)
    world.play()
    return {"loss": world.result.loss, "slowest": stub.slowest}


def _play(job):
    return job, play(*job)


def numbers(text: str) -> list[int]:
    out = []
    for part in text.split(","):
        first, _, last = part.partition("-")
        out += range(int(first), int(last or first) + 1)
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--planner", action="append", required=True)
    parser.add_argument("--seeds", default="1-5")
    parser.add_argument("--profiles", default="default,largest,scarce,ample,small")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--brief", action="store_true", help="only the summary lines")
    args = parser.parse_args()
    seeds, profiles = numbers(args.seeds), args.profiles.split(",")
    names = ["baseline"] + [p for p in args.planner if p != "baseline"]
    jobs = [(p, s, f) for p in names for f in profiles for s in seeds]
    with ProcessPoolExecutor(args.jobs) as pool:
        results = dict(pool.map(_play, jobs))
    scores = {p: [] for p in names[1:]}
    if not args.brief:
        print(f"{'profile':8} {'seed':>5} {'baseline loss':>14}" +
              "".join(f" {p[-14:]:>14} {'score':>6}" for p in names[1:]))
    for profile in profiles:
        for seed in seeds:
            start = results[("baseline", seed, profile)]["loss"]
            line = f"{profile:8} {seed:5} {start:14}"
            for p in names[1:]:
                loss = results[(p, seed, profile)]["loss"]
                score = 100 * min(1.0, max(0.0, (start - loss) / start)) if start else 0.0
                scores[p].append(score)
                line += f" {loss:14} {score:6.1f}"
            if not args.brief:
                print(line)
    for p, got in scores.items():
        slowest = max(r["slowest"] for (name, _, _), r in results.items() if name == p)
        print(f"{p}: mean score {statistics.mean(got):.2f}, min {min(got):.1f}, "
              f"max {max(got):.1f}, slowest plan {slowest * 1000:.0f} ms")


if __name__ == "__main__":
    main()
