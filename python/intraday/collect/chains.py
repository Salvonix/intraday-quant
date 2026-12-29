"""Collect option chain snapshots during the New York session.

A chain is a snapshot: a missed one cannot be downloaded later. So the scheduled workflow fires
often and this module decides what is worth doing: nothing outside the session (with 15 minutes'
grace after the close, while SPY and QQQ options still trade), and at most one snapshot per symbol
every ``MIN_GAP``, so late or bunched runs do not pile up copies.

To keep the data branch small, only what the options signals need is kept: expiries up to
``MAX_DAYS`` ahead and strikes within ``MONEYNESS`` of spot.

Only ``fetch`` touches the network; the conversion and checks are tested offline.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from datetime import timedelta

import numpy as np
import pandas as pd

from intraday import store
from intraday.market_calendar import NY, is_trading_day, session_bounds

GRACE = timedelta(minutes=15)      # SPY and QQQ options trade until 16:15 New York time
MIN_GAP = timedelta(minutes=25)    # aim: one snapshot every 30 minutes despite late runs
MAX_DAYS = 21
MONEYNESS = 0.08
MIN_ROWS = 50
SECONDS_PER_YEAR = 365.0 * 24 * 3600


class ChainError(RuntimeError):
    """A download that is unusable as a whole."""


# ---------------------------------------------------------------- when

def market_open(now: pd.Timestamp) -> bool:
    """Whether today's session (plus the grace period) is under way."""
    ny = pd.Timestamp(now).tz_convert(NY)
    day = ny.date()
    if not is_trading_day(day):
        return False
    start, end = session_bounds(day)
    return pd.Timestamp(start) <= ny <= pd.Timestamp(end) + GRACE


def due(root, symbol: str, now: pd.Timestamp) -> bool:
    """Whether the last snapshot of today is at least MIN_GAP old (or there is none)."""
    today = pd.Timestamp(now).tz_convert(NY).date()
    files = store.chain_snapshots(root, symbol, today)
    return not files or pd.Timestamp(now) - store.snapshot_time(files[-1]) >= MIN_GAP


# ---------------------------------------------------------------- conversion

def expiry_close(expiry) -> pd.Timestamp:
    """The expiry date at 16:00 New York time, in UTC (handles daylight saving)."""
    day = pd.Timestamp(expiry).normalize().tz_localize(None)
    return (day + pd.Timedelta(hours=16)).tz_localize(NY).tz_convert("UTC")


def side_frame(raw: pd.DataFrame, side: str, expiry, snapshot_ts: pd.Timestamp, spot: float) -> pd.DataFrame:
    """Convert one side (calls "C" or puts "P") of a yfinance ``option_chain`` to CHAIN_COLUMNS."""
    snapshot_ts = pd.Timestamp(snapshot_ts).tz_convert("UTC")
    def num(col):
        return pd.to_numeric(raw[col], errors="coerce").astype(float)
    bid, ask = num("bid"), num("ask")
    return pd.DataFrame({
        "snapshot_ts": snapshot_ts,
        "asof": snapshot_ts.tz_localize(None).normalize(),
        "expiry": pd.Timestamp(expiry).normalize().tz_localize(None),
        "T": (expiry_close(expiry) - snapshot_ts).total_seconds() / SECONDS_PER_YEAR,
        "strike": num("strike"),
        "type": side,
        "bid": bid,
        "ask": ask,
        "mid": (bid + ask) / 2.0,
        "last": num("lastPrice"),
        "volume": num("volume").fillna(0).astype("int64"),
        "open_interest": num("openInterest").fillna(0).astype("int64"),
        "implied_vol": num("impliedVolatility"),
        "contract": raw["contractSymbol"].astype(str),
        "last_trade_ts": pd.to_datetime(raw["lastTradeDate"], errors="coerce", utc=True),
        "spot": float(spot),
    })[store.CHAIN_COLUMNS]


def expiries_to_keep(expiries: Iterable[str], now: pd.Timestamp, max_days: int = MAX_DAYS) -> list[str]:
    """Expiries not yet expired and at most ``max_days`` calendar days ahead."""
    now = pd.Timestamp(now).tz_convert("UTC")
    today = now.tz_convert(NY).normalize().tz_localize(None)
    return [e for e in expiries
            if expiry_close(e) > now and (pd.Timestamp(e) - today).days <= max_days]


