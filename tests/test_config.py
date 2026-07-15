"""ticker -> Yahoo symbol mapping, including per-symbol overrides."""
from src import config


def test_nse_suffix_appended_by_default():
    assert config.ticker_to_yf("RELIANCE") == "RELIANCE.NS"


def test_already_suffixed_symbol_left_untouched():
    assert config.ticker_to_yf("530577.BO") == "530577.BO"


def test_override_maps_nse_symbol_to_working_yahoo_ticker():
    # LADDERUP has no NSE feed on Yahoo; it must resolve via BSE scrip 530577.
    assert config.ticker_to_yf("LADDERUP") == "530577.BO"
    assert config.ticker_to_yf("ladderup") == "530577.BO"  # case-insensitive
