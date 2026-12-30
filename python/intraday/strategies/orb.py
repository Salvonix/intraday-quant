"""Opening range breakout.

The first minutes of a session set a range while overnight orders are absorbed. A close above it
says buyers won that fight; the bet is that the move continues. The stop goes at the other side of
the range (or its midpoint): if the price falls back through, the idea was wrong.

Rules, per symbol and session (long side; the short side mirrors it with ``sides="both"``):

1. the range is the high and low of the first ``minutes`` minutes (known once its last bar closes);
2. enter on the first close above the range high, if the filters agree at that minute:
   ``max_width`` (skip ranges wider than this fraction of the price: the stop would be too far),
   ``min_rvol`` (volume so far today at least this multiple of the usual by that minute) and
   ``with_market`` (only when SPY trends the same way: above its VWAP and its own range);
3. exit at ``reward`` times the risk (entry - stop) above the entry, at the stop, or at the close.

One try per symbol and session. Every rule uses bars up to the minute it is applied to, so the
engine (which acts at the next open) never trades on a later price.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from intraday import signals


@dataclass(frozen=True)
class ORB:
    minutes: int = 15
    reward: float = 2.0                 # take profit at this many R; math.inf: hold to the close
    stop: str = "range"                 # "range": the other side of the range; "mid": its midpoint
    max_width: float = math.inf         # skip a range wider than this fraction of the price
    min_rvol: float = 0.0               # relative volume at the breakout (needs history)
    with_market: bool = False           # trade only in the market's direction (SPY regime)
    sides: str = "long"                 # "long" or "both"
    market: str = "SPY"
    symbols: tuple[str, ...] | None = None   # default: every symbol in the session but the market

    def __call__(self, day, bars: dict, history: dict) -> dict:
        trend = None
        if self.with_market:
            m = bars.get(self.market)
            if m is None:
                return {}
            trend = pd.Series(signals.regime(m, self.minutes)["trend"].to_numpy(), index=m["ts"])
        names = self.symbols or tuple(s for s in bars if s != self.market)
        return {s: self.wishes(bars[s], history.get(s, []), trend) for s in names if s in bars}

    def wishes(self, b: pd.DataFrame, history, trend: pd.Series | None = None) -> pd.DataFrame:
        """``target`` and ``stop`` per bar of one symbol's session."""
        rng = signals.opening_range(b, self.minutes)
        close = b["close"].to_numpy(float)
        hi, lo, width = (rng[c].to_numpy(float) for c in ("or_high", "or_low", "or_width"))
        rvol = (signals.relative_volume(b, history).to_numpy(float) if self.min_rvol > 0
                else np.full(len(b), np.inf))
        mkt = (trend.reindex(pd.DatetimeIndex(b["ts"])).ffill().fillna(0).to_numpy() if trend is not None
               else None)

        target = np.zeros(len(b))
        stop = np.full(len(b), np.nan)
        direction, stop_px, take, done = 0, math.nan, math.nan, False
        for i in range(len(b)):
            if direction == 0 and not done and np.isfinite(hi[i]):
                side = 1 if close[i] > hi[i] else -1 if close[i] < lo[i] else 0
                if side == -1 and self.sides != "both":
                    side = 0
                ok = (side != 0 and width[i] <= self.max_width and rvol[i] >= self.min_rvol
                      and (mkt is None or mkt[i] == side))
                if ok:
                    direction = side
                    far = lo[i] if side > 0 else hi[i]
                    stop_px = (hi[i] + lo[i]) / 2.0 if self.stop == "mid" else far
                    take = close[i] + self.reward * (close[i] - stop_px)
            if direction != 0:
                if direction * (close[i] - take) >= 0 and i > 0 and target[i - 1] == direction:
                    direction, done = 0, True          # target reached: flat from here
                    continue
                target[i] = direction
                stop[i] = stop_px
        return pd.DataFrame({"target": target, "stop": stop}, index=b.index)