def clean(chain: pd.DataFrame, moneyness: float = MONEYNESS, min_rows: int = MIN_ROWS) -> pd.DataFrame:
    """Keep strikes near the money and drop broken quotes; reject an unusable chain.

    Dropped rows: strike outside spot x (1 +/- moneyness), missing or negative bid/ask, both zero,
    crossed (bid > ask > 0), expired, or a repeated contract. The chain is rejected (ChainError)
    when too few rows remain, a side is missing, the spot is unusable, or no contract traded on
    the snapshot's own New York day (a holiday or pre-open download of the last session's quotes).
    """
    spot = chain["spot"].iloc[0] if len(chain) else np.nan
    if not (np.isfinite(spot) and spot > 0):
        raise ChainError("no usable spot price")
    bid, ask = chain["bid"], chain["ask"]
    keep = (
        (chain["strike"] - spot).abs().le(moneyness * spot)
        & bid.notna() & ask.notna() & (bid >= 0) & (ask >= 0) & ~((bid == 0) & (ask == 0))
        & ~((ask > 0) & (bid > ask)) & (chain["T"] > 0)
        & ~chain.duplicated(["expiry", "strike", "type"], keep="last")
    )
    out = chain[keep].copy()
    out["mid"] = (out["bid"] + out["ask"]) / 2.0
    out = out.sort_values(["expiry", "type", "strike"]).reset_index(drop=True)
    if len(out) < min_rows:
        raise ChainError(f"only {len(out)} usable quotes (need {min_rows})")
    if set(out["type"]) != {"C", "P"}:
        raise ChainError(f"chain has sides {sorted(set(out['type']))}, expected both C and P")
    snap_day = pd.Timestamp(out["snapshot_ts"].iloc[0]).tz_convert(NY).date()
    newest = out["last_trade_ts"].max()
    if pd.isna(newest) or newest.tz_convert(NY).date() != snap_day:
        raise ChainError(f"stale chain: newest trade {newest}, snapshot taken on {snap_day}")
    return out


# ---------------------------------------------------------------- download

def spot_from_quote(quote: dict | None, symbol: str = "") -> float:
    """The stock's last price from the quote that comes with an option chain download."""
    value = (quote or {}).get("regularMarketPrice")
    if value is not None and float(value) > 0:
        return float(value)
    raise ChainError(f"{symbol} option chain came without a stock price")


def fetch(symbol: str, now: pd.Timestamp, max_days: int = MAX_DAYS, attempts: int = 3,
          sleep: Callable[[float], None] = time.sleep) -> pd.DataFrame:
    """Download the calls and puts of every expiry kept (yfinance), with retries."""
    try:
        import yfinance as yf
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError('yfinance is not installed; run pip install -e ".[collector]"') from exc

    def retry(fn, what):
        last = None
        for k in range(attempts):
            try:
                return fn()
            except Exception as exc:  # network, rate limits, library changes
                last = exc
                if k < attempts - 1:
                    sleep(2.0 * 2 ** k)
        raise RuntimeError(f"failed to download {what} after {attempts} attempts: {last}")

    tk = yf.Ticker(symbol)
    expiries = expiries_to_keep(retry(lambda: list(tk.options), f"{symbol} expiries"), now, max_days)
    chains = [(e, retry(lambda e=e: tk.option_chain(e), f"{symbol} chain {e}")) for e in expiries]
    # The stock's price comes with each chain download (its "underlying" quote), so it is taken at the
    # same moment as the options; Ticker.fast_info is deprecated in yfinance 1.9.
    spot = spot_from_quote(chains[0][1].underlying if chains else None, symbol)
    frames = []
    for e, oc in chains:
        for side, raw in (("C", oc.calls), ("P", oc.puts)):
            if raw is not None and len(raw) > 0:
                frames.append(side_frame(raw, side, e, now, spot))
    if not frames:
        raise ChainError(f"{symbol} option chain came back empty")
    return pd.concat(frames, ignore_index=True)


# ---------------------------------------------------------------- collecting

def collect(symbols: Iterable[str], root, now: pd.Timestamp | None = None, force: bool = False,
            max_days: int = MAX_DAYS, moneyness: float = MONEYNESS,
            fetch_fn: Callable[..., pd.DataFrame] | None = None) -> tuple[list[str], list[str]]:
    """Take one snapshot per symbol if the market is open and one is due.

    Returns the log lines and the symbols that failed. ``force`` skips the open and due checks
    (for a manual test), never the stale-chain check.
    """
    now = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    if not force and not market_open(now):
        return ["chains: market closed, nothing to do"], []
    lines, failed = [], []
    for sym in (s.upper() for s in symbols):
        if not force and not due(root, sym, now):
            lines.append(f"{sym} chain: last snapshot under {int(MIN_GAP.total_seconds() // 60)} minutes old")
            continue
        try:
            raw = (fetch_fn or fetch)(sym, now, max_days)
            chain = clean(raw, moneyness)
        except RuntimeError as exc:   # includes ChainError
            failed.append(sym)
            lines.append(f"{sym} chain: FAILED: {exc}")
            continue
        path = store.write_parquet(chain, store.chain_path(root, sym, now))
        lines.append(f"{sym} chain: {len(chain)} quotes, {chain['expiry'].nunique()} expiries, "
                     f"spot {chain['spot'].iloc[0]:.2f} -> {path}")
    return lines, failed
