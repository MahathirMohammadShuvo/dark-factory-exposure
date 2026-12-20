#!/usr/bin/env bash
# Run the event harness inside WSL against Docker Desktop. Usage: harness.sh <kickoff dir> <harness args...>
set -euo pipefail
export PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1
cd "$1"; shift
exec /opt/df-venv/bin/python -m harness "$@"
