# Loss measurement, stage 3 (not part of the service)

Quarters come from the kit's `world_3` (its audit also reads the past back).

Needs the event kit (`EXPOSURE_KIT`, default `C:\Users\User\df\final\starfield-buildathon-2026`)
and a Python with `httpx`. Run long simulations through the factory's heavy-work lock.

| Script | What |
|---|---|
| `measure.py` | plays quarters over HTTP against a candidate (and a baseline) URL or stage folder, audits, prints loss, `held.quarter_score` and the slowest request |
| `lab.py` | the same loss arithmetic in process, against the service's domain model; for comparing planners over many seeds |
| `policies/baseline.py` | the stage-2 starting policy, kept as the reference |

```sh
python measure.py --candidate .. --seeds 101-105 --profiles default,largest
python lab.py --planner current --seeds 101-105 --jobs 2
```

A score is the share of the starting policy's loss that the candidate removes (0 = the starting
policy, 100 = no loss). Profiles are sizes of the kit's `make_quarter` (`kit.py`): `default`,
`largest`, `scarce` (half the slots), `ample` (double) and `small`.
