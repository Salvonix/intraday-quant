"""1-minute bars during the session: from moomoo OpenD, or replayed from the store.

A feed returns, for a time ``now``, the session's **completed** bars per symbol in the store's format
(``ts`` = the start of the minute in UTC, open, high, low, close, volume), plus the latest price.
"""
from __future__ import annotations

import socket

import pandas as pd

from intraday.market_calendar import NY
from intraday.store import BAR_COLUMNS


def kline_to_bars(k: pd.DataFrame, now: pd.Timestamp, label: str = "auto") -> pd.DataFrame:
    """moomoo K-lines (``time_key`` in New York time) to completed bars stamped with their start.

    moomoo labels a 1-minute K-line with the time it **ends** (the 09:30-09:31 bar is "09:31:00");
    ``label="auto"`` checks that against the session's first bar: a bar at 09:30 means start labels.
    Bars that have not ended by ``now`` (the one still forming) are dropped.
    """
    if k is None or k.empty:
        return pd.DataFrame(columns=BAR_COLUMNS)
    t = pd.to_datetime(k["time_key"]).dt.tz_localize(NY)
    if label == "auto":
        first = t.min()
        label = "start" if (first.hour, first.minute) == (9, 30) else "end"
    start = t - pd.Timedelta(minutes=1) if label == "end" else t
    bars = pd.DataFrame({"ts": start.dt.tz_convert("UTC"), "open": k["open"].astype(float),
                         "high": k["high"].astype(float), "low": k["low"].astype(float),
                         "close": k["close"].astype(float), "volume": k["volume"].astype("int64")})
    day = pd.Timestamp(now).tz_convert(NY).date()
    minute = start.dt.hour * 60 + start.dt.minute
    rth = (start.dt.date == day) & (minute >= 9 * 60 + 30) & (minute < 16 * 60)
    done = bars["ts"] + pd.Timedelta(minutes=1) <= pd.Timestamp(now)
    return bars[rth.to_numpy() & done.to_numpy()].sort_values("ts").reset_index(drop=True)


def opend_listening(host: str, port: int, timeout: float = 2.0) -> bool:
    """Whether something accepts connections on OpenD's port. The moomoo SDK retries a refused
    connection forever, so check first and fail with a clear message instead."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class MoomooFeed:
    """Subscribes to 1-minute K-lines for the symbols and reads the latest ones on demand."""

    def __init__(self, symbols, host: str = "127.0.0.1", port: int = 11111):
        import moomoo as mm

        self.mm = mm
        self.symbols = list(symbols)
        self.ctx = mm.OpenQuoteContext(host=host, port=port)
        codes = [f"US.{s}" for s in self.symbols]
        ret, err = self.ctx.subscribe(codes, [mm.SubType.K_1M, mm.SubType.QUOTE], subscribe_push=False)
        if ret != mm.RET_OK:
            raise RuntimeError(f"subscribe: {err}")
        self._last: dict[str, float] = {}

    def bars(self, now: pd.Timestamp) -> dict[str, pd.DataFrame]:
        out = {}
        for s in self.symbols:
            ret, k = self.ctx.get_cur_kline(f"US.{s}", 400, self.mm.KLType.K_1M, self.mm.AuType.NONE)
            if ret != self.mm.RET_OK:
                raise RuntimeError(f"get_cur_kline {s}: {k}")
            b = kline_to_bars(k, now)
            out[s] = b
            if len(b):
                self._last[s] = float(b["close"].iloc[-1])
        return out

    def last_price(self, symbol: str) -> float:
        ret, q = self.ctx.get_stock_quote([f"US.{symbol}"])
        if ret == self.mm.RET_OK and not q.empty and float(q["last_price"].iloc[0]) > 0:
            self._last[symbol] = float(q["last_price"].iloc[0])
        return self._last[symbol]

    def close(self) -> None:
        self.ctx.close()


class ReplayFeed:
    """Replays stored sessions as if live: at ``now`` only the bars completed by then are visible.

    ``last_price`` is the open of the bar starting at ``now`` (what a market order sent then would
    get), or the last close once the session is over. Used by the tests and by
    ``python -m intraday.live --replay`` to rehearse a day.
    """

    def __init__(self, bars: dict[str, pd.DataFrame]):
        self.full = {s: b.sort_values("ts").reset_index(drop=True) for s, b in bars.items()}
        self.symbols = list(self.full)
        self.now = None

    def bars(self, now: pd.Timestamp) -> dict[str, pd.DataFrame]:
        self.now = pd.Timestamp(now)
        return {s: b[b["ts"] + pd.Timedelta(minutes=1) <= self.now].reset_index(drop=True)
                for s, b in self.full.items()}

    def last_price(self, symbol: str) -> float:
        b = self.full[symbol]
        after = b[b["ts"] >= self.now]
        return float(after["open"].iloc[0]) if len(after) else float(b["close"].iloc[-1])

    def low_high_since(self, symbol: str, start: pd.Timestamp, end: pd.Timestamp) -> tuple[float, float]:
        b = self.full[symbol]
        w = b[(b["ts"] >= start) & (b["ts"] < end)]
        return (float(w["low"].min()), float(w["high"].max())) if len(w) else (float("nan"), float("nan"))

    def close(self) -> None:
        pass
