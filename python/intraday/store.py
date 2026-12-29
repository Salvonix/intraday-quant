"""Where collected data lives on disk, and how it is read back.

Layout: ``<root>/bars/<YYYY-MM-DD>/<SYMBOL>.parquet``, one file per New York session and symbol,
holding that session's 1-minute bars (columns ``ts`` in UTC, ``open``, ``high``, ``low``, ``close``,
``volume``). A session downloaded again replaces its file instead of adding a copy.
"""
from __future__ import annotations

import os
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd

BAR_COLUMNS = ["ts", "open", "high", "low", "close", "volume"]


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
