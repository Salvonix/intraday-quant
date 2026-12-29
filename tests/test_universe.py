import intraday
from intraday import universe


def test_version():
    assert intraday.__version__ == "0.1.0"


def test_every_stock_has_a_sector():
    assert set(universe.SECTORS) == set(universe.STOCKS)


def test_collected_symbols_are_unique_and_include_sectors():
    symbols = universe.collected()
    assert len(symbols) == len(set(symbols))
    assert universe.MARKET in symbols
    assert set(universe.SECTORS.values()) <= set(symbols)
    assert symbols[: len(universe.TRADED)] == universe.TRADED


def test_sector_of():
    assert universe.sector_of("nvda") == "XLK"
    assert universe.sector_of("SPY") is None
