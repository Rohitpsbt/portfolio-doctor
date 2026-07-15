"""CSV validation: valid rows parse, bad rows are flagged (never crash).

M1.5 behaviour change: an empty thesis or empty buy_date is now VALID (pending /
unknown-period), not a flagged error. Only bad numbers or an unparseable date flag.
"""
from datetime import date

import pytest

from src.holdings import load_holdings, write_holdings, Holding


HEADER = "ticker,quantity,avg_buy_price,buy_date,thesis\n"


def _write(tmp_path, body, header=HEADER):
    p = tmp_path / "holdings.csv"
    p.write_text(header + body, encoding="utf-8")
    return str(p)


def test_valid_row_parses(tmp_path):
    path = _write(tmp_path, 'TCS,10,3850.00,2025-02-10,"margin recovery thesis"\n')
    holdings, flagged = load_holdings(path)
    assert flagged == []
    h = holdings[0]
    assert (h.ticker, h.quantity, h.avg_buy_price, h.buy_date) == ("TCS", 10, 3850.0, date(2025, 2, 10))
    assert h.is_equity and not h.pending_thesis


def test_empty_thesis_loads_as_pending_not_flagged(tmp_path):
    path = _write(tmp_path, "INFY,5,1500,2025-01-01,\n")
    holdings, flagged = load_holdings(path)
    assert flagged == []
    assert holdings[0].pending_thesis is True


def test_empty_buy_date_loads_as_unknown_period(tmp_path):
    path = _write(tmp_path, 'SUZLON,100,57,,"renewables tailwind"\n')
    holdings, flagged = load_holdings(path)
    assert flagged == []
    assert holdings[0].buy_date is None


def test_bad_number_is_flagged(tmp_path):
    path = _write(tmp_path, 'RELIANCE,abc,2780,2025-04-22,"some thesis"\n')
    holdings, flagged = load_holdings(path)
    assert holdings == []
    assert "bad number" in flagged[0].reason.lower()


def test_non_empty_bad_date_is_flagged(tmp_path):
    path = _write(tmp_path, 'ITC,10,400,not-a-date,"thesis"\n')
    holdings, flagged = load_holdings(path)
    assert holdings == []
    assert "date" in flagged[0].reason.lower()


def test_instrument_type_and_isin_columns(tmp_path):
    header = "ticker,isin,instrument_type,quantity,avg_buy_price,buy_date,thesis\n"
    body = 'TATSILV,INF277KA1984,ETF,50,21,,\n'
    path = _write(tmp_path, body, header=header)
    holdings, flagged = load_holdings(path)
    h = holdings[0]
    assert h.isin == "INF277KA1984"
    assert h.instrument_type == "ETF"
    assert h.is_equity is False


def test_missing_core_column_raises(tmp_path):
    p = tmp_path / "bad.csv"
    p.write_text("ticker,quantity,buy_date\nTCS,10,2025-02-10\n")  # no avg_buy_price
    with pytest.raises(ValueError, match="avg_buy_price"):
        load_holdings(str(p))


def test_write_then_read_roundtrip(tmp_path):
    path = str(tmp_path / "h.csv")
    write_holdings([
        Holding("TCS", 10, 3850.0, date(2025, 2, 10), "thesis", "INE467B01029", "EQUITY"),
        Holding("TATSILV", 50, 21.0, None, "", "INF277KA1984", "ETF"),
    ], path)
    holdings, flagged = load_holdings(path)
    assert flagged == []
    assert holdings[1].instrument_type == "ETF" and holdings[1].pending_thesis
    assert holdings[0].isin == "INE467B01029"
