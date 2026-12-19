"""Plays the kit's quarters against a running service over HTTP, audits what the service reports,
and prints each quarter's loss, its score against the starting policy and the slowest request.

    python measure.py --candidate ../ --seeds 101-103 --profiles default,largest
    python measure.py --candidate http://127.0.0.1:8080 --baseline http://127.0.0.1:8081

`--candidate` and `--baseline` take a base URL or a stage folder, which is then served with
this Python on a free port and a temporary data folder. Without `--baseline`, the starting
policy of stage 3 is played in process (`lab.py`); it makes the same plans a service following it does.
A quarter that breaks a rule, answers after 1 s or misreports scores 0. The last line is the
one number to compare runs by.
"""
import argparse
import contextlib
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time

import httpx

import kit
import lab

sim = kit.world()


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextlib.contextmanager
def served(target: str):
    """The base URL of `target`: itself, or a server started from a stage folder."""
    if target.startswith("http"):
        yield target
        return
    port = free_port()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
        process = subprocess.Popen(
            [sys.executable, "-B", "-m", "exposure"], cwd=target, stdout=subprocess.DEVNULL,
            env={**os.environ, "PORT": str(port), "DATA_DIR": data})
        try:
            url = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + 60
            while True:
                with contextlib.suppress(httpx.HTTPError):
                    if httpx.get(f"{url}/health", timeout=2).status_code == 200:
                        break
                if process.poll() is not None or time.monotonic() > deadline:
                    raise SystemExit(f"the service in {target} did not start")
                time.sleep(0.1)
            yield url
        finally:
            process.terminate()
            process.wait(10)


def quarter_score(loss: int, start_loss: int) -> float:
    """The kit's own scoring function (test/held.py); no held quarter is read."""
    kit.world(1)        # puts the kit's test folder on the path
    import held         # pylint: disable=import-outside-toplevel
    return held.quarter_score(loss, start_loss)


def play(url: str, seed: int, profile: str) -> dict:
    service = sim.Http(url)
    try:
        world = sim.World(kit.quarter(seed, profile), service, kit.STAGE)
        world.play()
        sim.audit(world)
        world.replay_last()
        entry = {"loss": world.result.loss, "broke": None}
    except Exception as error:  # pylint: disable=broad-exception-caught
        entry = {"loss": None, "broke": f"{type(error).__name__}: {error}"[:300]}
    entry.update(calls=service.calls, slowest=service.slowest)
    service.close()
    return entry


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--baseline")
    parser.add_argument("--seeds", default="101-103")
    parser.add_argument("--profiles", default="default")
    args = parser.parse_args()
    seeds, profiles = lab.numbers(args.seeds), args.profiles.split(",")
    scores, slowest, broken = [], 0.0, 0
    with served(args.candidate) as candidate, \
            (served(args.baseline) if args.baseline else contextlib.nullcontext()) as baseline:
        print(f"{'profile':8} {'seed':>5} {'baseline loss':>14} {'candidate loss':>14} "
              f"{'score':>6} {'slowest':>8} {'calls':>6}")
        for profile in profiles:
            for seed in seeds:
                if baseline:
                    start = play(baseline, seed, profile)
                    if start["broke"]:
                        raise SystemExit(f"baseline broke on {profile} {seed}: {start['broke']}")
                else:
                    start = lab.play("baseline", seed, profile)
                got = play(candidate, seed, profile)
                score = 0.0 if got["broke"] else quarter_score(got["loss"], start["loss"])
                scores.append(score)
                slowest, broken = max(slowest, got["slowest"]), broken + bool(got["broke"])
                print(f"{profile:8} {seed:5} {start['loss']:14} {str(got['loss']):>14} "
                      f"{score:6.1f} {got['slowest'] * 1000:6.0f}ms {got['calls']:6}", flush=True)
                if got["broke"]:
                    print(f"  BROKE: {got['broke']}")
    print(f"exposure score {statistics.mean(scores):.2f} (min {min(scores):.1f}, "
          f"max {max(scores):.1f}) over {len(scores)} quarters; {broken} broke; "
          f"slowest request {slowest * 1000:.0f} ms")


if __name__ == "__main__":
    main()
