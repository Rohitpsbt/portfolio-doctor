"""
Groww holdings-statement sync (M1.5).

Forward a `Stocks_Holdings_Statement_*.xlsx` to the bot and holdings.csv updates
itself: quantities/avg-buy refreshed (thesis kept sticky), exited names archived
(never deleted — the ledger needs the audit trail), and genuinely new names added
with an EMPTY thesis so the bot can prompt for one. The thesis requirement is
preserved, not bypassed — analysis stays withheld until a human supplies the why.

Pure functions, no I/O surprises:
  parse_statement(path) -> [StatementRow]            # read the xlsx
  reconcile(rows, current, isin_map) -> Plan         # decide, write nothing
  apply(plan, holdings_csv, isin_map) -> [pending]   # mutate the CSV + archive
"""
from __future__ import annotations
import csv
import json
import os
from dataclasses import dataclass, field
from datetime import date

from . import config
from .holdings import Holding, load_holdings, write_holdings

_QTY_EPS = 1e-6


@dataclass
class StatementRow:
    stock_name: str
    isin: str
    quantity: float
    avg_buy_price: float
    closing_price: float | None = None


@dataclass
class ReconciliationPlan:
    updates: list = field(default_factory=list)      # (existing Holding, StatementRow)
    sold: list = field(default_factory=list)         # Holding no longer in statement
    new_known: list = field(default_factory=list)    # (StatementRow, map entry)
    new_unknown: list = field(default_factory=list)  # StatementRow with no ISIN mapping

    def summary(self) -> str:
        return (f"{len(self.updates)} updates, {len(self.sold)} sold, "
                f"{len(self.new_known) + len(self.new_unknown)} new")


# --------------------------------------------------------------------------- #
# Parse
# --------------------------------------------------------------------------- #
def parse_statement(xlsx_path: str) -> list[StatementRow]:
    """Read a Groww holdings xlsx. Finds the header row containing 'Stock Name',
    maps columns by fuzzy header match (tolerant of Groww's exact labels), then
    reads data rows until the first blank row."""
    from openpyxl import load_workbook
    wb = load_workbook(xlsx_path, read_only=True, data_only=True)
    ws = wb.active
    grid = list(ws.iter_rows(values_only=True))

    header_idx = col = None
    for i, row in enumerate(grid):
        cells = [str(c).strip().lower() if c is not None else "" for c in row]
        if any(c.startswith("stock name") for c in cells):
            header_idx, col = i, _column_map(cells)
            break
    if header_idx is None:
        raise ValueError("could not find a 'Stock Name' header row in the statement")

    out: list[StatementRow] = []
    for row in grid[header_idx + 1:]:
        if row is None or all(c is None or str(c).strip() == "" for c in row):
            break  # blank row terminates the holdings table
        name = _cell(row, col.get("name"))
        isin = _cell(row, col.get("isin"))
        if not name or not isin:
            continue
        out.append(StatementRow(
            stock_name=name,
            isin=isin.upper(),
            quantity=_num(_cell(row, col.get("qty"))),
            avg_buy_price=_num(_cell(row, col.get("avg"))),
            closing_price=_num(_cell(row, col.get("close"))) or None,
        ))
    return out


def _column_map(header: list[str]) -> dict[str, int]:
    """Map our logical fields to column indices by matching header keywords."""
    idx: dict[str, int] = {}
    for i, h in enumerate(header):
        if "stock name" in h and "name" not in idx:
            idx["name"] = i
        elif "isin" in h and "isin" not in idx:
            idx["isin"] = i
        elif ("quantity" in h or h == "qty") and "qty" not in idx:
            idx["qty"] = i
        elif ("average" in h or "avg" in h or "buy price" in h) and "avg" not in idx:
            idx["avg"] = i
        elif ("closing" in h or "ltp" in h or "current" in h or "close price" in h) and "close" not in idx:
            idx["close"] = i
    return idx


def _cell(row, i):
    return row[i] if (i is not None and i < len(row)) else None


def _num(v) -> float:
    if v is None:
        return 0.0
    try:
        return float(str(v).replace(",", "").replace("₹", "").strip())
    except ValueError:
        return 0.0


# --------------------------------------------------------------------------- #
# Reconcile (no writes)
# --------------------------------------------------------------------------- #
def current_holdings(path: str | None = None) -> list[Holding]:
    """Load holdings, tolerating a not-yet-created file (first statement forward)."""
    path = path or config.HOLDINGS_PATH
    if not os.path.exists(path):
        return []
    holdings, _flagged = load_holdings(path)
    return holdings


def reconcile(rows: list[StatementRow], current: list[Holding],
              isin_map: dict) -> ReconciliationPlan:
    plan = ReconciliationPlan()
    by_isin = {h.isin.upper(): h for h in current if h.isin}
    seen: set[str] = set()

    for sr in rows:
        seen.add(sr.isin)
        existing = by_isin.get(sr.isin)
        entry = isin_map.get(sr.isin)
        if existing is not None:
            if _changed(existing, sr):
                plan.updates.append((existing, sr))
        elif entry is not None:
            plan.new_known.append((sr, entry))
        else:
            plan.new_unknown.append(sr)

    for h in current:
        if h.isin and h.isin.upper() not in seen:
            plan.sold.append(h)
    return plan


