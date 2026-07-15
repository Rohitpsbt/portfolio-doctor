"""Bot message handlers (pure, no network): forwarding a statement prompts for a
thesis on new names; replies set theses and resolve unknown ISINs."""
from openpyxl import Workbook

import pytest

from src import config, telegram_bot
from src.telegram_bot import process_document, process_text
from src.holdings import load_holdings, write_holdings


@pytest.fixture(autouse=True)
def isolated_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOLDINGS_PATH", str(tmp_path / "holdings.csv"))
    monkeypatch.setattr(config, "ARCHIVE_PATH", str(tmp_path / "archive.csv"))
    monkeypatch.setattr(config, "ISIN_MAP_PATH", str(tmp_path / "isin_map.json"))
    monkeypatch.setattr(config, "PENDING_PATH", str(tmp_path / "pending.json"))
    # Seed isin_map with one known equity and one ETF; leave one ISIN unmapped.
    import json
    with open(config.ISIN_MAP_PATH, "w") as fh:
        json.dump({
            "INE040H01021": {"symbol": "SUZLON", "name": "Suzlon", "instrument_type": "EQUITY"},
            "INF277KA1984": {"symbol": "TATSILV", "name": "Tata Silver ETF", "instrument_type": "ETF"},
        }, fh)
    write_holdings([], config.HOLDINGS_PATH)


def _statement(tmp_path):
    p = str(tmp_path / "Stocks_Holdings_Statement_28062026.xlsx")
    wb = Workbook(); ws = wb.active
    ws.append(["Holdings"])
    ws.append(["Stock Name", "ISIN", "Quantity", "Average Buy Price", "Closing Price"])
    ws.append(["Suzlon", "INE040H01021", 500, 40.0, 57.0])         # known equity -> thesis prompt
    ws.append(["Tata Silver ETF", "INF277KA1984", 50, 21.0, 21.0])  # known ETF -> passive, no prompt
    ws.append(["Mystery Co", "INE999X01011", 5, 12.0, 13.0])        # unknown -> SYMBOL/THESIS prompt
    ws.append([])
    wb.save(p)
    return p


def test_forwarding_statement_prompts_for_thesis_and_unknown(tmp_path):
    reply = process_document("Stocks_Holdings_Statement_28062026.xlsx", _statement(tmp_path))
    assert "Statement parsed" in reply
    assert "SUZLON" in reply and "thesis" in reply.lower()         # equity prompts for thesis
    assert "TATSILV" not in reply.split("thesis for")[-1]          # ETF not in the thesis ask
    assert "Unknown ISIN: INE999X01011" in reply                   # unknown prompt present

    holdings, _ = load_holdings(config.HOLDINGS_PATH)
    tickers = {h.ticker for h in holdings}
    assert "SUZLON" in tickers and "TATSILV" in tickers
    assert "MYSTERY" not in tickers and "INE999X01011" not in tickers  # unknown not added yet


def test_rejects_non_statement_document(tmp_path):
    p = str(tmp_path / "random.xlsx"); Workbook().save(p)
    assert "doesn't look like" in process_document("random.xlsx", p)


def test_text_sets_thesis_for_pending_ticker(tmp_path):
    process_document("Stocks_Holdings_Statement_28062026.xlsx", _statement(tmp_path))
    reply = process_text("SUZLON renewables capex supercycle, cheap on cash flow")
    assert "Thesis saved for SUZLON" in reply
    holdings, _ = load_holdings(config.HOLDINGS_PATH)
    suzlon = next(h for h in holdings if h.ticker == "SUZLON")
    assert "renewables" in suzlon.thesis and not suzlon.pending_thesis


def test_bare_pending_ticker_gets_targeted_nudge(tmp_path):
    process_document("Stocks_Holdings_Statement_28062026.xlsx", _statement(tmp_path))
    reply = process_text("SUZLON")               # bare pending ticker, no thesis
    assert "SUZLON" in reply and "awaiting a thesis" in reply
    # An unrelated bare word still gets the generic help.
    assert "Send a thesis" in process_text("hello")


def test_text_resolves_unknown_isin(tmp_path):
    process_document("Stocks_Holdings_Statement_28062026.xlsx", _statement(tmp_path))
    reply = process_text("SYMBOL=MYSTERY; THESIS=deep value turnaround play")
    assert "Mapped INE999X01011" in reply and "MYSTERY" in reply
    holdings, _ = load_holdings(config.HOLDINGS_PATH)
    mystery = next(h for h in holdings if h.ticker == "MYSTERY")
    assert mystery.thesis == "deep value turnaround play"
    assert telegram_bot._load_pending_unknowns() == []             # queue drained
