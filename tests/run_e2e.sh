#!/usr/bin/env bash
# Run Pairtab's live browser smoke test against a running stack.
# Start the stack first: ./build_and_run.sh
set -euo pipefail
cd "$(dirname "$0")/.."

if ! curl -fsS --max-time 2 "${PAIRTAB_URL:-http://127.0.0.1:9100}/ready" >/dev/null; then
  echo "Pairtab API is not ready at ${PAIRTAB_URL:-http://127.0.0.1:9100}." >&2
  echo "Start it with ./build_and_run.sh, then rerun this script." >&2
  exit 1
fi

export PAIRTAB_E2E=1
export PAIRTAB_URL="${PAIRTAB_URL:-http://127.0.0.1:9100}"
make python/test/e2e
