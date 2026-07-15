"""
SQLite ledger — critical infrastructure, not a nice-to-have.

Every per-holding analysis is logged with its full reasoning and the raw LLM
response. The ledger is the validation mechanism: over time, `outcomes` rows
(filled in by hand) grade whether each call was RIGHT/WRONG/EARLY/NOISE, which
is the only honest measure of whether the system helps.
"""
from __future__ import annotations
import json
import sqlite3

from . import config
from .analyzer import AnalysisResult

SCHEMA = """
CREATE TABLE IF NOT EXISTS analyses (
  id INTEGER PRIMARY KEY,
  run_datetime TEXT NOT NULL,
  run_type TEXT NOT NULL,          -- 'morning' | 'evening'
  ticker TEXT NOT NULL,
  current_price REAL,
  status TEXT,                     -- HOLD|ADD-MORE|TRIM|EXIT
  urgency TEXT,
  reason TEXT,
  thesis_intact INTEGER,
  credibility_flag TEXT,
  risks_json TEXT,
  raw_llm_response TEXT
);
CREATE TABLE IF NOT EXISTS outcomes (   -- filled in manually later for grading
  id INTEGER PRIMARY KEY,
  analysis_id INTEGER REFERENCES analyses(id),
  graded_at TEXT,
  verdict TEXT,                    -- RIGHT|WRONG|EARLY|NOISE
  note TEXT
);
"""


def _connect(db_path: str | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path or config.DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: str | None = None) -> None:
    with _connect(db_path) as conn:
        conn.executescript(SCHEMA)


def log_analysis(run_datetime: str, run_type: str, current_price: float | None,
                 result: AnalysisResult, db_path: str | None = None) -> int:
    """Insert one analysis row; returns its new id."""
    with _connect(db_path) as conn:
        cur = conn.execute(
            """INSERT INTO analyses
               (run_datetime, run_type, ticker, current_price, status, urgency,
                reason, thesis_intact, credibility_flag, risks_json, raw_llm_response)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (run_datetime, run_type, result.ticker, current_price, result.status,
             result.urgency, result.reason,
             # NULL when N/A (watch mode: no thesis to judge intact/broken).
             None if result.thesis_intact is None else (1 if result.thesis_intact else 0),
             result.credibility_flag, json.dumps(result.risks), result.raw),
        )
        return int(cur.lastrowid)


def latest_status(ticker: str, on_date: str, db_path: str | None = None) -> str | None:
    """Most recent status logged for `ticker` on `on_date` (YYYY-MM-DD prefix).

    Powers the evening run's "only what changed today": compares the evening
    call against the morning call for the same ticker/date.
    """
    with _connect(db_path) as conn:
        row = conn.execute(
            """SELECT status FROM analyses
               WHERE ticker = ? AND substr(run_datetime, 1, 10) = ?
               ORDER BY id DESC LIMIT 1""",
            (ticker, on_date),
        ).fetchone()
        return row["status"] if row else None
