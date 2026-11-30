#!/usr/bin/env bash
# Launch the Holchin Estimator web UI.
# Usage: ./run.sh [project.yaml] [--port N] [--host H] [--no-browser]
# Defaults to examples/sample.yaml when no project file is given.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

# Set up the venv if it's missing, or if its dependencies aren't installed yet (e.g. after a new
# package was added to requirements.txt).
if [ ! -x .venv/bin/python ] || ! .venv/bin/python -c "import yaml, jinja2, markdown_it, fastapi, uvicorn, numpy" >/dev/null 2>&1; then
    # shellcheck disable=SC1091
    source ./activate.sh
fi
PY=.venv/bin/python

if [ $# -eq 0 ] || [[ "$1" == -* ]]; then
    set -- examples/sample.yaml "$@"
fi
exec "$PY" -m holchin "$@"
