#!/usr/bin/env bash
# One-time WSL setup for running the event harness in isolated mode (as the guide asks on Windows).
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
if ! python3 -c 'import ensurepip' 2>/dev/null; then
  apt-get update -qq && apt-get install -y -qq python3.12-venv >/dev/null
fi
[ -x /opt/df-venv/bin/python ] || python3.12 -m venv /opt/df-venv
/opt/df-venv/bin/pip install -q --disable-pip-version-check -r /mnt/c/Users/User/df/starfield-buildathon-2026/harness/requirements.txt
/opt/df-venv/bin/python -c 'import httpx, pytest, playwright; print("harness deps ok:", httpx.__version__, pytest.__version__)'
