"""Gap and go, and gap fade: trade only the days a stock opens far from yesterday's close.

A big opening gap is news being priced. With heavy trading before the open the move tends to carry
on (**go**); with little behind it, it tends to give the gap back (**fade**, a "gap fill"). Either
way it happens on a few days a month, and the moves are large, which is what an account paying
about 0.3% a round trip needs.

Rules, per symbol and session:

1. the gap is today's first price against the previous session's close: ``min_gap`` (e.g. 2%);
2. optional: pre-market volume today at least ``min_pre_rvol`` (or at most ``max_pre_rvol``) times
   its median over the last 10 days (needs the all-session bars, ``root``); the pre-market ends at
   09:30, so this is known before the first trade;
3. wait ``confirm`` minutes, then
   * **go**: buy a gap up that is still above its first price; stop at the low of those minutes;
     hold to the close;
   * **fade**: buy a gap down that has bounced off its low (close above the low of those
     minutes); stop at that low; take profit at the previous close (the gap filled), else the close.

Long only by default; ``sides="both"`` adds the mirror images (short a failing gap down, short a
gap up to fade it). Every rule uses bars up to the minute it is applied to.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from intraday.collect.allbars import load_allbars


@lru_cache(maxsize=256)
def _premarket_volume(root: str, symbol: str, stamp: float) -> pd.Series:
    """Pre-market volume per New York day for one symbol (cached; ``stamp`` changes when files do)."""
    b = load_allbars(symbol, root)
    if b.empty:
        return pd.Series(dtype=float)
    pre = b[b["session"] == "pre"]
    return pre.groupby(pre["ts"].dt.tz_convert("America/New_York").dt.date)["volume"].sum().astype(float)


def premarket_rvol(root, symbol: str, day, lookback: int = 10) -> float:
    """Pre-market (04:00-09:30) volume on ``day`` over its median on the previous ``lookback`` days."""
    if root is None:
        return float("nan")
    base = Path(root) / "allbars"
    stamp = base.stat().st_mtime if base.exists() else 0.0
    vol = _premarket_volume(str(root), symbol, stamp)
    if day not in vol.index:
        return float("nan")
    past = vol[vol.index < day].tail(lookback)
    return float(vol[day] / past.median()) if len(past) >= 3 and past.median() > 0 else float("nan")


@dataclass(frozen=True)
class Gap:
    mode: str = "go"                 # "go" or "fade"
    min_gap: float = 0.02
    confirm: int = 5                 # minutes to wait after the open
    min_pre_rvol: float = 0.0        # pre-market volume at least this multiple of usual (needs root)
    max_pre_rvol: float = np.inf     # ... and at most this (a gap with little behind it, for fades)
    sides: str = "long"
    root: str | None = None
    market: str = "SPY"
    symbols: tuple[str, ...] | None = None

    def __call__(self, day, bars: dict, history: dict) -> dict:
        names = self.symbols or tuple(s for s in bars if s != self.market)
        out = {}
        for s in names:
            b, past = bars.get(s), history.get(s) or []
            if b is None or not past or len(b) <= self.confirm:
                continue
            prev_close = float(past[-1]["close"].iloc[-1])
            needs = self.min_pre_rvol > 0 or np.isfinite(self.max_pre_rvol)
            rvol = premarket_rvol(self.root, s, day) if needs else np.inf
            out[s] = self.wishes(b, prev_close, rvol)
        return out

    def wishes(self, b: pd.DataFrame, prev_close: float, pre_rvol: float = np.inf) -> pd.DataFrame:
        n = len(b)
        target, stop = np.zeros(n), np.full(n, np.nan)
        first = float(b["open"].iloc[0])
        gap = first / prev_close - 1.0
        if np.isfinite(self.max_pre_rvol) and not pre_rvol <= self.max_pre_rvol:
            return pd.DataFrame({"target": target, "stop": stop}, index=b.index)
        if abs(gap) < self.min_gap or not (pre_rvol >= self.min_pre_rvol):
            return pd.DataFrame({"target": target, "stop": stop}, index=b.index)
        k = self.confirm
        lo, hi = float(b["low"].iloc[:k + 1].min()), float(b["high"].iloc[:k + 1].max())
        c = float(b["close"].iloc[k])
        up = gap > 0
        if self.mode == "go":
            side = (1 if c > first else 0) if up else (-1 if c < first else 0)
            stop_px = lo if side > 0 else hi
            take = np.inf if side > 0 else -np.inf
        else:                                                  # fade: bet on the gap filling
            side = (-1 if c < hi else 0) if up else (1 if c > lo else 0)
            stop_px = lo if side > 0 else hi
            take = prev_close
        if side == -1 and self.sides != "both":
            side = 0
        if side == 0:
            return pd.DataFrame({"target": target, "stop": stop}, index=b.index)
        closes = b["close"].to_numpy(float)
        for i in range(k, n):
            if i > k and side * (closes[i] - take) >= 0:      # gap filled: flat from here
                break
            target[i], stop[i] = side, stop_px
        return pd.DataFrame({"target": target, "stop": stop}, index=b.index)
