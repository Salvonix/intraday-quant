"""Sessions for a backtest, read from the store, with the sessions the data checks reject left out.

Two sources hold regular-session 1-minute bars: ``bars/`` (Yahoo, collected since 2026-12-17) and
``allbars/`` (moomoo OpenD, every session, backfilled to late October 2026). ``source="auto"`` takes,
per symbol and day, the OpenD bars when they are stored and Yahoo's otherwise.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd

from intraday import checks, store
from intraday.collect.allbars import allbars_path, session_of
from intraday.market_calendar import is_trading_day
from intraday.store import BAR_COLUMNS, NY


def _allbars_days(root, symbol: str) -> list[date]:
    base = Path(root) / "allbars"
    if not base.exists():
        return []
    return sorted(date.fromisoformat(p.name) for p in base.iterdir()
                  if p.is_dir() and (p / f"{symbol}.parquet").exists())


def bounded(b: pd.DataFrame) -> pd.DataFrame:
    """Widen each bar's high and low to contain its open and close.

    A vendor glitch, not a market event: OpenD's 09:30 bar sometimes reports the opening print as
    open, high and low with a close above them (XOM on 2026-09-17: 161.83 / 161.83 / 161.83 / 163.32).
    The data checks still flag such bars in the stored files; loading repairs them so one bad print
    does not throw away a whole session for every symbol.
    """
    if b is None or b.empty:
        return b
    b = b.copy()
    oc = b[["open", "close"]]
    b["high"] = b["high"].where(b["high"] >= oc.max(axis=1), oc.max(axis=1))
    b["low"] = b["low"].where(b["low"] <= oc.min(axis=1), oc.min(axis=1))
    return b


def regular_bars(root, symbol: str, day: date, source: str = "auto") -> pd.DataFrame | None:
    """One symbol's regular-session bars for one day from ``source`` ("bars", "allbars" or "auto"),
    with each bar's high and low widened to contain its open and close (see :func:`bounded`)."""
    if source in ("allbars", "auto"):
        path = allbars_path(root, symbol, day)
        if path.exists():
            b = pd.read_parquet(path)
            regular = session_of(b["ts"].dt.tz_convert(NY)) == "regular"    # recomputed: early closes
            b = b[regular][BAR_COLUMNS].reset_index(drop=True)
            if len(b):
                return bounded(b)
        if source == "allbars":
            return None
    path = store.bars_path(root, symbol, day)
    return bounded(pd.read_parquet(path)) if path.exists() else None


def load_sessions(root, symbols, start: date | None = None, end: date | None = None,
                  skip_errors: bool = True,
                  source: str = "auto") -> tuple[list[tuple[date, dict]], list[tuple[date, str]]]:
    """``([(day, {symbol: bars})...], [(day, reason)...])`` for the sessions stored for any of ``symbols``.

    A session is left out (and listed with the reason) if a symbol has no bars that day, or, with
    ``skip_errors``, if the data checks find an error in any symbol's bars (2026-12-24, for instance,
    when Yahoo has no bars after 12:45 for the NYSE-listed symbols). Trading on the rest of that day
    would make the backtest depend on which symbols happened to be complete.
    """
    symbols = [s.upper() for s in symbols]
    if source not in ("bars", "allbars", "auto"):
        raise ValueError("source must be 'bars', 'allbars' or 'auto'")
    found = []
    for s in symbols:
        if source in ("bars", "auto"):
            found.append(set(store.sessions(root, s)))
        if source in ("allbars", "auto"):
            found.append(set(_allbars_days(root, s)))
    days = sorted(d for d in set().union(*found) if is_trading_day(d)) if found else []
    out, skipped = [], []
    for day in days:
        if (start and day < start) or (end and day > end):
            continue
        bars, reason = {}, None
        for s in symbols:
            b = regular_bars(root, s, day, source)
            if b is None or b.empty:
                reason = f"no bars for {s}"
                break
            errors = [i for i in checks.check_bars(b, s, day) if i.severity == "error"] if skip_errors else []
            if errors:
                reason = f"{s}: {errors[0].kind} ({errors[0].detail})"
                break
            bars[s] = b
        if reason:
            skipped.append((day, reason))
        else:
            out.append((day, bars))
    return out, skipped
