"""Tax math must be exact — this is the most safety-critical module."""
from datetime import date, timedelta

import pytest

from src import config
from src.costs import compute_exit_costs, is_short_term


# --- holding-period boundary ------------------------------------------------

def test_boundary_exactly_365_days_is_short_term():
    buy = date(2025, 1, 1)
    assert is_short_term(buy, buy + timedelta(days=365)) is True


def test_one_day_past_365_is_long_term():
    buy = date(2025, 1, 1)
    assert is_short_term(buy, buy + timedelta(days=366)) is False


# --- STCG application -------------------------------------------------------

def test_stcg_is_exactly_20pct_of_gain_when_short_term():
    buy = date.today() - timedelta(days=100)
    cb = compute_exit_costs(quantity=10, avg_buy_price=100.0,
                            current_price=150.0, buy_date=buy)
    assert cb.short_term is True
    assert cb.gain == pytest.approx(500.0)
    assert cb.stcg_tax == pytest.approx(100.0)          # 20% of 500, exact


def test_no_stcg_when_long_term_even_with_gain():
    buy = date.today() - timedelta(days=400)
    cb = compute_exit_costs(quantity=10, avg_buy_price=100.0,
                            current_price=150.0, buy_date=buy)
    assert cb.short_term is False
    assert cb.stcg_tax == 0.0


def test_no_tax_on_a_loss_even_when_short_term():
    buy = date.today() - timedelta(days=30)
    cb = compute_exit_costs(quantity=10, avg_buy_price=200.0,
                            current_price=150.0, buy_date=buy)
    assert cb.short_term is True
    assert cb.gain < 0
    assert cb.stcg_tax == 0.0


def test_no_tax_on_zero_gain():
    buy = date.today() - timedelta(days=30)
    cb = compute_exit_costs(quantity=10, avg_buy_price=150.0,
                            current_price=150.0, buy_date=buy)
    assert cb.gain == 0.0
    assert cb.stcg_tax == 0.0


def test_unknown_buy_date_does_not_assume_stcg():
    """Synced holdings have no buy_date — we must NOT silently tax as short-term."""
    cb = compute_exit_costs(quantity=10, avg_buy_price=100.0,
                            current_price=150.0, buy_date=None)
    assert cb.holding_period_known is False
    assert cb.stcg_tax == 0.0
    # Friction still applies even when the tax treatment is unknown.
    assert cb.brokerage > 0 and cb.net_proceeds < cb.sell_value


# --- friction & net-proceeds identity --------------------------------------

def test_friction_components_match_configured_rates():
    buy = date.today() - timedelta(days=10)
    cb = compute_exit_costs(quantity=10, avg_buy_price=100.0,
                            current_price=150.0, buy_date=buy)
    sell_value = 1500.0
    # Displayed components are rounded to paise (2 dp); allow one-paise slack.
    assert cb.brokerage == pytest.approx(config.BROKERAGE_PCT * sell_value, abs=0.01)
    assert cb.stt == pytest.approx(config.STT_PCT * sell_value, abs=0.01)
    assert cb.slippage == pytest.approx(config.SLIPPAGE_PCT * sell_value, abs=0.01)


def test_net_proceeds_is_sell_value_minus_all_costs():
    buy = date.today() - timedelta(days=10)
    cb = compute_exit_costs(quantity=7, avg_buy_price=420.0,
                            current_price=505.0, buy_date=buy)
    expected = cb.sell_value - cb.brokerage - cb.stt - cb.slippage - cb.stcg_tax
    assert cb.net_proceeds == pytest.approx(expected, abs=0.02)
    assert cb.total_costs == pytest.approx(
        cb.brokerage + cb.stt + cb.slippage + cb.stcg_tax, abs=0.02)


def test_net_pct_positive_on_winner_negative_on_loser():
    buy = date.today() - timedelta(days=10)
    winner = compute_exit_costs(10, 100.0, 150.0, buy)
    loser = compute_exit_costs(10, 150.0, 100.0, buy)
    assert winner.net_pct > 0
    assert loser.net_pct < 0


def test_long_term_winner_keeps_more_than_short_term_winner():
    """Same trade, only the tax treatment differs — LTCG nets strictly more."""
    short = compute_exit_costs(10, 100.0, 150.0, date.today() - timedelta(days=100))
    long = compute_exit_costs(10, 100.0, 150.0, date.today() - timedelta(days=400))
    assert long.net_proceeds > short.net_proceeds
