"""The event loop: one New York session at a time, one minute at a time.

A strategy is a function ``strategy(day, bars, history) -> wishes``:

* ``bars``: this session's 1-minute bars per symbol (columns ts, open, high, low, close, volume);
* ``history``: earlier sessions per symbol, oldest first (for relative volume, ATR, gaps);
* ``wishes``: per symbol, a DataFrame on the same rows as its bars with a column ``target`` (+1 long,
  -1 short, 0 flat) and optionally ``stop`` (the stop price for a position opened on that row).

The row of the bar stamped t may use bars up to and including t (the signals in intraday.signals
are built that way), because the engine acts on it only at the **open of the next bar**. Whatever a
strategy computes, it cannot trade on a price it has not seen.

Each minute, in this order:

1. orders decided at the previous minute are filled at this bar's open, plus slippage, plus commission;
2. a working stop is filled if this bar reaches it: at the stop, or at the open if the bar opens
   beyond it (a gap); the symbol is then done for the day;
3. positions are marked at this bar's close; if the day's loss reaches the risk manager's limit,
   everything is closed at the next open and nothing more is traded that day;
4. the strategy's wish at this minute becomes an order for the next open: an entry sized by the risk
   manager (from flat only, at most max_entries_per_symbol a day, not after no_entry_after), or an
   exit when the wish turns flat or reverses. Positions are never resized while open.

At the session's last bar everything still open is closed at that bar's close (a market-on-close
order), so the strategy never holds overnight.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from intraday.backtest.costs import CostModel, moomoo_basic
from intraday.backtest.risk import RiskManager
from intraday.market_calendar import NY

TRADE_COLUMNS = ["ts", "symbol", "side", "qty", "price", "commission", "reason", "stop"]
ROUND_TRIP_COLUMNS = ["symbol", "direction", "entry_ts", "exit_ts", "qty", "entry_price", "exit_price",
                      "commission", "pnl", "return", "exit_reason", "stop"]


@dataclass
class Result:
    """What a backtest produces. ``equity`` is marked at every bar's close."""
    trades: pd.DataFrame                  # every fill
    round_trips: pd.DataFrame             # entry to exit, net of commission
    equity: pd.Series                     # USD, indexed by bar time
    daily: pd.DataFrame                   # per session: start and end equity, P&L, return, trades
    skipped: list = field(default_factory=list)   # sessions not traded, with the reason


@dataclass
class _Open:
    direction: int
    qty: int
    entry_ts: pd.Timestamp
    entry_price: float
    commission: float
    stop: float


class _Session:
    """State for one session; the loop below drives it."""

    def __init__(self, cash: float, costs: CostModel, risk: RiskManager):
        self.cash = cash
        self.costs, self.risk = costs, risk
        self.pos: dict[str, int] = {}
        self.open: dict[str, _Open] = {}
        self.last: dict[str, float] = {}
        self.entries: dict[str, int] = {}
        self.done: set[str] = set()           # stopped out: no more trades today
        self.pending: dict[str, tuple] = {}   # symbol -> ("enter", shares, stop) or ("exit", reason)
        self.halted = False
        self.trades: list[dict] = []
        self.trips: list[dict] = []

    def equity(self) -> float:
        return self.cash + sum(q * self.last[s] for s, q in self.pos.items() if q)

    def gross(self) -> float:
        return sum(abs(q) * self.last[s] for s, q in self.pos.items() if q)

    def _fill(self, ts, symbol: str, qty: int, raw_price: float, reason: str,
              slip: bool = True, stop: float = math.nan) -> tuple[float, float]:
        side = 1 if qty > 0 else -1
        price = self.costs.fill_price(raw_price, side) if slip else raw_price
        fee = self.costs.commission(price, qty)
        self.cash -= qty * price + fee
        self.pos[symbol] = self.pos.get(symbol, 0) + qty
        self.trades.append(dict(ts=ts, symbol=symbol, side=side, qty=abs(qty), price=price,
                                commission=fee, reason=reason, stop=stop))
        return price, fee

    def enter(self, ts, symbol: str, shares: int, raw_price: float, stop: float) -> None:
        price, fee = self._fill(ts, symbol, shares, raw_price, "entry", stop=stop)
        self.open[symbol] = _Open(int(np.sign(shares)), abs(shares), ts, price, fee, stop)
        self.entries[symbol] = self.entries.get(symbol, 0) + 1

    def exit(self, ts, symbol: str, raw_price: float, reason: str) -> None:
        o = self.open.pop(symbol)
        price, fee = self._fill(ts, symbol, -o.direction * o.qty, raw_price, reason)
        commission = o.commission + fee
        pnl = o.direction * o.qty * (price - o.entry_price) - commission
        self.trips.append(dict(symbol=symbol, direction=o.direction, entry_ts=o.entry_ts, exit_ts=ts,
                               qty=o.qty, entry_price=o.entry_price, exit_price=price, commission=commission,
                               pnl=pnl, **{"return": pnl / (o.qty * o.entry_price)}, exit_reason=reason,
                               stop=o.stop))


def _minute_grid(bars: dict[str, pd.DataFrame]) -> tuple[pd.DatetimeIndex, dict[str, dict]]:
    """Every bar time of any symbol (sorted), and per symbol a map from bar time to row."""
    keys = {s: pd.DatetimeIndex(pd.to_datetime(b["ts"], utc=True)).as_unit("ns").asi8
            for s, b in bars.items()}
    rows = {s: dict(zip(k.tolist(), range(len(k)), strict=True)) for s, k in keys.items()}
    grid = np.unique(np.concatenate(list(keys.values()))) if keys else np.array([], dtype="int64")
    return pd.to_datetime(grid, utc=True, unit="ns"), rows


