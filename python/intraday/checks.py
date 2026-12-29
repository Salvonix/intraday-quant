"""Data checks: find what is wrong with stored data before a backtest trades on it.

Each problem is an ``Issue`` with a severity:

* ``error``: the data is wrong or unusable as it is (a bar outside the session, high below low,
  a stale chain). A backtest should skip that session.
* ``warning``: the data is usable but imperfect (a few missing minutes, zero-volume bars, a large
  one-minute move to look at). A backtest can use it, knowing.

    python -m intraday.collect check --root data

The checks only read files; they never change stored data.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from intraday import store
from intraday.market_calendar import NY, is_trading_day, session_bounds, session_minutes

MISSING_ERROR = 0.05      # more than this share of a session's minutes missing: error
JUMP = 0.03               # a one-minute close-to-close move above 3%: worth a look
ZERO_VOLUME_WARN = 0.02   # more than 2% of a session's bars with zero volume
SPOT_GAP = 0.005          # chain spot more than 0.5% from the stock's bar close at that minute
IV_RANGE = (0.01, 3.0)    # implied vols outside this range are treated as broken
IV_BAD_SHARE = 0.10       # more than 10% of a chain's quotes with a broken implied vol
MIN_EXPIRIES = 3


@dataclass(frozen=True)
class Issue:
    severity: str         # "error" or "warning"
    kind: str             # what was checked, e.g. "missing minutes"
    symbol: str
    day: date
    detail: str


def _ranges(times: list[pd.Timestamp]) -> str:
    """Consecutive minutes as compact ranges: 12:46-12:59 (14), 15:02."""
    if not times:
        return ""
    parts, start, prev = [], times[0], times[0]
    for t in times[1:] + [None]:
        if t is not None and t - prev == pd.Timedelta(minutes=1):
            prev = t
            continue
        n = int((prev - start) / pd.Timedelta(minutes=1)) + 1
        parts.append(f"{start:%H:%M}" if n == 1 else f"{start:%H:%M}-{prev:%H:%M} ({n})")
        if t is not None:
            start = prev = t
    return ", ".join(parts)


# ---------------------------------------------------------------- bars

def check_bars(bars: pd.DataFrame, symbol: str, day: date) -> list[Issue]:
    """Check one session of one symbol's 1-minute bars."""
    out: list[Issue] = []

    def add(severity, kind, detail):
        out.append(Issue(severity, kind, symbol, day, detail))

    if not is_trading_day(day):
        add("error", "not a trading day", f"{len(bars)} bars stored for a day the market was closed")
        return out
    if bars.empty:
        add("error", "empty session", "no bars")
        return out

    ts = pd.to_datetime(bars["ts"], utc=True).dt.tz_convert(NY)
    start, end = (pd.Timestamp(t) for t in session_bounds(day))

    outside = ts[(ts < start) | (ts >= end)]
    if len(outside):
        add("error", "outside the session", f"{len(outside)} bars, first at {outside.iloc[0]:%H:%M}")
    off_grid = ts[(ts.dt.second != 0) | (ts.dt.microsecond != 0)]
    if len(off_grid):
        add("error", "off the minute grid", f"{len(off_grid)} bars, first at {off_grid.iloc[0]:%H:%M:%S}")
    if ts.duplicated().any():
        add("error", "duplicate times", f"{int(ts.duplicated().sum())} repeated timestamps")

    o, h, lo, c = (bars[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    bad_ohlc = (h < np.maximum(o, c)) | (lo > np.minimum(o, c)) | (h < lo)
    if bad_ohlc.any():
        add("error", "inconsistent OHLC",
            f"{int(bad_ohlc.sum())} bars where high/low do not bound open/close")

    expected = pd.date_range(start, end, freq="1min", inclusive="left")
    missing = sorted(set(expected) - set(ts))
    if missing:
        share = len(missing) / session_minutes(day)
        add("error" if share > MISSING_ERROR else "warning", "missing minutes",
            f"{len(missing)} of {session_minutes(day)} ({share:.1%}): {_ranges(missing)}")

    zero = int((bars["volume"] == 0).sum())
    if zero > ZERO_VOLUME_WARN * len(bars):
        add("warning", "zero volume", f"{zero} of {len(bars)} bars")

    order = np.argsort(ts.to_numpy())
    closes, times = c[order], ts.iloc[order]
    moves = np.abs(np.diff(closes) / closes[:-1])
    big = np.flatnonzero(moves > JUMP)
    if big.size:
        worst = big[np.argmax(moves[big])]
        when = times.iloc[worst + 1]
        add("warning", "large one-minute move",
            f"{big.size} moves over {JUMP:.0%}, largest {moves[worst]:.1%} at {when:%H:%M}")
    return out


# ---------------------------------------------------------------- chains

def check_chain(chain: pd.DataFrame, symbol: str, taken: pd.Timestamp,
                bars: pd.DataFrame | None = None) -> list[Issue]:
    """Check one chain snapshot; ``bars`` (the session's bars of the underlying) adds a spot check."""
    taken = pd.Timestamp(taken).tz_convert(NY)
    day = taken.date()
    out: list[Issue] = []

    def add(severity, kind, detail):
        out.append(Issue(severity, kind, symbol, day, f"{taken:%H:%M}: {detail}"))

    if chain.empty:
        add("error", "empty chain", "no quotes")
        return out
    newest = pd.to_datetime(chain["last_trade_ts"], utc=True).max()
    if pd.isna(newest) or newest.tz_convert(NY).date() != day:
        add("error", "stale chain", f"newest trade {newest}")
    n_exp = chain["expiry"].nunique()
    if n_exp < MIN_EXPIRIES:
        add("warning", "few expiries", f"{n_exp} expiries")
    iv = chain["implied_vol"]
    bad_iv = ~iv.between(*IV_RANGE)
    if bad_iv.mean() > IV_BAD_SHARE:
        add("warning", "implausible implied vols", f"{bad_iv.mean():.0%} of quotes outside {IV_RANGE}")
    if bars is not None and not bars.empty:
        ts = pd.to_datetime(bars["ts"], utc=True)
        before = bars[ts <= taken.tz_convert("UTC")]
        if len(before):
            ref = float(before["close"].iloc[-1])
            spot = float(chain["spot"].iloc[0])
            gap = abs(spot / ref - 1)
            if gap > SPOT_GAP:
                add("warning", "spot differs from bars",
                    f"chain spot {spot:.2f}, bar close {ref:.2f} ({gap:.2%})")
    return out


# ---------------------------------------------------------------- the store

def check_store(root, symbols, chain_symbols=(), days: int | None = None) -> list[Issue]:
    """Check every stored session (the last ``days`` sessions if given) and chain snapshot."""
    sessions = store.sessions(root)
    if days is not None:
        sessions = sessions[-days:]
    issues: list[Issue] = []
    for day in sessions:
        for sym in symbols:
            path = store.bars_path(root, sym, day)
            if path.exists():
                issues += check_bars(pd.read_parquet(path), sym, day)
            elif is_trading_day(day):
                issues.append(Issue("warning", "session not stored", sym, day, "no bars file"))
    for sym in chain_symbols:
        for path in store.chain_snapshots(root, sym):
            taken = store.snapshot_time(path)
            if days is not None and sessions and taken.date() < sessions[0]:
                continue
            bars_file = store.bars_path(root, sym, taken.date())
            bars = pd.read_parquet(bars_file) if bars_file.exists() else None
            issues += check_chain(pd.read_parquet(path), sym, taken, bars)
    return issues


def as_table(issues: list[Issue]) -> pd.DataFrame:
    """Issues as a table, errors first, then by day and symbol."""
    df = pd.DataFrame([vars(i) for i in issues], columns=["severity", "kind", "symbol", "day", "detail"])
    return df.sort_values(["severity", "day", "symbol"], key=lambda s: s.map({"error": 0, "warning": 1})
                          if s.name == "severity" else s).reset_index(drop=True)
