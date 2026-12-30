"""Relative strength and intraday momentum: at most one trade a symbol a day, held to the close.

**Relative strength** (``RelativeStrength``): at ``at_minute`` (default 10:30), rank the stocks by
their return since yesterday's close minus the market's (SPY) and, when its bars are in the session,
minus their sector ETF's (intraday.universe.SECTORS). Buy the ``top`` strongest whose excess return
is at least ``min_excess`` and whose own return is positive; stop at the session's low so far; hold
to the close. The bet: institutions that started buying a name in the morning keep at it all day.

**Intraday momentum** (``IntradayMomentum``): documented for SPY (Gao, Han, Li and Zhou, "Market
intraday momentum", 2018): the return from yesterday's close to 10:00 predicts the last half hour.
On the bar of ``enter_minute`` (default 15:29, so the order fills at 15:30), buy the symbol if that
morning return was at least ``min_move``; hold to the close. Only days with a big morning qualify,
since the last half hour rarely moves 0.3%.

Both look only at bars up to the minute they act on.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from intraday import universe


def _flat(b: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({"target": np.zeros(len(b)), "stop": np.full(len(b), np.nan)}, index=b.index)


@dataclass(frozen=True)
class RelativeStrength:
    at_minute: int = 60
    top: int = 1
    min_excess: float = 0.005
    use_sector: bool = True
    market: str = "SPY"
    symbols: tuple[str, ...] = universe.STOCKS

    def __call__(self, day, bars: dict, history: dict) -> dict:
        m = bars.get(self.market)
        if m is None or not history.get(self.market) or len(m) <= self.at_minute:
            return {}
        k = self.at_minute

        def ret(sym):
            b, past = bars.get(sym), history.get(sym) or []
            if b is None or not past or len(b) <= k:
                return None
            return float(b["close"].iloc[k]) / float(past[-1]["close"].iloc[-1]) - 1.0

        market_ret = ret(self.market)
        scores = {}
        for s in self.symbols:
            r = ret(s)
            if r is None:
                continue
            bench = market_ret
            sector = universe.sector_of(s)
            if self.use_sector and sector and ret(sector) is not None:
                bench = max(market_ret, ret(sector))         # beat both
            scores[s] = (r - bench, r)
        chosen = [s for s, (ex, r) in sorted(scores.items(), key=lambda x: -x[1][0])
                  if ex >= self.min_excess and r > 0][: self.top]
        out = {s: _flat(bars[s]) for s in scores}
        for s in chosen:
            b = bars[s]
            w = _flat(b)
            w.iloc[k:, 0] = 1
            w.iloc[k:, 1] = float(b["low"].iloc[: k + 1].min())
            out[s] = w
        return out


@dataclass(frozen=True)
class IntradayMomentum:
    first_minutes: int = 30
    enter_minute: int = 359          # decide on the 15:29 bar, buy at 15:30 (the last entry minute)
    min_move: float = 0.005
    symbols: tuple[str, ...] = ("SPY", "QQQ")

    def __call__(self, day, bars: dict, history: dict) -> dict:
        out = {}
        for s in self.symbols:
            b, past = bars.get(s), history.get(s) or []
            if b is None or not past or len(b) <= self.enter_minute:
                continue
            w = _flat(b)
            morning = float(b["close"].iloc[self.first_minutes - 1]) / float(past[-1]["close"].iloc[-1]) - 1.0
            if morning >= self.min_move:
                w.iloc[self.enter_minute:, 0] = 1
            out[s] = w
        return out
