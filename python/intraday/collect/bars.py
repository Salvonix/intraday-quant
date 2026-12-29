"""Collect 1-minute bars: one download for every symbol, each complete session stored once.

Yahoo Finance serves the last 7 days of 1-minute bars. Every run downloads that window for all
symbols, splits it by New York session and stores the complete sessions that are missing, or
that this download has more bars for. A skipped or late run therefore costs nothing: the next
run that gets through fills every gap of the past week.

Only ``download`` touches the network. Everything else works on plain DataFrames and is tested
offline.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from intraday import store
from intraday.market_calendar import NY, is_trading_day, session_bounds, session_minutes

SETTLE = timedelta(minutes=30)   # leave Yahoo time to publish a session's last bars
COMPLETE = 0.95                  # a session with fewer bars than this share is flagged as incomplete
PRICES = ["open", "high", "low", "close"]


# ---------------------------------------------------------------- download

def download(symbols: Iterable[str], period: str = "7d", interval: str = "1m", attempts: int = 3,
             sleep: Callable[[float], None] = time.sleep) -> pd.DataFrame:
    """Download bars for every symbol in one request (yfinance), with retries."""
    try:
        import yfinance as yf
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError('yfinance is not installed; run pip install -e ".[collector]"') from exc
    symbols = list(symbols)
    last: Exception | None = None
    for k in range(attempts):
        try:
            raw = yf.download(symbols, period=period, interval=interval, group_by="ticker",
                              auto_adjust=False, prepost=False, threads=True, progress=False)
            if raw is not None and len(raw) > 0:
                return raw
            last = RuntimeError("empty download")
        except Exception as exc:  # network, rate limits, library changes
            last = exc
        if k < attempts - 1:
            sleep(2.0 * 2 ** k)
    raise RuntimeError(f"failed to download {len(symbols)} symbols after {attempts} attempts: {last}")


# ---------------------------------------------------------------- conversion

def split_download(raw: pd.DataFrame, symbols: Iterable[str]) -> dict[str, pd.DataFrame]:
    """Turn a yfinance download (one or many symbols) into one bar frame per symbol.

    Handles both column layouts yfinance produces, (symbol, field) and (field, symbol), and a
    single-symbol download with plain columns. A symbol missing from the download is skipped.
    """
    symbols = [s.upper() for s in symbols]
    idx = pd.DatetimeIndex(raw.index)
    idx = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
    out = {}
    for sym in symbols:
        cols = raw.columns
        if isinstance(cols, pd.MultiIndex):
            level = next((lv for lv in range(cols.nlevels) if sym in cols.get_level_values(lv)), None)
            if level is None:
                continue
            part = raw.xs(sym, axis=1, level=level)
        elif len(symbols) == 1:
            part = raw
        else:
            continue
        fields = {str(c).lower(): c for c in part.columns}
        if not all(f in fields for f in PRICES + ["volume"]):
            continue
        df = pd.DataFrame({"ts": idx})
        for f in PRICES:
            df[f] = pd.to_numeric(part[fields[f]].to_numpy(), errors="coerce")
        df["volume"] = pd.to_numeric(part[fields["volume"]].to_numpy(), errors="coerce")
        out[sym] = df
    return out


@dataclass
class Checked:
    bars: pd.DataFrame
    dropped: int


def clean(bars: pd.DataFrame) -> Checked:
    """Drop bars with a missing or non-positive price, high below low, or a repeated time."""
    px = bars[PRICES]
    bad = (px.isna().any(axis=1) | (px <= 0).any(axis=1) | (bars["high"] < bars["low"])
           | bars["ts"].duplicated(keep="last"))
    out = bars[~bad].copy()
    out["volume"] = out["volume"].fillna(0).astype("int64")
    out = out.sort_values("ts").reset_index(drop=True)[store.BAR_COLUMNS]
    return Checked(out, int(bad.sum()))


def complete_sessions(bars: pd.DataFrame, now: pd.Timestamp) -> dict[date, pd.DataFrame]:
    """Split bars by New York session, keeping sessions that ended at least SETTLE before ``now``.

    Bars outside regular hours are dropped.
    """
    now_ny = pd.Timestamp(now).tz_convert(NY)
    ts_ny = pd.to_datetime(bars["ts"], utc=True).dt.tz_convert(NY)
    out: dict[date, pd.DataFrame] = {}
    for day in sorted(set(ts_ny.dt.date)):
        if not is_trading_day(day):
            continue
        start, end = session_bounds(day)
        if now_ny < pd.Timestamp(end) + SETTLE:
            continue
        inside = ((ts_ny >= pd.Timestamp(start)) & (ts_ny < pd.Timestamp(end))).to_numpy()
        if inside.any():
            out[day] = bars[inside].reset_index(drop=True)
    return out


# ---------------------------------------------------------------- storing

def store_sessions(per_symbol: dict[str, pd.DataFrame], root, now: pd.Timestamp) -> list[str]:
    """Store every complete session that is missing or improved; one log line per change.

    Sessions already stored with at least as many bars are counted, not logged one by one.
    """
    lines, unchanged = [], 0
    for sym, raw in sorted(per_symbol.items()):
        checked = clean(raw)
        for day, bars in complete_sessions(checked.bars, now).items():
            path = store.bars_path(root, sym, day)
            have = store.stored_rows(path)
            if have >= len(bars):
                unchanged += 1
                continue
            store.write_parquet(bars, path)
            expected = session_minutes(day)
            flag = "" if len(bars) >= COMPLETE * expected else "  WARNING: incomplete session"
            lines.append(f"{sym} {day}: {len(bars)}/{expected} bars stored"
                         + (f" (replaced {have})" if have else "") + flag)
        if checked.dropped:
            lines.append(f"{sym}: dropped {checked.dropped} broken bars")
    lines.append(f"{unchanged} session(s) already stored")
    return lines


def collect(symbols: Iterable[str], root, now: pd.Timestamp | None = None,
            fetch: Callable[[list[str]], pd.DataFrame] | None = None) -> tuple[list[str], list[str]]:
    """Download and store. Returns the log lines and the symbols that came back empty."""
    symbols = [s.upper() for s in symbols]
    now = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    raw = (fetch or download)(symbols)
    per_symbol = split_download(raw, symbols)
    empty = [s for s in symbols if s not in per_symbol or clean(per_symbol[s]).bars.empty]
    return store_sessions({s: b for s, b in per_symbol.items() if s not in empty}, root, now), empty
