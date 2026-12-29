"""The symbols the project collects and trades.

Liquid names only: tight spreads and high volume keep costs low and fills realistic, and every
one has an active options market, so options signals (implied vol, expected move) exist for it.
"""
from __future__ import annotations

# The market itself: regime filters, beta and attribution are measured against it.
MARKET = "SPY"

# Index ETFs.
ETFS = ("SPY", "QQQ", "IWM")

# Large caps with deep stock and options markets.
STOCKS = ("AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "TSLA", "AMD", "JPM", "XOM")

# Sector ETFs, for relative strength (a stock against its sector).
SECTORS = {
    "AAPL": "XLK", "MSFT": "XLK", "NVDA": "XLK", "AMD": "XLK",
    "AMZN": "XLY", "TSLA": "XLY",
    "META": "XLC", "GOOGL": "XLC",
    "JPM": "XLF",
    "XOM": "XLE",
}

# Option chains collected for the options signals (expected move, implied vs realized vol,
# dealer gamma): the two most liquid option markets, which also drive the market regime.
CHAINS = ("SPY", "QQQ")

# Everything that is traded.
TRADED = ETFS + STOCKS


def collected() -> tuple[str, ...]:
    """Every symbol to collect: traded names plus the sector ETFs they are compared with."""
    extra = sorted(set(SECTORS.values()) - set(TRADED))
    return TRADED + tuple(extra)


def sector_of(symbol: str) -> str | None:
    """The sector ETF a stock is compared with (None for the index ETFs)."""
    return SECTORS.get(symbol.upper())
