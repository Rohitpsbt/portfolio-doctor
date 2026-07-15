"""Groww statement sync: parse a synthetic xlsx, reconcile, apply, archive.

Builds the workbook in-memory (with preamble + 'Stock Name' header + a blank
terminator row) so the parser's header-detection is exercised without a real file.
"""
import csv
from datetime import date

import pytest
from openpyxl import Workbook

from src import config, groww_sync
from src.groww_sync import (StatementRow, apply, parse_statement, reconcile,
                            set_thesis, add_unknown)
from src.holdings import Holding, load_holdings, write_holdings


ISIN_MAP = {
    "INE548A01028": {"symbol": "HFCL", "name": "HFCL", "instrument_type": "EQUITY"},
    "INE040H01021": {"symbol": "SUZLON", "name": "Suzlon Energy", "instrument_type": "EQUITY"},
    "INF277KA1984": {"symbol": "TATSILV", "name": "Tata Silver ETF", "instrument_type": "ETF"},
}


def _make_xlsx(path, rows):
    wb = Workbook()
    ws = wb.active
    ws.append(["Groww — Stocks Holdings Statement"])     # preamble
    ws.append(["Generated on", "2026-06-28"])
    ws.append([])
    ws.append(["Stock Name", "ISIN", "Quantity", "Average Buy Price", "Closing Price"])
    for r in rows:
        ws.append(r)
    ws.append([])                                        # blank terminator
    ws.append(["Disclaimer: ignore me"])                 # trailing noise
    wb.save(path)


def test_parse_statement_finds_table(tmp_path):
    xlsx = str(tmp_path / "Stocks_Holdings_Statement_28062026.xlsx")
    _make_xlsx(xlsx, [
        ["HFCL", "INE548A01028", 100, 95.5, 215.0],
        ["Suzlon Energy", "INE040H01021", 500, 40.0, 57.14],
    ])
    rows = parse_statement(xlsx)
    assert [r.isin for r in rows] == ["INE548A01028", "INE040H01021"]
    assert rows[0].quantity == 100 and rows[0].avg_buy_price == 95.5
    assert rows[0].closing_price == 215.0


def test_reconcile_partitions_correctly():
    current = [
        Holding("HFCL", 100, 95.5, date(2025, 1, 1), "fibre thesis", "INE548A01028"),
        Holding("IDBI", 10, 80.0, date(2025, 1, 1), "PSU re-rating", "INE008A01015"),  # will be sold
    ]
    rows = [
        StatementRow("HFCL", "INE548A01028", 150, 95.5, 215.0),     # qty changed -> update
        StatementRow("Suzlon", "INE040H01021", 500, 40.0, 57.0),    # known, new -> new_known
        StatementRow("Mystery Co", "INE999X01011", 5, 12.0, 13.0),  # unmapped -> new_unknown
    ]
    plan = reconcile(rows, current, ISIN_MAP)
    assert len(plan.updates) == 1 and plan.updates[0][0].ticker == "HFCL"
    assert [h.ticker for h in plan.sold] == ["IDBI"]
    assert [e["symbol"] for _sr, e in plan.new_known] == ["SUZLON"]
    assert [sr.isin for sr in plan.new_unknown] == ["INE999X01011"]


def test_apply_updates_archives_and_adds(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ARCHIVE_PATH", str(tmp_path / "archive.csv"))
    holdings_csv = str(tmp_path / "holdings.csv")
    write_holdings([
        Holding("HFCL", 100, 95.5, date(2025, 1, 1), "fibre thesis", "INE548A01028"),
        Holding("IDBI", 10, 80.0, date(2025, 1, 1), "PSU re-rating", "INE008A01015"),
    ], holdings_csv)

    rows = [
        StatementRow("HFCL", "INE548A01028", 150, 95.5, 215.0),    # update qty 100->150
        StatementRow("Tata Silver", "INF277KA1984", 50, 21.0, 21.0),  # new ETF (passive)
    ]
    current, _ = load_holdings(holdings_csv)
    plan = reconcile(rows, current, ISIN_MAP)
    pending = apply(plan, holdings_csv, ISIN_MAP)

    holdings, _ = load_holdings(holdings_csv)
    by = {h.ticker: h for h in holdings}
    # HFCL quantity updated, thesis preserved (sticky)
    assert by["HFCL"].quantity == 150 and by["HFCL"].thesis == "fibre thesis"
    # IDBI archived, not present
    assert "IDBI" not in by
    # New ETF added with empty thesis, but ETFs are not "pending thesis" for analysis
    assert by["TATSILV"].instrument_type == "ETF" and by["TATSILV"].pending_thesis
    assert "TATSILV" not in pending          # passive holdings don't need a thesis

    # Archive file holds the sold IDBI with a sold_date
    with open(config.ARCHIVE_PATH) as fh:
        arch = list(csv.DictReader(fh))
    assert arch[0]["ticker"] == "IDBI" and arch[0]["sold_date"]


def test_new_known_equity_requires_thesis(tmp_path):
    holdings_csv = str(tmp_path / "holdings.csv")
    write_holdings([], holdings_csv)
    rows = [StatementRow("Suzlon", "INE040H01021", 500, 40.0, 57.0)]
    current, _ = load_holdings(holdings_csv)
    plan = reconcile(rows, current, ISIN_MAP)
    pending = apply(plan, holdings_csv, ISIN_MAP)
    assert pending == ["SUZLON"]             # equity with empty thesis -> needs one


def test_set_thesis(tmp_path):
    holdings_csv = str(tmp_path / "holdings.csv")
    write_holdings([Holding("SUZLON", 500, 40.0, None, "", "INE040H01021")], holdings_csv)
    assert set_thesis("suzlon", "renewables capex cycle", holdings_csv) is True
    holdings, _ = load_holdings(holdings_csv)
    assert holdings[0].thesis == "renewables capex cycle"


def test_add_unknown_updates_map_and_holdings(tmp_path, monkeypatch):
    holdings_csv = str(tmp_path / "holdings.csv")
    isin_map_path = str(tmp_path / "isin_map.json")
    monkeypatch.setattr(config, "ISIN_MAP_PATH", isin_map_path)
    write_holdings([], holdings_csv)
    sr = StatementRow("Mystery Co", "INE999X01011", 5, 12.0, 13.0)
    add_unknown(sr, "MYSTERY", "deep value turnaround", "EQUITY", holdings_csv, isin_map_path)
    holdings, _ = load_holdings(holdings_csv)
    assert holdings[0].ticker == "MYSTERY" and holdings[0].thesis == "deep value turnaround"
    assert groww_sync.load_isin_map(isin_map_path)["INE999X01011"]["symbol"] == "MYSTERY"
