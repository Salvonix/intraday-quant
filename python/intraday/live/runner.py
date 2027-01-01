"""The live loop: the backtest's rules, applied as the session happens.

``LiveRunner.step(now)`` is called every few seconds. Each call:

1. waits for the open; at ``flatten_at`` (15:58 New York by default, so market orders still fill in
   the session) closes everything and ends the day;
2. the **kill switch**: the stop file exists, the day's loss reached the risk manager's limit, or
   ``max_errors`` broker errors happened: close everything at market and trade no more today;
3. **stops**: a position whose stop has been touched (by the latest price, or the low/high of a bar
   completed since the last check) is closed at market; the symbol is done for the day;
4. when a new 1-minute bar has completed: runs the strategy on the session so far and turns its wish
   at that bar into orders with ``intraday.backtest.engine.decide``, the backtest's own function,
   and sends them at once (the backtest fills them at the next bar's open, which is now).

Positions and equity are the runner's own, from its fills, starting from ``risk.capital``; the
broker account's balance is never used. A symbol the account already holds when the runner starts is
left alone (not adopted) and logged.

**Started late** (after the open), the runner does not chase signals that began before it was
running: a symbol whose wish is already long or short at the first bar it sees is "missed" and left
alone until its wish goes flat and a fresh signal comes. An entry whose price has already crossed its
stop is skipped too (the risk would be negative). Both are logged.

Where live differs from the backtest, on purpose or by necessity: stops are executed by this loop at
market when touched, not at the stop price; market orders fill at whatever the market gives; and the
day ends at ``flatten_at`` rather than at the closing price.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import time
from pathlib import Path

import pandas as pd

from intraday.backtest.costs import CostModel, moomoo_basic
from intraday.backtest.engine import decide
from intraday.backtest.risk import RiskManager
from intraday.live.broker import BrokerError
from intraday.live.journal import Journal
from intraday.market_calendar import NY, is_trading_day, session_bounds


@dataclass
class Position:
    direction: int
    qty: int
    entry_price: float
    stop: float
    entry_ts: pd.Timestamp


class LiveRunner:
    def __init__(self, strategy, risk: RiskManager, broker, feed, journal: Journal | None = None,
                 history: dict | None = None, costs: CostModel | None = None,
                 flatten_at: time = time(15, 58), stop_file: str | Path | None = None, max_errors: int = 3,
                 day=None):
        self.strategy, self.risk, self.broker, self.feed = strategy, risk, broker, feed
        self.journal = journal or Journal(None, echo=False)
        self.history = history or {}
        self.costs = costs or moomoo_basic(slippage_bps=0.0)
        self.flatten_at = flatten_at
        self.stop_file = Path(stop_file) if stop_file else None
        self.max_errors = max_errors
        self.day = day                          # the session to trade (default: the date at each step)
        self.cash = risk.capital
        self.positions: dict[str, Position] = {}
        self.entries: dict[str, int] = {}
        self.done: set[str] = set()
        self.last: dict[str, float] = {}
        self.last_bar = None
        self.checked_to: dict[str, pd.Timestamp] = {}
        self.halted = False
        self.finished = False
        self.started = False
        self.errors = 0
        self.realized = 0.0
        self.round_trips: list[dict] = []
        self._entry_fee: dict[str, float] = {}
        self._last_wanted: dict = {}
        self.last_decided = None
        self.armed: set[str] = set()            # symbols seen flat: a new wish for them is a fresh signal
        self.missed: set[str] = set()           # symbols whose signal began before the runner saw it

    # ------------------------------------------------------------------ accounting

    def equity(self) -> float:
        return self.cash + sum(p.direction * p.qty * self.last.get(s, p.entry_price)
                               for s, p in self.positions.items())

    def gross(self) -> float:
        return sum(p.qty * self.last.get(s, p.entry_price) for s, p in self.positions.items())

    def _send(self, now, symbol: str, qty: int, why: str):
        try:
            fill = self.broker.market(symbol, qty, remark=f"intraday {why}")
        except BrokerError as exc:
            self.errors += 1
            self.journal.log(now, "error", symbol=symbol, qty=qty, reason=why, detail=str(exc))
            return None
        fee = self.costs.commission(fill.price, fill.qty)
        self.cash -= fill.qty * fill.price + fee
        self.journal.log(now, "fill", symbol=symbol, qty=fill.qty, price=fill.price, commission=fee,
                         reason=why, order_id=fill.order_id)
        return fill, fee

    def _enter(self, now, symbol: str, shares: int, stop: float) -> None:
        self.journal.log(now, "order", symbol=symbol, qty=shares, reason="entry", stop=stop)
        done = self._send(now, symbol, shares, "entry")
        self.entries[symbol] = self.entries.get(symbol, 0) + 1
        if done:
            fill, fee = done
            self.positions[symbol] = Position(1 if fill.qty > 0 else -1, abs(fill.qty), fill.price, stop, now)
            self._entry_fee[symbol] = fee

    def _exit(self, now, symbol: str, why: str) -> None:
        p = self.positions.get(symbol)
        if p is None:
            return
        self.journal.log(now, "order", symbol=symbol, qty=-p.direction * p.qty, reason=why)
        done = self._send(now, symbol, -p.direction * p.qty, why)
        if done:
            fill, fee = done
            del self.positions[symbol]
            fees = fee + self._entry_fee.pop(symbol, 0.0)
            pnl = p.direction * p.qty * (fill.price - p.entry_price) - fees
            self.realized += pnl
            self.round_trips.append(dict(symbol=symbol, direction=p.direction, qty=p.qty, entry_ts=p.entry_ts,
                                         exit_ts=now, entry_price=p.entry_price, exit_price=fill.price,
                                         commission=fees, pnl=pnl, exit_reason=why))

    def flatten(self, now, why: str) -> None:
        for s in list(self.positions):
            self._exit(now, s, why)

    def halt(self, now, why: str) -> None:
        if not self.halted:
            self.halted = True
            self.journal.log(now, "halt", reason=why, equity=self.equity())
        self.flatten(now, why)

    # ------------------------------------------------------------------ the loop

    def step(self, now: pd.Timestamp) -> str:
        """One pass of the loop at ``now``; returns "waiting", "trading", "halted" or "done"."""
        now = pd.Timestamp(now).tz_convert("UTC")
        ny = now.tz_convert(NY)
        if self.finished:
            return "done"
        day = self.day or ny.date()
        if ny.date() < day or not is_trading_day(day):
            return "waiting"
        open_, close = (pd.Timestamp(t) for t in session_bounds(day))
        if ny < open_:
            return "waiting"
        flatten_time = min(pd.Timestamp.combine(day, self.flatten_at).tz_localize(NY), close)
        if not self.started:
            self._start(now)
        try:
            bars = self.feed.bars(now)          # first, so that exits below see current prices
        except Exception as exc:  # a lost connection must not leave positions unmanaged
            self.errors += 1
            self.journal.log(now, "error", detail=f"feed: {exc}")
            bars = None
        if ny >= flatten_time:
            self.flatten(now, "close")
            self.finished = True
            self.journal.log(now, "end", equity=self.equity(), pnl=self.equity() - self.risk.capital,
                             round_trips=len(self.round_trips), halted=self.halted,
                             open_positions=len(self.positions))
            return "done"
        if self.halted:
            self.flatten(now, "halt")      # retry anything that failed to close
            return "halted"
        if self.stop_file and self.stop_file.exists():
            self.halt(now, f"stop file {self.stop_file}")
            return "halted"
        if self.errors >= self.max_errors:
            self.halt(now, f"{self.errors} broker errors")
            return "halted"

        if bars is None:
            return "trading"
        latest = max((b["ts"].iloc[-1] for b in bars.values() if len(b)), default=None)
        for s, b in bars.items():
            if len(b):
                self.last[s] = float(b["close"].iloc[-1])

        self._check_stops(now, bars)
        if self.equity() <= self.risk.capital * (1.0 - self.risk.max_daily_loss):
            self.halt(now, "daily loss")
            return "halted"

        if latest is not None and (self.last_bar is None or latest > self.last_bar):
            self.last_bar = latest
            self._decide(now, ny.date(), bars, latest)
        return "trading"

    def _start(self, now) -> None:
        self.started = True
        held = {}
        try:
            held = self.broker.broker_positions()
        except BrokerError as exc:
            self.journal.log(now, "error", detail=f"positions: {exc}")
        mine = set(self.feed.symbols)
        for s, q in held.items():
            if s in mine and q:
                self.done.add(s)
                self.journal.log(now, "error", symbol=s,
                                 detail=f"account already holds {q}; not traded today")
        self.journal.log(now, "start", capital=self.risk.capital, symbols=",".join(self.feed.symbols))

    def _check_stops(self, now, bars) -> None:
        for s, p in list(self.positions.items()):
            if not math.isfinite(p.stop):
                continue
            b = bars.get(s)
            seen = b[b["ts"] >= self.checked_to.get(s, p.entry_ts)] if b is not None and len(b) else None
            lo = float(seen["low"].min()) if seen is not None and len(seen) else math.inf
            hi = float(seen["high"].max()) if seen is not None and len(seen) else -math.inf
            if b is not None and len(b):
                self.checked_to[s] = b["ts"].iloc[-1] + pd.Timedelta(minutes=1)
            try:
                px = self.feed.last_price(s)
            except Exception:
                px = self.last.get(s, p.entry_price)
            touched = (min(lo, px) <= p.stop) if p.direction > 0 else (max(hi, px) >= p.stop)
            if touched:
                self.journal.log(now, "stop", symbol=s, stop=p.stop, price=px)
                self._exit(now, s, "stop")
                self.done.add(s)

    def _decide(self, now, day, bars, latest) -> None:
        here = {s: b for s, b in bars.items() if len(b) and b["ts"].iloc[-1] == latest}
        if not here:
            return
        try:
            wishes = self.strategy(day, {s: b for s, b in bars.items() if len(b)}, self.history)
        except Exception as exc:
            self.errors += 1
            self.journal.log(now, "error", detail=f"strategy: {exc}")
            return
        now_w = {}
        for s in here:
            w = wishes.get(s)
            if w is not None and len(w):
                row = w.iloc[-1]
                t = int(math.copysign(1, row["target"])) if row["target"] else 0
                now_w[s] = (t, float(row["stop"]) if "stop" in w and pd.notna(row["stop"]) else math.nan)
        for s, w in ((s, wishes.get(s)) for s in here):
            if s in self.armed or s in self.positions:
                continue
            prev = 0
            if self.last_decided is None and w is not None and len(w) > 1:
                prev = w.iloc[-2]["target"]          # first decision: a signal born this very bar counts
            t = now_w.get(s, (0, math.nan))[0]
            if t == 0 or (self.last_decided is None and not prev):
                self.armed.add(s)
                self.missed.discard(s)
            elif s not in self.missed:
                self.missed.add(s)
                self.journal.log(now, "missed", symbol=s, detail="signal began before the runner started; "
                                 "waiting for a fresh one")
        self.last_decided = latest
        now_w = {s: (t, st) if (s in self.armed or s in self.positions) else (0, math.nan)
                 for s, (t, st) in now_w.items()}
        late = pd.Timestamp(latest).tz_convert(NY).time() >= self.risk.no_entry_after
        orders = decide(now_w, {s: p.direction for s, p in self.positions.items()}, self.done, self.entries,
                        self.last, self.equity(), self.gross(), self.risk, late)
        wanted = {s: t for s, (t, _) in now_w.items() if t}
        if orders or wanted != self._last_wanted:      # log changes, not the same wishes every minute
            self.journal.log(now, "wishes", bar=latest, wanted=str(wanted), orders=str(orders))
        self._last_wanted = wanted
        for s, order in orders.items():
            if order[0] == "exit":
                self._exit(now, s, order[1])
            else:
                px, stop = self.last.get(s, math.nan), order[2]
                direction = 1 if order[1] > 0 else -1
                if math.isfinite(stop) and px == px and direction * (px - stop) <= 0:
                    self.journal.log(now, "skip", symbol=s, price=px, stop=stop,
                                     detail="price already past the stop; waiting for a fresh signal")
                    self.armed.discard(s)          # once: re-armed when its wish goes flat again
                    self.missed.add(s)
                    continue
                self._enter(now, s, order[1], order[2])
