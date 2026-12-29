"""Where collected data lives on disk, and how it is read back.

* Bars: ``<root>/bars/<YYYY-MM-DD>/<SYMBOL>.parquet``, one file per New York session and symbol,
  holding that session's 1-minute bars (``BAR_COLUMNS``). A session downloaded again replaces
  its file instead of adding a copy.
* Option chains: ``<root>/chains/<YYYY-MM-DD>/<SYMBOL>_<HHMM>.parquet``, one file per snapshot,
  with the session date and the snapshot time in New York time (``CHAIN_COLUMNS``).
"""
from __future__ import annotations

import os
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd

BAR_COLUMNS = ["ts", "open", "high", "low", "close", "volume"]

# The columns optlib uses (asof, expiry, T, strike, type, bid, ask, mid, open_interest, spot) keep
# optlib's names, so optlib's cleaning and smile tools accept a snapshot as it is (and so does
# mmsim-quant, which stores chains the same way). Added: snapshot_ts (UTC), T in years from the
# snapshot to expiry at 16:00 New York, last, volume, implied_vol (Yahoo's), contract (OCC symbol),
# last_trade_ts (UTC).
CHAIN_COLUMNS = [
    "snapshot_ts", "asof", "expiry", "T", "strike", "type",
    "bid", "ask", "mid", "last", "volume", "open_interest", "implied_vol",
    "contract", "last_trade_ts", "spot",
]
NY = "America/New_York"


def bars_path(root: str | os.PathLike, symbol: str, day: date) -> Path:
    """The file holding one session of one symbol's bars."""
    return Path(root) / "bars" / day.isoformat() / f"{symbol.upper()}.parquet"


def write_parquet(df: pd.DataFrame, path: str | os.PathLike) -> Path:
    """Write ``df`` to ``path`` atomically: a crash never leaves a half-written file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    os.close(fd)
    try:
        df.to_parquet(tmp, index=False)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def stored_rows(path: str | os.PathLike) -> int:
    """Number of bars in a stored session file (0 if it does not exist)."""
    path = Path(path)
    return len(pd.read_parquet(path, columns=["ts"])) if path.exists() else 0


def sessions(root: str | os.PathLike, symbol: str | None = None) -> list[date]:
    """Session dates stored, oldest first (for one symbol, or for any symbol)."""
    base = Path(root) / "bars"
    if not base.exists():
        return []
    days = []
    for d in sorted(p for p in base.iterdir() if p.is_dir()):
        if symbol is None or (d / f"{symbol.upper()}.parquet").exists():
            days.append(date.fromisoformat(d.name))
    return days


def load_bars(symbol: str, root: str | os.PathLike = "data", start: date | None = None,
              end: date | None = None) -> pd.DataFrame:
    """One symbol's bars for the sessions from ``start`` to ``end`` (both included), oldest first."""
    frames = [pd.read_parquet(bars_path(root, symbol, d)) for d in sessions(root, symbol)
              if (start is None or d >= start) and (end is None or d <= end)]
    if not frames:
        return pd.DataFrame(columns=BAR_COLUMNS)
    return pd.concat(frames, ignore_index=True).sort_values("ts").reset_index(drop=True)[BAR_COLUMNS]


def coverage(root: str | os.PathLike, symbols: list[str] | tuple[str, ...]) -> pd.DataFrame:
    """Bars stored per session (rows) and symbol (columns); 0 where nothing is stored."""
    days = sessions(root)
    table = pd.DataFrame(0, index=[d.isoformat() for d in days], columns=list(symbols))
    for d in days:
        for s in symbols:
            table.loc[d.isoformat(), s] = stored_rows(bars_path(root, s, d))
    return table


# ---------------------------------------------------------------- option chains

def chain_path(root: str | os.PathLike, symbol: str, ts: pd.Timestamp) -> Path:
    """The file for a chain snapshot taken at ``ts`` (stored under its New York date and time)."""
    ny = pd.Timestamp(ts).tz_convert(NY)
    return Path(root) / "chains" / f"{ny:%Y-%m-%d}" / f"{symbol.upper()}_{ny:%H%M}.parquet"


def chain_snapshots(root: str | os.PathLike, symbol: str, day: date | None = None) -> list[Path]:
    """Snapshot files for one symbol, oldest first (one session, or all)."""
    base = Path(root) / "chains"
    pattern = f"{day.isoformat() if day else '*'}/{symbol.upper()}_*.parquet"
    return sorted(base.glob(pattern)) if base.exists() else []


def snapshot_time(path: str | os.PathLike) -> pd.Timestamp:
    """When a snapshot was taken, from its path (to the minute, timezone-aware New York time)."""
    path = Path(path)
    hhmm = path.stem.rsplit("_", 1)[-1]
    return pd.Timestamp(f"{path.parent.name} {hhmm[:2]}:{hhmm[2:]}", tz=NY)


def load_chain(symbol: str, root: str | os.PathLike = "data", at: pd.Timestamp | None = None) -> pd.DataFrame:
    """The latest snapshot taken at or before ``at`` (default: the latest stored)."""
    files = chain_snapshots(root, symbol)
    if at is not None:
        at = pd.Timestamp(at)
        at = at.tz_localize("UTC") if at.tzinfo is None else at
        files = [f for f in files if snapshot_time(f) <= at]
    if not files:
        raise FileNotFoundError(f"no {symbol.upper()} chain snapshot" + (f" at or before {at}" if at else ""))
    return pd.read_parquet(files[-1])[CHAIN_COLUMNS]


def chain_counts(root: str | os.PathLike, symbols: list[str] | tuple[str, ...]) -> pd.DataFrame:
    """Chain snapshots stored per session (rows) and symbol (columns)."""
    base = Path(root) / "chains"
    days = sorted(p.name for p in base.iterdir() if p.is_dir()) if base.exists() else []
    return pd.DataFrame({s: [len(chain_snapshots(root, s, date.fromisoformat(d))) for d in days]
                         for s in symbols}, index=days, dtype="int64")
