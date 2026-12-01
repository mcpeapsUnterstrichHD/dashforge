#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONIOENCODING=utf-8
SECONDS_ARG="${1:-7200}"

echo "[dashforge] daily harvest: realtime events + freshness + dorks + validation (${SECONDS_ARG}s)"
python -m dashforge run --seconds "$SECONDS_ARG"
python -m dashforge export
python -m dashforge status

if [[ "${PUBLISH:-0}" == "1" ]]; then
  python -m dashforge publish
fi

echo
echo "Working keys: exports/working_keys.txt"
echo "Proof pack:   exports/proof_pack.md"
echo "Report:       exports/report.md"
