#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
if [[ ! -x .venv/bin/python ]]; then
  bash install.sh
fi
echo "Open http://127.0.0.1:8000 in your browser. Press Ctrl+C to stop."
exec .venv/bin/python -m src.main --mode replay --host 127.0.0.1 --port 8000 "$@"
