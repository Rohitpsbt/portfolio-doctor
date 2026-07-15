#!/usr/bin/env bash
# Portfolio Doctor — daily manual run helper for the 5-day trial.
#
#   scripts/run.sh morning     # pre-market brief
#   scripts/run.sh evening     # end-of-day update (changed-only)
#   scripts/run.sh             # picks morning before noon, evening after
#
# Sends the real Telegram brief and appends everything to run.log. Prefix with
# DRY_RUN=1 to compose-and-print without sending (safe verification).
set -euo pipefail
cd "$(dirname "$0")/.."

session="${1:-}"
if [[ -z "$session" ]]; then
  session=$([[ 10#$(date +%H) -lt 12 ]] && echo morning || echo evening)
fi
if [[ "$session" != "morning" && "$session" != "evening" ]]; then
  echo "usage: scripts/run.sh {morning|evening}" >&2
  exit 2
fi

echo "=== $(date '+%Y-%m-%d %H:%M:%S %Z')  $session ===" | tee -a run.log
.venv/bin/python -m src.runner "$session" 2>&1 | tee -a run.log
