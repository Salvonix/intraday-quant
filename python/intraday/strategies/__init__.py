"""Intraday stock strategies for intraday.backtest: each says what it wants, the risk manager sizes it."""
from intraday.strategies.baseline import Hold
from intraday.strategies.orb import ORB

__all__ = ["Hold", "ORB"]
