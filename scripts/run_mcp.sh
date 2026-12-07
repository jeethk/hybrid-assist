#!/usr/bin/env bash
# Launch the Hybrid Assist MCP server with the first Python >= 3.11 found.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=scripts/find_python.sh
source "$ROOT/scripts/find_python.sh"
PY="$(find_python)" || { echo "hybrid-assist: Python 3.11+ is required (none found on PATH)" >&2; exit 1; }
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
exec "$PY" -m hybrid_assist mcp
