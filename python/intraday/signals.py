"""Signals from 1-minute bars, computed without look-ahead.

Timing rule: a bar's timestamp is the start of its minute, and everything in that row is known when
the minute ends. So the value in the row of the 10:15 bar uses bars up to and including 10:15, and
is usable from 10:16. Every function here obeys that rule, and the tests check it by changing later
bars and verifying that earlier values do not move.

Session-level functions take one session's bars (columns ``ts, open, high, low, close, volume``,
time-ordered) and return a Series aligned with them. Daily functions take one row per session
(``daily_bars``).
"""
from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import pandas as pd

from intraday.market_calendar import NY


def _minute_of_session(bars: pd.DataFrame) -> pd.Series:
    """Minutes since the open: 0 for the 09:30 bar."""
    ts = pd.to_datetime(bars["ts"], utc=True)
    if len(ts):
        first, last = ts.iloc[0].tz_convert(NY), ts.iloc[-1].tz_convert(NY)
        if first.date() == last.date() and first.utcoffset() == last.utcoffset():
            # one session (the usual case): a subtraction, much faster than converting every bar
            open_ = (first.normalize() + pd.Timedelta(hours=9, minutes=30)).tz_convert("UTC")
            return ((ts - open_) // pd.Timedelta(minutes=1)).astype(int)
    ny = ts.dt.tz_convert(NY)
    return ((ny.dt.hour * 60 + ny.dt.minute) - (9 * 60 + 30)).astype(int)


# ---------------------------------------------------------------- within one session

def vwap(bars: pd.DataFrame) -> pd.Series:
    """Volume-weighted average price since the open, using each bar's typical price (H + L + C) / 3.

    Before any volume has traded, the typical price itself.
    """
    typical = (bars["high"] + bars["low"] + bars["close"]) / 3.0
    vol = bars["volume"].astype(float)
    cum_vol = vol.cumsum()
    out = (typical * vol).cumsum() / cum_vol
    return out.where(cum_vol > 0, typical).rename("vwap")


def vwap_distance(bars: pd.DataFrame) -> pd.Series:
    """How far the close is from VWAP, as a fraction of VWAP (+0.002 = 0.2% above)."""
    return (bars["close"] / vwap(bars) - 1.0).rename("vwap_distance")


def vwap_zscore(bars: pd.DataFrame, min_bars: int = 30) -> pd.DataFrame:
    """How many VWAP standard deviations the close is from VWAP.

    The deviation is the volume-weighted standard deviation of the typical price around VWAP since the
    open (the "VWAP bands" on trading screens). NaN for the first ``min_bars`` bars, while it rests on
    too few prices. Columns: ``vwap``, ``vwap_std``, ``vwap_z``.
    """
    typical = (bars["high"] + bars["low"] + bars["close"]) / 3.0
    vol = bars["volume"].astype(float)
    cum_vol = vol.cumsum()
    v = vwap(bars)
    with np.errstate(divide="ignore", invalid="ignore"):
        var = (vol * typical**2).cumsum() / cum_vol - v**2
    std = np.sqrt(var.clip(lower=0.0)).where(cum_vol > 0)
    std = std.where(pd.Series(np.arange(len(bars)) >= min_bars - 1, index=bars.index))
    with np.errstate(divide="ignore", invalid="ignore"):
        z = (bars["close"] - v) / std
    z = z.where(std > 0)
    return pd.DataFrame({"vwap": v, "vwap_std": std, "vwap_z": z}, index=bars.index)


def opening_range(bars: pd.DataFrame, minutes: int = 15) -> pd.DataFrame:
    """High and low of the session's first ``minutes`` minutes.

    Known only once the range is complete: NaN on the bars inside it, then constant.
    Columns: ``or_high``, ``or_low``, ``or_width`` (as a fraction of the range's midpoint).
    """
    m = _minute_of_session(bars).to_numpy()
    inside = m < minutes
    high, low = bars["high"].to_numpy(float), bars["low"].to_numpy(float)
    hi = high[inside].max() if inside.any() else np.nan
    lo = low[inside].min() if inside.any() else np.nan
    known = m >= minutes - 1           # the last bar of the range completes it
    or_high = np.where(known, hi, np.nan)
    or_low = np.where(known, lo, np.nan)
    width = (or_high - or_low) / ((or_high + or_low) / 2.0)
    return pd.DataFrame({"or_high": or_high, "or_low": or_low, "or_width": width}, index=bars.index)


def breakout(bars: pd.DataFrame, minutes: int = 15) -> pd.Series:
    """+1 when the close is above the opening range, -1 below it, 0 inside (or before it is known)."""
    rng = opening_range(bars, minutes)
    up = bars["close"] > rng["or_high"]
    down = bars["close"] < rng["or_low"]
    return pd.Series(np.select([up, down], [1, -1], 0), index=bars.index, name="breakout")


def session_return(bars: pd.DataFrame) -> pd.Series:
    """Return from the session's first open to each close."""
    return (bars["close"] / bars["open"].iloc[0] - 1.0).rename("session_return")


def realized_vol(bars: pd.DataFrame, window: int = 30, minutes_per_year: float = 252 * 390) -> pd.Series:
    """Annualized volatility of 1-minute log returns over the last ``window`` bars (NaN until full)."""
    r = np.log(bars["close"]).diff()
    return (r.rolling(window).std() * np.sqrt(minutes_per_year)).rename("realized_vol")


def relative_volume(bars: pd.DataFrame, history: Sequence[pd.DataFrame]) -> pd.Series:
    """Volume so far today divided by the average volume up to the same minute in past sessions.

    1.0 = a normal day so far; 2.0 = twice the usual volume by this time. ``history`` holds the
    previous sessions (only past ones: passing today's or later sessions would be look-ahead).
    NaN if no history covers that minute.
    """
    m = _minute_of_session(bars)
    today = bars["volume"].astype(float).cumsum()
    curves = []
    for past in history:
        cum = past["volume"].astype(float).cumsum()
        curves.append(pd.Series(cum.to_numpy(), index=_minute_of_session(past).to_numpy()))
    if not curves:
        return pd.Series(np.nan, index=bars.index, name="relative_volume")
    usual = pd.concat(curves, axis=1).mean(axis=1)
    expected = usual.reindex(m.to_numpy()).to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        out = today.to_numpy() / expected
    out[~np.isfinite(out)] = np.nan
    return pd.Series(out, index=bars.index, name="relative_volume")


# ---------------------------------------------------------------- across sessions

def daily_bars(sessions: dict) -> pd.DataFrame:
    """One row per session: open, high, low, close, volume (index: session date, oldest first)."""
    rows = {day: {"open": b["open"].iloc[0], "high": b["high"].max(), "low": b["low"].min(),
                  "close": b["close"].iloc[-1], "volume": int(b["volume"].sum())}
            for day, b in sorted(sessions.items()) if len(b)}
    return pd.DataFrame.from_dict(rows, orient="index")


def gap(daily: pd.DataFrame) -> pd.Series:
    """Opening gap: today's open against the previous session's close (NaN for the first session)."""
    return (daily["open"] / daily["close"].shift(1) - 1.0).rename("gap")


def atr(daily: pd.DataFrame, n: int = 14) -> pd.Series:
    """Average true range over the last ``n`` completed sessions, as a fraction of the close.

    The value in a session's row uses that session and the ones before it, so for trading on a
    given day use the previous row (``atr(...).shift(1)``): a day's range is only known at its close.
    """
    prev_close = daily["close"].shift(1)
    tr = pd.concat([daily["high"] - daily["low"], (daily["high"] - prev_close).abs(),
                    (daily["low"] - prev_close).abs()], axis=1).max(axis=1)
    return (tr.rolling(n, min_periods=n).mean() / daily["close"]).rename("atr")


def regime(market: pd.DataFrame, minutes: int = 15) -> pd.DataFrame:
    """The market's state within a session, from its bars (SPY in this project).

    Columns: ``trend`` (+1 above VWAP and above the opening range, -1 below both, 0 otherwise),
    ``session_return``, ``realized_vol``.
    """
    above = (market["close"] > vwap(market)) & (breakout(market, minutes) == 1)
    below = (market["close"] < vwap(market)) & (breakout(market, minutes) == -1)
    return pd.DataFrame({"trend": np.select([above, below], [1, -1], 0),
                         "session_return": session_return(market),
                         "realized_vol": realized_vol(market)}, index=market.index)
