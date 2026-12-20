{MENTION} Here is the task. You are the lead seat for our factory. Build all four stages of the {TRACK} track, coordinating Builder A, Builder B, Reviewer and Optimizer, and keep every stage in its own complete, buildable folder.

Workspace root: {WORKSPACE}
Event kit (read-only): {KIT}
Track: {TRACK}
Result repository: {RESULT} (already initialised on branch main{RESULT_NOTE}; Git does not convert line endings in it)
Seat worktrees: create one per seat under {WORKTREES}\<seat>
Check runs go to: {CHECKS}

Specs: {KIT}\challenges\{TRACK}\spec\stage-1.md to stage-4.md
Folder layout in the result repository: stage-1/, stage-2/, stage-3/, stage-4/. Each holds a complete service with its own Dockerfile, RUN.md and source. Commit nowhere but the result repository.
Read each spec only when its stage starts and build what it asks. Build each stage from its own spec, starting from the previous stage's code. Do not open a later stage's spec, test files or other material until the stage before it is complete, and do not change a stage folder once the next spec is open.

Tools on this Windows machine (use them exactly as written):
- Python with the event harness's dependencies: {PYTHON}
- Check a stage. It takes the shared lock itself and runs in the judged (isolated) mode unless you add --mode host for a quicker run with network:
  {PYTHON} {TOOLS}\factory_check.py --kickoff {KIT} --track {TRACK} --repo <the result repository, or your worktree of it> --stage <N> --checks {CHECKS} --label "<your seat> <work item>"
  It prints the report folder; read the last two lines (highest contiguous stage, claimed stage) and the per-stage logs there. For stage-N you want "claimed stage: N"; the next stage's suite is expected to fail.
- Any other heavy run (docker build, browser tests, long simulations) goes through the same lock:
  {PYTHON} {TOOLS}\run_locked.py --label "<your seat> <what>" -- <command ...>
- Docker Desktop is running, and Git is available.

Save wall-clock time: run independent work in parallel, and avoid repeating work another seat has already verified. When all four stages are done, post the final report.
