"""Run a strategy through today's session, live.

    python -m intraday.live --strategy orb-market                 # dry run: OpenD quotes, no orders
    python -m intraday.live --strategy orb-market --paper         # moomoo paper account
    python -m intraday.live --strategy orb-market --replay 2026-12-23 --root ../intraday-quant-data

Modes: the default **dry run** reads live bars from OpenD and logs the orders it would send, filling
them at the latest price; ``--paper`` sends them to the paper account (TrdEnv.SIMULATE); ``--live``
sends real orders and asks you to type LIVE first. ``--replay DAY`` runs a stored session through the
same loop in seconds, with no OpenD at all.

Start it any time before the open (23:30 Tokyo, 22:30 in US summer); it waits. It closes everything at
15:58 New York and stops. Kill switch: create the file runs/live/STOP (or press Ctrl+C): every
position is closed at market and nothing more is traded today. The journal of every wish, order and
fill goes to runs/live/<date>/<strategy>-<mode>.jsonl.
"""
from __future__ import annotations

import argparse
import sys
import time as _time
from datetime import date, datetime, time, timedelta

import pandas as pd

from intraday import store, universe
from intraday.backtest import RiskManager
from intraday.backtest.costs import moomoo_advanced, moomoo_basic
from intraday.live.broker import DryRunBroker, MoomooBroker
from intraday.live.feed import MoomooFeed, ReplayFeed, opend_listening
from intraday.live.journal import Journal
from intraday.live.runner import LiveRunner
from intraday.market_calendar import NY, is_trading_day, session_bounds, trading_days
from intraday.strategies import ORB, GammaRegime, VWAPRevert


def strategies(root: str) -> dict:
    return {
        "orb": ORB(),
        "orb-market": ORB(with_market=True),
        "vwap": VWAPRevert(entry_z=2.5, stop_z=4.0),
        "gamma": GammaRegime(root),
        "gamma-orb": GammaRegime(root, revert=None),
    }


def session_to_trade(now: pd.Timestamp, flatten_at: time) -> date:
    """Today's session if it has not reached ``flatten_at`` yet, otherwise the next trading day.

    Started on a Tuesday evening in Tokyo, that is Tuesday's New York session; started on a Wednesday
    morning in Tokyo (Tuesday evening in New York, after the close), it is Wednesday's.
    """
    ny = pd.Timestamp(now).tz_convert(NY)
    day = ny.date()
    if is_trading_day(day):
        _, close = session_bounds(day)
        end = min(pd.Timestamp.combine(day, flatten_at).tz_localize(NY), pd.Timestamp(close))
        if ny < end:
            return day
    return trading_days(day + timedelta(days=1), day + timedelta(days=10))[0]


def history_before(root: str, symbols, day: date, n: int = 20) -> dict:
    out = {}
    for s in symbols:
        days = [d for d in store.sessions(root, s) if d < day][-n:]
        out[s] = [pd.read_parquet(store.bars_path(root, s, d)) for d in days]
    return out


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m intraday.live", description=__doc__.splitlines()[0])
    p.add_argument("--strategy", default="orb-market", choices=sorted(strategies("data")))
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--paper", action="store_true", help="send orders to the moomoo paper account")
    mode.add_argument("--live", action="store_true", help="send REAL orders (asks for confirmation)")
    mode.add_argument("--replay", metavar="YYYY-MM-DD", help="replay a stored session (no OpenD)")
    p.add_argument("--root", default="data", help="data folder: history, and chain snapshots for gamma")
    p.add_argument("--capital", type=float, default=10_000.0)
    p.add_argument("--course", choices=["basic", "advanced"], default="basic")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=11111)
    p.add_argument("--poll", type=float, default=5.0, help="seconds between checks")
    p.add_argument("--flatten", default="15:58", help="New York time to close everything")
    p.add_argument("--stop-file", default="runs/live/STOP")
    a = p.parse_args(argv)

    symbols = list(dict.fromkeys(universe.ETFS + universe.STOCKS))
    strategy = strategies(a.root)[a.strategy]
    risk = RiskManager(capital=a.capital)
    costs = (moomoo_basic if a.course == "basic" else moomoo_advanced)(0.0)
    flatten_at = time.fromisoformat(a.flatten)
    mode_name = "paper" if a.paper else "live" if a.live else "replay" if a.replay else "dry"

    if a.live:
        print("REAL MONEY: orders go to your real moomoo account. Type LIVE to continue: ",
              end="", flush=True)
        if sys.stdin.readline().strip() != "LIVE":
            print("not confirmed; nothing done")
            return 1

    now = pd.Timestamp.now(tz="UTC")
    day = date.fromisoformat(a.replay) if a.replay else session_to_trade(now, flatten_at)
    journal = Journal(f"runs/live/{day}/{a.strategy}-{mode_name}.jsonl")
    history = history_before(a.root, symbols, day)

    if a.replay:
        bars = {s: pd.read_parquet(store.bars_path(a.root, s, day)) for s in symbols
                if store.bars_path(a.root, s, day).exists()}
        if not bars:
            print(f"no stored bars for {day}")
            return 1
        feed = ReplayFeed(bars)
        broker = DryRunBroker(feed.last_price)
        runner = LiveRunner(strategy, risk, broker, feed, journal, history, costs, flatten_at=flatten_at,
                            stop_file=None)
        open_, close = (pd.Timestamp(t) for t in session_bounds(day))
        for now in pd.date_range(open_, close, freq="1min"):
            if runner.step(now.tz_convert("UTC")) == "done":
                break
        return 0

    if not opend_listening(a.host, a.port):
        print(f"OpenD is not running on {a.host}:{a.port}: start moomoo OpenD, log in, and run this again")
        return 1
    feed = MoomooFeed(symbols, a.host, a.port)
    broker = (MoomooBroker("live" if a.live else "paper", a.host, a.port, allow_live=a.live)
              if (a.paper or a.live) else DryRunBroker(feed.last_price))
    runner = LiveRunner(strategy, risk, broker, feed, journal, history, costs, flatten_at=flatten_at,
                        stop_file=a.stop_file, day=day)
    print(f"{a.strategy} ({mode_name}) for the {day} session, capital {a.capital:,.0f} USD, "
          f"{len(symbols)} symbols; "
          f"kill switch: create {a.stop_file} or press Ctrl+C")
    state = None
    try:
        while True:
            now = pd.Timestamp.now(tz="UTC")
            new = runner.step(now)
            if new != state and new == "waiting":
                print(f"{datetime.now():%H:%M:%S} waiting for the open (New York {now.tz_convert(NY):%H:%M})")
            state = new
            if state == "done":
                break
            _time.sleep(a.poll if state != "waiting" else 30)
    except KeyboardInterrupt:
        runner.halt(pd.Timestamp.now(tz="UTC"), "Ctrl+C")
    finally:
        feed.close()
        broker.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
