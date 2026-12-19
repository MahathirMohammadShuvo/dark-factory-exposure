"""In-process loss lab: the kit's simulator playing against the service's own domain model and a
planner, with no HTTP. Same loss arithmetic as a real run, many times faster, so planner rules
can be compared over many seeds. It does not audit a service: `measure.py` does that.

    python lab.py --planner current --seeds 1-5 --profiles default,scarce --jobs 2

A planner is `baseline` (stage-4 "A starting policy"), `current` (the service's `exposure.planner`) or the name of
a module in `tools/policies/`, with optional `@name=value,...` parameters; each provides
`plan(fleet, day, slots)`. `--service` names the
folder that holds the `exposure` package (default: the stage folder this file sits in).
"""
import argparse
import importlib
import os
import pathlib
import re
import statistics
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import kit

sim = kit.world()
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
    """Hands the simulator's requests to the service's own route table, without HTTP; the
    planner behind `POST /plans` is the one under test."""

    def __init__(self, choose):
        self.fleet = None
        self.slowest = 0.0
        self.domain = importlib.import_module("exposure.domain")
        self.routes = importlib.import_module("exposure.routes")
        extra = importlib.import_module("exposure.routes_extra")

        def timed(fleet, day, slots):
            started = time.perf_counter()
            upgrades = choose(fleet, day, slots)
            self.slowest = max(self.slowest, time.perf_counter() - started)
            return upgrades

        self.routes.planner = type("Chosen", (), {"plan": staticmethod(timed)})
        self.patterns = [(route, re.compile(re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", route.pattern)))
                         for route in (*self.routes.ROUTES, *extra.ROUTES)
                         if route.method == "POST"]

    def reset(self, body):
        self.fleet = self.domain.Fleet.from_reset(body)

    def post(self, path, token, body, _key):
        route, found = next((route, match) for route, pattern in self.patterns
                            if (match := pattern.fullmatch(path)))
        params = found.groupdict()
        caller = self.fleet.caller_for_token(token)
        route.check_path(self.fleet, caller, params)
        args = route.read(self.fleet, params, body, {})
        status, answer = route.handle(self.fleet, caller, params, args)
        self.fleet.max_day = max(self.fleet.max_day, args.get("day", 0))
        return status, answer


class LabWorld(sim.World):
    """The kit's world without the daily read-back and the account kept only for reading the
    past (which the lab never does: `measure.py` audits it over HTTP)."""

    def compare(self):
        pass

    def send(self, path, token, body, *expected):
        return sim.world_1.World.send(self, path, token, body, *expected)

    def moment(self, *args, **kwargs):
        pass

    def rebuild(self, deployment_id):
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
