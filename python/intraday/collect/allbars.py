"""1-minute bars of every US session (night, pre-market, regular, after-hours) from moomoo OpenD.

Yahoo has only the regular session; OpenD's history (``request_history_kline`` with ``Session.ALL``)
has all of them, about two months back at least. Files: ``allbars/<YYYY-MM-DD>/<SYMBOL>.parquet``,
one per **New York calendar day** (00:00-23:59), with the store's bar columns plus ``session``:

* ``overnight`` 20:00-04:00 (it crosses midnight: a night is the evening of one file and the early
  hours of the next; ``load_allbars`` joins days back together),
* ``pre`` 04:00-09:30, ``regular`` 09:30-16:00, ``post`` 16:00-20:00.

``ts`` is the **start** of the minute in UTC, as everywhere in this project (OpenD stamps a K-line with
its end; ``to_bars`` converts). A day is stored once it is over in New York; a stored day is replaced
only when a new download has more bars, so the collector can run any number of times.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from intraday import store
from intraday.market_calendar import early_closes, session_close
from intraday.store import BAR_COLUMNS, NY

ALLBAR_COLUMNS = BAR_COLUMNS + ["session"]
SESSIONS = ("overnight", "pre", "regular", "post")


def allbars_path(root, symbol: str, day: date):
    return Path(root) / "allbars" / day.isoformat() / f"{symbol.upper()}.parquet"


def session_of(ts_ny: pd.Series) -> np.ndarray:
    """The session of each bar, from the New York time of its start.

    The regular session ends at the NYSE close of that day (13:00 on an early-close day, such as the
    day after Thanksgiving or Christmas Eve); after-hours follow until 20:00.
    """
    m = (ts_ny.dt.hour * 60 + ts_ny.dt.minute).to_numpy()
    days = ts_ny.dt.date.to_numpy()
    close = np.full(len(m), 16 * 60)
    for d in set(days):
        if d in early_closes(d.year):
            t = session_close(d)
            close[days == d] = t.hour * 60 + t.minute
    return np.select([(m >= 20 * 60) | (m < 4 * 60), m < 9 * 60 + 30, m < close],
                     ["overnight", "pre", "regular"], "post")


def to_bars(k: pd.DataFrame) -> pd.DataFrame:
    """OpenD K-lines (``time_key``: New York time of the minute's end) to the store's format."""
    if k is None or k.empty:
        return pd.DataFrame(columns=ALLBAR_COLUMNS)
    start = pd.to_datetime(k["time_key"]).dt.tz_localize(NY) - pd.Timedelta(minutes=1)
    out = pd.DataFrame({"ts": start.dt.tz_convert("UTC"), "open": k["open"].astype(float),
                        "high": k["high"].astype(float), "low": k["low"].astype(float),
                        "close": k["close"].astype(float), "volume": k["volume"].astype("int64")})
    out["session"] = session_of(start)
    return out.drop_duplicates("ts").sort_values("ts").reset_index(drop=True)


def complete_days(bars: pd.DataFrame, now: pd.Timestamp) -> dict[date, pd.DataFrame]:
    """Split bars by New York calendar day, keeping only days that are over at ``now``."""
    if bars.empty:
        return {}
    day = bars["ts"].dt.tz_convert(NY).dt.date
    today = pd.Timestamp(now).tz_convert(NY).date()
    return {d: g.reset_index(drop=True) for d, g in bars.groupby(day) if d < today}


def store_days(symbol: str, days: dict[date, pd.DataFrame], root) -> list[str]:
    """Write each day unless the stored file already has at least as many bars; returns log lines."""
    lines = []
    for d, g in sorted(days.items()):
        path = allbars_path(root, symbol, d)
        have = store.stored_rows(path)
        if have >= len(g):
            continue
        store.write_parquet(g[ALLBAR_COLUMNS], path)
        counts = g["session"].value_counts()
        per = " ".join(f"{s}={int(counts.get(s, 0))}" for s in SESSIONS)
        lines.append(f"{symbol} {d}: {len(g)} bars ({per})" + (f", replaced {have}" if have else ""))
    return lines


def opend_fetch(host: str = "127.0.0.1", port: int = 11111) -> tuple[Callable, Callable]:
    """``(fetch(symbol, start, end) -> K-lines, close())`` through OpenD; raises if it is not running."""
    from intraday.live.feed import opend_listening

    if not opend_listening(host, port):
        raise RuntimeError(f"OpenD is not running on {host}:{port}")
    import moomoo as mm

    ctx = mm.OpenQuoteContext(host=host, port=port)

    def fetch(symbol: str, start: date, end: date) -> pd.DataFrame:
        frames, key = [], None
        for _ in range(500):
            ret, data, key = ctx.request_history_kline(f"US.{symbol}", start=str(start), end=str(end),
                                                       ktype=mm.KLType.K_1M, autype=mm.AuType.NONE,
                                                       max_count=1000, page_req_key=key,
                                                       session=mm.Session.ALL)
            if ret != mm.RET_OK:
                raise RuntimeError(f"{symbol}: {data}")
            frames.append(data)
            if key is None:
                break
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()

    return fetch, ctx.close


def collect(symbols, root, days: int = 5, now: pd.Timestamp | None = None,
            fetch: Callable | None = None, echo: Callable[[str], None] | None = None
            ) -> tuple[list[str], list[str]]:
    """Download the last ``days`` New York days for each symbol and store the complete ones.

    Returns ``(log lines, symbols that failed)``. ``days=60`` or more for the first backfill: about
    30 seconds a symbol, as OpenD serves 1,000 bars a request. ``echo`` (e.g. ``print``) shows each
    line as it happens.
    """
    import time as _time

    def say(line: str) -> None:
        lines.append(line)
        if echo:
            echo(line)

    now = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    close = None
    if fetch is None:
        fetch, close = opend_fetch()
    end = now.tz_convert(NY).date()
    start = end - timedelta(days=days)
    lines, failed = [], []
    try:
        for i, s in enumerate(symbols, 1):
            t0 = _time.monotonic()
            if echo:
                echo(f"[{i}/{len(symbols)}] {s}: downloading {start} to {end} ...")
            try:
                b = to_bars(fetch(s, start, end))
            except Exception as exc:  # one symbol's failure must not stop the others
                failed.append(s)
                say(f"{s}: FAILED: {exc}")
                continue
            # the first day of the window can be cut (a K-line ending at 00:00 belongs to the day before)
            done = {d: g for d, g in complete_days(b, now).items() if d >= start}
            new = store_days(s, done, root)
            for line in new:
                say(line)
            say(f"{s}: {len(new)} day(s) stored, {len(b)} bars downloaded in {_time.monotonic() - t0:.0f} s"
                if new else f"{s}: up to date")
    finally:
        if close:
            close()
    return lines, failed


def load_allbars(symbol: str, root, start: date | None = None, end: date | None = None) -> pd.DataFrame:
    """One symbol's all-session bars from ``start`` to ``end`` (New York days, both included)."""
    base = Path(root) / "allbars"
    if not base.exists():
        return pd.DataFrame(columns=ALLBAR_COLUMNS)
    frames = []
    for d in sorted(p.name for p in base.iterdir() if p.is_dir()):
        day = date.fromisoformat(d)
        path = allbars_path(root, symbol, day)
        if path.exists() and (start is None or day >= start) and (end is None or day <= end):
            frames.append(pd.read_parquet(path))
    if not frames:
        return pd.DataFrame(columns=ALLBAR_COLUMNS)
    out = pd.concat(frames, ignore_index=True).sort_values("ts").reset_index(drop=True)
    out["session"] = session_of(out["ts"].dt.tz_convert(NY))   # files stored before a labelling fix
    return out


def coverage(root, symbols) -> pd.DataFrame:
    """Bars stored per New York day and symbol (1,440 would be every minute of the day)."""
    base = Path(root) / "allbars"
    if not base.exists():
        return pd.DataFrame()
    rows = {}
    for d in sorted(p for p in base.iterdir() if p.is_dir()):
        rows[d.name] = {s: store.stored_rows(d / f"{s}.parquet") for s in symbols}
    return pd.DataFrame.from_dict(rows, orient="index")