def decide(wishes: dict, open_dirs: dict, done: set, entries: dict, last: dict, equity: float,
           gross: float, risk: RiskManager, late: bool) -> dict:
    """Orders for the next open from the strategy's wishes at this minute; shared with intraday.live.

    ``wishes``: symbol -> (target, stop) at this minute; ``open_dirs``: symbol -> direction of the open
    position; ``done``: symbols stopped out today; ``entries``: entries made today per symbol;
    ``last``: last price per symbol; ``gross``: USD in open positions. Returns symbol ->
    ("enter", signed shares, stop) or ("exit", "signal"). Open positions are never resized.
    """
    orders = {}
    committed = gross                 # USD in positions, plus entries ordered this minute
    for s, (target, stop) in wishes.items():
        if s in done:
            continue
        if s in open_dirs:
            if target != open_dirs[s]:
                orders[s] = ("exit", "signal")
        elif target != 0 and not late and entries.get(s, 0) < risk.max_entries_per_symbol:
            shares = risk.shares(target, last[s], stop, equity, committed)
            if shares:
                orders[s] = ("enter", shares, stop)
                committed += abs(shares) * last[s]
    return orders


def run_session(day: date, bars: dict[str, pd.DataFrame], wishes: dict[str, pd.DataFrame], cash: float,
                costs: CostModel, risk: RiskManager) -> tuple[_Session, pd.Series]:
    """Trade one session; returns its state (trades, round trips, final cash) and the equity curve."""
    st = _Session(cash, costs, risk)
    grid, rows = _minute_grid(bars)
    start_equity = cash
    curve = []
    # numpy views once per session: row access through pandas in the minute loop is the slow part
    ohlc = {s: b[["open", "high", "low", "close"]].to_numpy(float) for s, b in bars.items()}
    want = {}
    for s, w in wishes.items():
        if s in bars:
            t = np.sign(np.nan_to_num(w["target"].to_numpy(float)))
            st_ = w["stop"].to_numpy(float) if "stop" in w else np.full(len(w), np.nan)
            want[s] = (t.astype(int), st_)
    for k, ts in enumerate(grid):
        key = ts.value
        last_bar = k == len(grid) - 1
        here = [s for s in bars if key in rows[s]]
        for s in here:
            o, h, lo, c = ohlc[s][rows[s][key]]
            # 1. orders from the previous minute, at this open
            order = st.pending.pop(s, None)
            if order is not None:
                st.last[s] = o
                if order[0] == "enter" and s not in st.open:
                    st.enter(ts, s, order[1], o, order[2])
                elif order[0] == "exit" and s in st.open:
                    st.exit(ts, s, o, order[1])
            # 2. a working stop
            pos = st.open.get(s)
            if pos is not None and math.isfinite(pos.stop):
                hit = lo <= pos.stop if pos.direction > 0 else h >= pos.stop
                if hit:
                    gap = o < pos.stop if pos.direction > 0 else o > pos.stop
                    st.exit(ts, s, o if gap else pos.stop, "stop")
                    st.done.add(s)
            st.last[s] = c
        # 3. mark, and the daily loss limit
        equity = st.equity()
        if not st.halted and equity <= start_equity * (1.0 - risk.max_daily_loss):
            st.halted = True
            for s in list(st.open):
                st.pending[s] = ("exit", "daily loss")
        if last_bar:
            for s in list(st.open):
                st.exit(ts, s, st.last[s], "close")
            st.pending.clear()
            curve.append((ts, st.equity()))
            break
        curve.append((ts, equity))
        # 4. the strategy's wishes at this minute, as orders for the next open
        if st.halted:
            continue
        late = ts.tz_convert(NY).time() >= risk.no_entry_after
        now = {s: (int(want[s][0][rows[s][key]]), float(want[s][1][rows[s][key]]))
               for s in here if s in want}
        st.pending.update(decide(now, {s: o.direction for s, o in st.open.items()}, st.done, st.entries,
                                 st.last, equity, st.gross(), risk, late))
    return st, pd.Series(dict(curve), dtype=float)


def run(sessions, strategy, risk: RiskManager | None = None, costs: CostModel | None = None,
        history_days: int = 20) -> Result:
    """Backtest ``strategy`` over ``sessions``: (day, {symbol: bars}) pairs, oldest first.

    Equity carries from one session to the next, starting from ``risk.capital``. The strategy sees
    at most ``history_days`` earlier sessions per symbol.
    """
    risk = risk or RiskManager()
    costs = costs or moomoo_basic()
    cash = risk.capital
    history: dict[str, list[pd.DataFrame]] = {}
    trades, trips, curves, daily, skipped = [], [], [], [], []
    for day, bars in sessions:
        bars = {s: b.sort_values("ts").reset_index(drop=True) for s, b in bars.items() if len(b)}
        if not bars:
            skipped.append((day, "no bars"))
            continue
        hist = {s: history.get(s, [])[-history_days:] for s in bars}
        wishes = strategy(day, bars, hist)
        start = cash
        st, curve = run_session(day, bars, wishes, cash, costs, risk)
        cash = st.cash
        trades += st.trades
        trips += st.trips
        curves.append(curve)
        daily.append(dict(day=day, start=start, end=cash, pnl=cash - start, ret=cash / start - 1.0,
                          trades=len(st.trips), halted=st.halted))
        for s, b in bars.items():
            history.setdefault(s, []).append(b)
    return Result(
        trades=pd.DataFrame(trades, columns=TRADE_COLUMNS),
        round_trips=pd.DataFrame(trips, columns=ROUND_TRIP_COLUMNS),
        equity=pd.concat(curves) if curves else pd.Series(dtype=float),
        daily=pd.DataFrame(daily, columns=["day", "start", "end", "pnl", "ret", "trades", "halted"]),
        skipped=skipped,
    )
