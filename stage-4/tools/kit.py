"""Loads the event kit's stage simulator. The kit is read-only input: it is imported from its
own folder and no bytecode is written into it."""
import importlib
import os
import pathlib
import sys

sys.dont_write_bytecode = True

DEFAULT_KIT = r"C:\Users\User\df\final\starfield-buildathon-2026"


def test_folder() -> pathlib.Path:
    kit = pathlib.Path(os.environ.get("EXPOSURE_KIT", DEFAULT_KIT))
    folder = kit / "challenges" / "exposure" / "test"
    if not folder.is_dir():
        raise SystemExit(f"set EXPOSURE_KIT to the event kit: {folder} is not there")
    return folder


STAGE = 4


def world(stage: int = STAGE):
    """The stage's `world_<stage>` module."""
    path = str(test_folder())
    if path not in sys.path:
        sys.path.append(path)
    return importlib.import_module(f"world_{stage}")


# Sizes passed to `make_quarter`, and a factor applied to each day's slots.
PROFILES = {
    "default": ({}, 1.0),
    "interrupted": ({"profile": "interrupted"}, 1.0),
    "shared": ({"profile": "shared"}, 1.0),
    "staggered": ({"profile": "staggered"}, 1.0),
    "largest": ({"deployments": 300, "teams": 20, "packages": 100, "advisories": 600,
                 "days": 180}, 1.0),
    "scarce": ({}, 0.5),
    "ample": ({}, 2.0),
    "small": ({"deployments": 40, "teams": 4, "packages": 25, "advisories": 90, "days": 60},
              0.25),
}


def quarter(seed: int, profile: str, stage: int = STAGE) -> dict:
    sizes, factor = PROFILES[profile]
    made = world(stage).make_quarter(seed, **sizes)
    for day in made["days"]:
        day["slots"] = int(round(day["slots"] * factor))
    return made