def _changed(h: Holding, sr: StatementRow) -> bool:
    return (abs(h.quantity - sr.quantity) > _QTY_EPS
            or abs(h.avg_buy_price - sr.avg_buy_price) > 0.005)


# --------------------------------------------------------------------------- #
# Apply (mutates holdings.csv + archive)
# --------------------------------------------------------------------------- #
def apply(plan: ReconciliationPlan, holdings_csv: str | None = None,
          isin_map: dict | None = None) -> list[str]:
    """Apply a plan: refresh quantities/avg (thesis sticky), archive sold rows,
    add new_known with empty thesis. Returns the tickers still needing a thesis.
    `new_unknown` rows are intentionally NOT added here — they need a symbol first
    (the bot collects SYMBOL=/THESIS= and calls `add_unknown`)."""
    holdings_csv = holdings_csv or config.HOLDINGS_PATH
    holdings = current_holdings(holdings_csv)
    by_isin = {h.isin.upper(): h for h in holdings if h.isin}

    for existing, sr in plan.updates:
        h = by_isin.get(existing.isin.upper())
        if h is not None:               # thesis & buy_date untouched — sticky
            h.quantity = sr.quantity
            h.avg_buy_price = sr.avg_buy_price

    sold_isins = {h.isin.upper() for h in plan.sold if h.isin}
    if sold_isins:
        archive_rows([h for h in holdings if h.isin.upper() in sold_isins])
        holdings = [h for h in holdings if h.isin.upper() not in sold_isins]

    for sr, entry in plan.new_known:
        holdings.append(Holding(
            ticker=entry["symbol"], quantity=sr.quantity,
            avg_buy_price=sr.avg_buy_price, buy_date=None, thesis="",
            isin=sr.isin, instrument_type=entry.get("instrument_type", "EQUITY")))

    write_holdings(holdings, holdings_csv)
    return [h.ticker for h in holdings if h.is_equity and h.pending_thesis]


def add_unknown(sr: StatementRow, symbol: str, thesis: str, instrument_type: str = "EQUITY",
                holdings_csv: str | None = None, isin_map_path: str | None = None) -> None:
    """Resolve a previously-unknown ISIN: record it in isin_map.json and add the
    holding (with the human-supplied thesis) to holdings.csv."""
    holdings_csv = holdings_csv or config.HOLDINGS_PATH
    isin_map = load_isin_map(isin_map_path)
    isin_map[sr.isin.upper()] = {"symbol": symbol.upper(),
                                 "name": sr.stock_name, "instrument_type": instrument_type}
    save_isin_map(isin_map, isin_map_path)

    holdings = current_holdings(holdings_csv)
    holdings.append(Holding(ticker=symbol.upper(), quantity=sr.quantity,
                            avg_buy_price=sr.avg_buy_price, buy_date=None,
                            thesis=thesis.strip(), isin=sr.isin.upper(),
                            instrument_type=instrument_type))
    write_holdings(holdings, holdings_csv)


def set_thesis(ticker: str, thesis: str, holdings_csv: str | None = None) -> bool:
    """Set the thesis on a pending holding by ticker. Returns True if applied."""
    holdings_csv = holdings_csv or config.HOLDINGS_PATH
    holdings = current_holdings(holdings_csv)
    for h in holdings:
        if h.ticker.upper() == ticker.upper():
            h.thesis = thesis.strip()
            write_holdings(holdings, holdings_csv)
            return True
    return False


def archive_rows(rows: list[Holding], archive_csv: str | None = None) -> None:
    """Append sold holdings to holdings_archive.csv with a sold_date. Never deletes."""
    archive_csv = archive_csv or config.ARCHIVE_PATH
    header = ["ticker", "isin", "instrument_type", "quantity", "avg_buy_price",
              "buy_date", "thesis", "sold_date"]
    exists = os.path.exists(archive_csv)
    with open(archive_csv, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=header)
        if not exists:
            w.writeheader()
        today = date.today().isoformat()
        for h in rows:
            w.writerow({"ticker": h.ticker, "isin": h.isin,
                        "instrument_type": h.instrument_type, "quantity": h.quantity,
                        "avg_buy_price": h.avg_buy_price,
                        "buy_date": h.buy_date.isoformat() if h.buy_date else "",
                        "thesis": h.thesis, "sold_date": today})


# --------------------------------------------------------------------------- #
# isin_map.json + pending-unknown queue I/O
# --------------------------------------------------------------------------- #
def load_isin_map(path: str | None = None) -> dict:
    path = path or config.ISIN_MAP_PATH
    try:
        with open(path) as fh:
            return json.load(fh)
    except (FileNotFoundError, ValueError):
        return {}


def save_isin_map(isin_map: dict, path: str | None = None) -> None:
    path = path or config.ISIN_MAP_PATH
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as fh:
        json.dump(isin_map, fh, indent=2, ensure_ascii=False)
