"""Intraday stock strategies for intraday.backtest: each says what it wants, the risk manager sizes it."""
from intraday.strategies.baseline import Hold
from intraday.strategies.gamma import GammaRegime
from intraday.strategies.orb import ORB
from intraday.strategies.vwap_revert import VWAPRevert

__all__ = ["GammaRegime", "Hold", "ORB", "VWAPRevert"]
