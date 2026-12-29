"""Bar-by-bar backtester for intraday strategies: costs, a separate risk manager, metrics.

A strategy says what it wants (long, short or flat, and where its stop is) from data up to each
minute; the risk manager decides how much, if anything; the engine fills the order at the next
minute's open, charges commission and slippage, works the stop and is flat by the close.
"""
from intraday.backtest.costs import CostModel, moomoo_advanced, moomoo_basic
from intraday.backtest.engine import Result, run
from intraday.backtest.risk import RiskManager

__all__ = ["CostModel", "moomoo_basic", "moomoo_advanced", "RiskManager", "Result", "run"]
