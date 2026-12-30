"""VWAP mean reversion.

VWAP is the average price everyone paid today. Large funds work orders against it, so a stock that
has been pushed far below it without news often drifts back. The bet: buy the stretch, sell at VWAP.
The danger is a trend day, when the stock keeps falling; the stop and the market filter are there for
that.

Rules, per symbol and session (long only; ``sides="both"`` adds the mirror image above VWAP):

1. the stretch is measured in VWAP standard deviations (``signals.vwap_zscore``), not in percent, so
   one threshold fits a quiet ETF and a jumpy stock alike; nothing before ``start_minute`` (the bands
   need some prices) or after ``last_entry_minute``;
2. enter on the first close at least ``entry_z`` deviations below VWAP; optional filters at that minute:
   ``with_market`` (not while SPY trends down: below its VWAP and its opening range) and ``max_z``
   (skip a stretch beyond this many deviations: a crash, not a wobble);
3. the stop is fixed at entry, ``stop_z`` deviations below VWAP; exit when the close gets back to
   ``exit_z`` deviations from VWAP (0 = VWAP itself), at the stop, or at the close.

One try per symbol and session; every rule uses bars up to the minute it is applied to.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from intraday import signals


@dataclass(frozen=True)
class VWAPRevert:
    entry_z: float = 2.0
    exit_z: float = 0.0
    stop_z: float = 3.5
    max_z: float = math.inf
    start_minute: int = 30
    last_entry_minute: int = 330          # 15:00
    with_market: bool = False
    sides: str = "long"
    market: str = "SPY"
    symbols: tuple[str, ...] | None = None

    def __call__(self, day, bars: dict, history: dict) -> dict:
        trend = None
        if self.with_market:
            m = bars.get(self.market)
            if m is None:
                return {}
            trend = pd.Series(signals.regime(m)["trend"].to_numpy(), index=m["ts"])
        names = self.symbols or tuple(s for s in bars if s != self.market)
        return {s: self.wishes(bars[s], trend) for s in names if s in bars}

    def wishes(self, b: pd.DataFrame, trend: pd.Series | None = None) -> pd.DataFrame:
        """``target`` and ``stop`` per bar of one symbol's session."""
        zs = signals.vwap_zscore(b, min_bars=self.start_minute)
        z, v, sd = (zs[c].to_numpy(float) for c in ("vwap_z", "vwap", "vwap_std"))
        mkt = (trend.reindex(pd.DatetimeIndex(b["ts"])).ffill().fillna(0).to_numpy() if trend is not None
               else None)
        minute = signals._minute_of_session(b).to_numpy()
        target = np.zeros(len(b))
        stop = np.full(len(b), np.nan)
        direction, stop_px, done = 0, math.nan, False
        for i in range(len(b)):
            if not np.isfinite(z[i]):
                continue
            if direction == 0 and not done and minute[i] <= self.last_entry_minute:
                side = 1 if z[i] <= -self.entry_z else -1 if z[i] >= self.entry_z else 0
                if side == -1 and self.sides != "both":
                    side = 0
                if side and abs(z[i]) <= self.max_z and (mkt is None or mkt[i] != -side):
                    direction = side
                    stop_px = v[i] - side * self.stop_z * sd[i]
            if direction != 0:
                if direction * z[i] >= -self.exit_z and target[i - 1] == direction:
                    direction, done = 0, True        # back at VWAP: flat from here
                    continue
                target[i] = direction
                stop[i] = stop_px
        return pd.DataFrame({"target": target, "stop": stop}, index=b.index)
