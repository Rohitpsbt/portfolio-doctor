"""
Holdings CSV reader + validation.

Portfolio-first means the CSV is the single source of truth for what I own. A
malformed row must never crash the run — it gets flagged and surfaced in the
message instead.

Schema (M1.5): ticker, isin, instrument_type, quantity, avg_buy_price, buy_date,
thesis. `isin` and `instrument_type` are optional columns (default EQUITY) so the
original 5-column M1 file still loads. Two values are deliberately allowed to be
empty:
  - thesis    : empty = PENDING_THESIS (a holding synced from a Groww statement
                that's awaiting my reason). The thesis requirement is preserved —
                analysis is withheld until I supply one — not bypassed.
  - buy_date  : the Groww statement carries no purchase date, so synced holdings
                have an unknown holding period (costs.py flags STCG as unknown).
Bad numbers or an unparseable (non-empty) date are still hard validation errors.
"""
from __future__ import annotations
import csv
from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

# Canonical on-disk column order (groww_sync writes this; readers tolerate subsets).
HOLDINGS_HEADER = ["ticker", "isin", "instrument_type", "quantity",
                   "avg_buy_price", "buy_date", "thesis"]
REQUIRED_COLUMNS = ["ticker", "quantity", "avg_buy_price"]  # minimum headers needed


@dataclass
class Holding:
    ticker: str
    quantity: float
    avg_buy_price: float
    buy_date: Optional[date] = None
    thesis: str = ""
    isin: str = ""
    instrument_type: str = "EQUITY"

    @property
    def is_equity(self) -> bool:
        return (self.instrument_type or "EQUITY").upper() == "EQUITY"

    @property
    def pending_thesis(self) -> bool:
        return not (self.thesis or "").strip()


@dataclass
class FlaggedRow:
    """A row we could not analyze, with a human-readable reason for the email."""
    ticker: str
    reason: str


def _parse_date(value: str) -> date:
    """Accept ISO (YYYY-MM-DD) and a couple of common Indian formats."""
    value = value.strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unrecognised date '{value}' (use YYYY-MM-DD)")


def load_holdings(path: str) -> tuple[list[Holding], list[FlaggedRow]]:
    """Read and validate the holdings CSV.

    Returns (valid_holdings, flagged_rows). Holdings with an empty thesis or empty
    buy_date are valid (pending / unknown-period); only bad numbers or an
    unparseable date flag a row. Missing file or missing core columns raises.
    """
    holdings: list[Holding] = []
    flagged: list[FlaggedRow] = []

    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        fields = reader.fieldnames or []
        missing_cols = [c for c in REQUIRED_COLUMNS if c not in fields]
        if missing_cols:
            raise ValueError(
                f"holdings.csv missing required column(s): {', '.join(missing_cols)}")

        for row in reader:
            ticker = (row.get("ticker") or "").strip().upper()
            if not ticker:
                continue  # blank line / trailing row — silently skip

            try:
                quantity = float((row.get("quantity") or "").strip())
                avg_buy_price = float((row.get("avg_buy_price") or "").strip())
                if quantity <= 0 or avg_buy_price <= 0:
                    raise ValueError("quantity and avg_buy_price must be positive")
            except ValueError as e:
                flagged.append(FlaggedRow(ticker, f"bad number ({e})"))
                continue

            raw_date = (row.get("buy_date") or "").strip()
            buy_date: Optional[date] = None
            if raw_date:
                try:
                    buy_date = _parse_date(raw_date)
                except ValueError as e:
                    flagged.append(FlaggedRow(ticker, str(e)))
                    continue

            holdings.append(Holding(
                ticker=ticker,
                quantity=quantity,
                avg_buy_price=avg_buy_price,
                buy_date=buy_date,
                thesis=(row.get("thesis") or "").strip(),
                isin=(row.get("isin") or "").strip().upper(),
                instrument_type=((row.get("instrument_type") or "EQUITY").strip() or "EQUITY"),
            ))

    return holdings, flagged


def write_holdings(holdings: list[Holding], path: str) -> None:
    """Serialise holdings back to CSV in the canonical column order."""
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=HOLDINGS_HEADER)
        w.writeheader()
        for h in holdings:
            w.writerow({
                "ticker": h.ticker,
                "isin": h.isin,
                "instrument_type": h.instrument_type,
                "quantity": _num_str(h.quantity),
                "avg_buy_price": _num_str(h.avg_buy_price),
                "buy_date": h.buy_date.isoformat() if h.buy_date else "",
                "thesis": h.thesis,
            })


def _num_str(x: float) -> str:
    """Render a float without a trailing .0 for whole numbers (cleaner CSV)."""
    return str(int(x)) if float(x).is_integer() else str(x)
