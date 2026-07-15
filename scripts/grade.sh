#!/usr/bin/env bash
# Portfolio Doctor — grade logged calls in the outcomes ledger.
#
#   scripts/grade.sh                          # list calls not yet graded
#   scripts/grade.sh <id> <verdict> [note]    # grade one call by analysis id
#
# verdict = RIGHT | WRONG | EARLY | NOISE   (case-insensitive)
# The graded outcomes table — not P&L — is how the 5-day trial is judged.
set -euo pipefail
cd "$(dirname "$0")/.."
DB="${DB_PATH:-portfolio_doctor.db}"

# ----- list mode: show everything still ungraded -----------------------------
if [[ $# -eq 0 ]]; then
  echo "Ungraded calls (passive / pending-thesis excluded):"
  sqlite3 -header -column "$DB" \
   "SELECT a.id, substr(a.run_datetime,1,16) AS when_, a.run_type, a.ticker,
           a.status, a.urgency, substr(a.reason,1,56) AS reason
    FROM analyses a LEFT JOIN outcomes o ON o.analysis_id = a.id
    WHERE o.id IS NULL AND a.status NOT IN ('PASSIVE','PENDING_THESIS')
    ORDER BY a.id;"
  echo
  echo "Grade one:  scripts/grade.sh <id> <RIGHT|WRONG|EARLY|NOISE> [note]"
  exit 0
fi

# ----- grade mode ------------------------------------------------------------
id="${1:-}"; verdict="$(printf '%s' "${2:-}" | tr '[:lower:]' '[:upper:]')"; note="${3:-}"

[[ "$id" =~ ^[0-9]+$ ]] || { echo "id must be a number" >&2; exit 2; }
case "$verdict" in
  RIGHT|WRONG|EARLY|NOISE) ;;
  *) echo "usage: scripts/grade.sh <id> <RIGHT|WRONG|EARLY|NOISE> [note]" >&2; exit 2 ;;
esac

if [[ "$(sqlite3 "$DB" "SELECT count(*) FROM analyses WHERE id=$id;")" == "0" ]]; then
  echo "no analysis with id=$id (run 'scripts/grade.sh' to list)" >&2; exit 1
fi
if [[ "$(sqlite3 "$DB" "SELECT count(*) FROM outcomes WHERE analysis_id=$id;")" != "0" ]]; then
  echo "id=$id is already graded; edit the outcomes row directly to change it." >&2; exit 1
fi

esc_note="$(printf '%s' "$note" | sed "s/'/''/g")"   # SQL-escape single quotes
sqlite3 "$DB" \
 "INSERT INTO outcomes (analysis_id, graded_at, verdict, note)
  VALUES ($id, datetime('now','localtime'), '$verdict', '$esc_note');"

echo "graded id=$id as $verdict"
sqlite3 -header -column "$DB" \
 "SELECT o.id, o.analysis_id, a.ticker, a.status, o.verdict, o.note
  FROM outcomes o JOIN analyses a ON a.id = o.analysis_id WHERE o.analysis_id = $id;"
