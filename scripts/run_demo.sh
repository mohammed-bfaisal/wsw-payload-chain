#!/usr/bin/env sh
# Start ground, OBC and payload on this machine (localhost profile).
#   sh scripts/run_demo.sh            # interactive; Ctrl+C stops all three
#   sh scripts/run_demo.sh --auto     # one capture in 15 s, print the result, exit
set -e
ROOT=$(cd "$(dirname "$0")/.." && pwd)
export PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
PY=${PYTHON:-python3}
command -v "$PY" >/dev/null 2>&1 || PY=python
exec "$PY" "$ROOT/scripts/run_demo.py" "$@"
