"""The opening range breakout, traded only when a big move is likely and cheap to enter.

The plain breakout trades almost every day and pays a round trip each time. Two filters keep only
the days with a reason to expect a large move:

* **quiet before**: yesterday's true range at most ``max_range_ratio`` times the 14-day average true
  range (a narrow day, the "NR" setups of the trading literature: a market coiling before it moves);
  computed from completed sessions only;
* **expected move** (optlib): the market's expected move for the day, from the latest SPY option chain
  snapshot taken before the open (at or after yesterday's close), at least ``min_expected_move``
  (e.g. 0.008 = 0.8%): the options market itself saying today should move well beyond the costs.
  Needs the chain snapshots (``root``); without one, the day is skipped.

Either filter can be off (``None``). When the day qualifies, the symbol trades the ``orb`` rules.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

import pandas as pd

from intraday import signals, store
from intraday.store import NY
from intraday.strategies.orb import ORB


@lru_cache(maxsize=4096)
def _expected_move(path: str, mtime: float) -> float:
    """SPY's expected one-day move (fraction of spot) from one snapshot; cached per file version."""
    from intraday import options_signals as osig

    chain = pd.read_parquet(path)
    terms = osig.term_structure(chain)
    vol = osig.implied_trading_vol(terms, 390.0)
    return float(vol / (252 ** 0.5)) if vol == vol else float("nan")


def expected_move_before_open(root, day, symbol: str = "SPY") -> float:
    """Expected move from the last snapshot taken before ``day``'s open (searching back 5 days)."""
    open_ = pd.Timestamp.combine(day, pd.Timestamp("09:30").time()).tz_localize(NY)
    for back in range(0, 6):
        d = day - timedelta(days=back)
        files = [p for p in store.chain_snapshots(root, symbol, d) if store.snapshot_time(p) < open_]
        if files:
            p = files[-1]
            return _expected_move(str(p), Path(p).stat().st_mtime)
    return float("nan")


@dataclass(frozen=True)
class QuietBreakout:
    orb: ORB = field(default_factory=lambda: ORB(reward=float("inf")))
    max_range_ratio: float | None = 0.7
    min_expected_move: float | None = None
    root: str | None = None
    market: str = "SPY"

    def day_ok(self, day) -> bool:
        if self.min_expected_move is None:
            return True
        em = expected_move_before_open(self.root, day) if self.root else float("nan")
        return em == em and em >= self.min_expected_move

    def symbol_ok(self, history) -> bool:
        if self.max_range_ratio is None:
            return True
        if len(history) < 15:
            return False
        daily = signals.daily_bars({i: b for i, b in enumerate(history)})
        atr = signals.atr(daily, 14).iloc[-2]                 # the average before yesterday
        prev = daily.iloc[-2]["close"]
        y = daily.iloc[-1]
        true_range = max(y["high"] - y["low"], abs(y["high"] - prev), abs(y["low"] - prev)) / y["close"]
        return atr == atr and true_range <= self.max_range_ratio * atr

    def __call__(self, day, bars: dict, history: dict) -> dict:
        if not self.day_ok(day):
            return {}
        wishes = self.orb(day, bars, history)
        return {s: w for s, w in wishes.items() if self.symbol_ok(history.get(s) or [])}
