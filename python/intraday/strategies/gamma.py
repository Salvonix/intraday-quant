"""Dealer-gamma regime: breakouts when dealers amplify moves, mean reversion when they damp them.

Option dealers hedge the options they hold by trading the stock. Long gamma (they own more of it),
they sell into rallies and buy dips, which damps moves: stretches from VWAP tend to come back. Short
gamma, they must buy rallies and sell dips, which amplifies moves: breakouts tend to run. The total
dealer gamma of SPY's options (``options_signals.gamma_exposure``, with its stated assumption that
dealers are long the calls and short the puts customers hold) gives the regime for the whole market.

Rules, per symbol and session:

* the regime at a minute is the sign of SPY's total dealer gamma in the latest chain snapshot taken
  **at or before** that minute (``regime_at``); before the day's first snapshot it is unknown and
  nothing is entered (``use_previous_day=True`` uses the previous session's last snapshot instead);
* flat and short gamma: follow the ``trend`` strategy (an opening range breakout); flat and long gamma:
  follow the ``revert`` strategy (VWAP mean reversion). Either can be None, which turns this into a
  filter: ``GammaRegime(revert=None)`` is the breakout traded only when gamma is negative;
* once in a position, follow the strategy that opened it until it is flat, whatever the regime does.

Needs optlib (``pip install -e ".[optlib]"``) and the chain snapshots in the store.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from intraday import store
from intraday.strategies.orb import ORB
from intraday.strategies.vwap_revert import VWAPRevert


@lru_cache(maxsize=4096)
def _snapshot_gex(path: str, mtime: float) -> tuple[pd.Timestamp, float]:
    """(time taken, total dealer gamma) of one snapshot file; cached per file version."""
    from intraday import options_signals

    chain = pd.read_parquet(path)
    gex = options_signals.gamma_exposure(chain)["gex"].sum()
    return pd.Timestamp(chain["snapshot_ts"].iloc[0]), float(gex)


def gamma_by_snapshot(root, symbol: str, day: date) -> pd.Series:
    """Total dealer gamma (USD per 1% move) per snapshot of ``symbol`` on ``day``, indexed by time taken."""
    pairs = [_snapshot_gex(str(p), Path(p).stat().st_mtime) for p in store.chain_snapshots(root, symbol, day)]
    if not pairs:
        return pd.Series(dtype=float)
    s = pd.Series({t: g for t, g in pairs}).sort_index()
    s.index = pd.DatetimeIndex(s.index).tz_convert("UTC")
    return s


def regime_at(times, gamma: pd.Series) -> np.ndarray:
    """Sign of the latest snapshot's gamma at or before each time (+1, -1, or 0 when none yet)."""
    times = pd.DatetimeIndex(pd.to_datetime(times, utc=True))
    if gamma.empty:
        return np.zeros(len(times), dtype=int)
    idx = gamma.index.searchsorted(times, side="right") - 1
    signs = np.sign(gamma.to_numpy())
    return np.where(idx >= 0, signs[np.clip(idx, 0, None)], 0).astype(int)


@dataclass(frozen=True)
class GammaRegime:
    root: str = "data"
    trend: ORB | None = field(default_factory=ORB)
    revert: VWAPRevert | None = field(default_factory=VWAPRevert)
    options_symbol: str = "SPY"
    use_previous_day: bool = False
    market: str = "SPY"
    symbols: tuple[str, ...] | None = None

    def regime(self, day: date, ts) -> np.ndarray:
        gamma = gamma_by_snapshot(self.root, self.options_symbol, day)
        if self.use_previous_day:
            earlier = [d for d in store.sessions(self.root) if d < day]
            for d in reversed(earlier[-5:]):
                prev = gamma_by_snapshot(self.root, self.options_symbol, d)
                if not prev.empty:
                    gamma = pd.concat([prev.iloc[-1:], gamma])
                    break
        return regime_at(ts, gamma)

    def __call__(self, day, bars: dict, history: dict) -> dict:
        names = self.symbols or tuple(s for s in bars if s != self.market)
        trend = self.trend(day, bars, history) if self.trend else {}
        revert = self.revert(day, bars, history) if self.revert else {}
        out = {}
        for s in names:
            if s not in bars:
                continue
            reg = self.regime(day, bars[s]["ts"])
            out[s] = self.combine(reg, trend.get(s), revert.get(s), len(bars[s]))
        return out

    @staticmethod
    def combine(reg: np.ndarray, trend: pd.DataFrame | None, revert: pd.DataFrame | None,
                n: int) -> pd.DataFrame:
        """Pick, minute by minute, which strategy's wishes to follow (see the module docstring)."""
        def arrays(w):
            if w is None:
                return np.zeros(n), np.zeros(n)
            return w["target"].to_numpy(), w["stop"].to_numpy()
        t_tgt, t_stop = arrays(trend)
        r_tgt, r_stop = arrays(revert)
        target = np.zeros(n)
        stop = np.full(n, np.nan)
        active = None                                  # "trend" or "revert" while in a position
        for i in range(n):
            if active is None:
                if reg[i] < 0 and t_tgt[i] != 0:
                    active = "trend"
                elif reg[i] > 0 and r_tgt[i] != 0:
                    active = "revert"
            if active == "trend":
                target[i], stop[i] = t_tgt[i], t_stop[i]
            elif active == "revert":
                target[i], stop[i] = r_tgt[i], r_stop[i]
            if active is not None and target[i] == 0:
                active = None
        return pd.DataFrame({"target": target, "stop": stop})
