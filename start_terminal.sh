#!/usr/bin/env bash
# Usage: ./start_terminal.sh [--demo-data] [--readonly] [--port N]
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONPATH="$PWD/src"
PY="${PYTHON:-python3}"
"$PY" -c "import numpy, requests" 2>/dev/null || "$PY" -m pip install -r requirements.txt
[ -f .env ] || { [ -f .env.example ] && cp .env.example .env; }
exec "$PY" -m unified serve --open "$@"
