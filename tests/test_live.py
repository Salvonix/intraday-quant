import math
from datetime import date, time

import numpy as np
import pandas as pd
import pytest

from intraday import store
from intraday.backtest import RiskManager, run
from intraday.backtest.costs import zero_cost
from intraday.live import __main__ as cli
from intraday.live.broker import BrokerError, DryRunBroker
from intraday.live.feed import ReplayFeed, kline_to_bars
from intraday.live.journal import Journal, read
from intraday.live.runner import LiveRunner
from intraday.market_calendar import session_bounds
from intraday.strategies import ORB

NY = "America/New_York"
DAY = date(2026, 12, 22)
RISK = RiskManager(capital=10_000, max_position=0.5, risk_per_trade=1.0, max_daily_loss=0.5,
                   no_entry_after=time(15, 30))


def bars(closes, day="2026-12-22", volume=1000):
    closes = np.asarray(closes, float)
    ts = pd.date_range(f"{day} 09:30", periods=len(closes), freq="1min", tz=NY).tz_convert("UTC")
    opens = np.r_[closes[0], closes[:-1]]
    return pd.DataFrame({"ts": ts, "open": opens, "high": np.maximum(opens, closes),
                         "low": np.minimum(opens, closes), "close": closes, "volume": volume})


RANGE = np.tile([99.0, 101.0, 100.0], 5)
RALLY = np.r_[RANGE, np.linspace(100.5, 110, 375)]
SLOW = np.r_[RANGE, np.linspace(100.5, 103, 375)]
FADE = np.r_[RANGE, np.linspace(100.5, 101.5, 10), np.linspace(101.5, 97, 365)]


def replay(session, strategy, risk=RISK, flatten_at=time(16, 0), start=None, **kw):
    """Run the live loop minute by minute over one session (a dict of bars, or a ReplayFeed).

    ``start`` ("11:00"): the runner is first called then, as when it is started late.
    """
    feed = session if isinstance(session, ReplayFeed) else ReplayFeed(session)
    runner = LiveRunner(strategy, risk, kw.pop("broker", None) or DryRunBroker(feed.last_price), feed,
                        kw.pop("journal", None), costs=zero_cost(), flatten_at=flatten_at, **kw)
    open_, close = (pd.Timestamp(t) for t in session_bounds(DAY))
    if start is not None:
        open_ = pd.Timestamp(f"{DAY} {start}", tz=NY)
    for now in pd.date_range(open_, close, freq="1min"):
        if runner.step(now.tz_convert("UTC")) == "done":
            break
    return runner


# ---------------------------------------------------------------- moomoo K-lines

def test_kline_end_labels_become_start_stamps():
    k = pd.DataFrame({"time_key": ["2026-12-22 09:29:00", "2026-12-22 09:31:00", "2026-12-22 09:32:00",
                                   "2026-12-22 09:33:00"],
                      "open": [1, 2, 3, 4], "high": [1, 2, 3, 4], "low": [1, 2, 3, 4], "close": [1, 2, 3, 4],
                      "volume": [5, 6, 7, 8]})
    now = pd.Timestamp("2026-12-22 09:32:30", tz=NY)
    b = kline_to_bars(k, now)
    # 09:29 is pre-market (dropped); 09:33 is still forming at 09:32:30 (dropped)
    assert list(b["ts"].dt.tz_convert(NY).dt.strftime("%H:%M")) == ["09:30", "09:31"]
    assert list(b["close"]) == [2, 3]


def test_kline_start_labels_detected():
    k = pd.DataFrame({"time_key": ["2026-12-22 09:30:00", "2026-12-22 09:31:00"], "open": [1, 2],
                      "high": [1, 2], "low": [1, 2], "close": [1, 2], "volume": [5, 6]})
    b = kline_to_bars(k, pd.Timestamp("2026-12-22 09:40", tz=NY))
    assert list(b["ts"].dt.tz_convert(NY).dt.strftime("%H:%M")) == ["09:30", "09:31"]


# ---------------------------------------------------------------- the same trades as the backtest

@pytest.mark.parametrize("strategy", [ORB(reward=math.inf), ORB(reward=1.0), ORB(minutes=30)])
def test_replay_matches_the_backtest(strategy):
    session = {"SPY": bars(SLOW), "A": bars(RALLY), "B": bars(SLOW * 1.01), "C": bars(SLOW[::-1])}
    live = replay(session, strategy)
    back = run([(DAY, session)], strategy, RISK, zero_cost()).round_trips
    rt = pd.DataFrame(live.round_trips)
    assert len(rt) == len(back) > 0
    def norm(df):
        df = df.sort_values("symbol").reset_index(drop=True)[
            ["symbol", "qty", "entry_ts", "exit_ts", "entry_price", "exit_price", "exit_reason"]].copy()
        for c in ("entry_ts", "exit_ts"):
            df[c] = pd.to_datetime(df[c], utc=True).dt.as_unit("ns")
        # the backtest stamps a close-out with the last bar (15:59), the live loop with 16:00
        df.loc[df["exit_reason"] == "close", "exit_ts"] = pd.NaT
        df["qty"] = df["qty"].astype(int)
        return df
    pd.testing.assert_frame_equal(norm(rt), norm(back))
    assert live.equity() == pytest.approx(10_000 + back["pnl"].sum())


def test_stop_closes_at_market_and_ends_the_symbol():
    live = replay({"SPY": bars(SLOW), "X": bars(FADE)}, ORB())
    rt = pd.DataFrame(live.round_trips)
    x = rt[rt["symbol"] == "X"].iloc[0]
    assert x["exit_reason"] == "stop" and x["exit_price"] <= 99.0      # at market once touched
    assert "X" in live.done and live.entries["X"] == 1


def test_flatten_before_the_close():
    live = replay({"SPY": bars(SLOW), "X": bars(RALLY)}, ORB(reward=math.inf), flatten_at=time(15, 58))
    x = live.round_trips[0]
    assert x["exit_reason"] == "close"
    assert x["exit_ts"].tz_convert(NY).strftime("%H:%M") == "15:58"
    assert live.finished and not live.positions


# ---------------------------------------------------------------- the kill switch

def test_stop_file_halts_and_flattens(tmp_path):
    stop = tmp_path / "STOP"
    feed = ReplayFeed({"SPY": bars(SLOW), "X": bars(RALLY)})
    runner = LiveRunner(ORB(reward=math.inf), RISK, DryRunBroker(feed.last_price), feed, costs=zero_cost(),
                        flatten_at=time(16, 0), stop_file=stop)
    open_, _ = (pd.Timestamp(t) for t in session_bounds(DAY))
    for m in range(0, 60):
        runner.step((open_ + pd.Timedelta(minutes=m)).tz_convert("UTC"))
    assert runner.positions                                    # in the breakout by 10:30
    stop.write_text("")
    assert runner.step((open_ + pd.Timedelta(minutes=60)).tz_convert("UTC")) == "halted"
    assert not runner.positions and runner.halted
    assert runner.round_trips[0]["exit_reason"].startswith("stop file")


def test_daily_loss_limit():
    risk = RiskManager(capital=10_000, max_position=1.0, risk_per_trade=1.0, max_daily_loss=0.01,
                       no_entry_after=time(16, 0))
    live = replay({"SPY": bars(SLOW), "X": bars(np.r_[RALLY[:40], np.linspace(RALLY[39], 95, 350)])},
                  ORB(reward=math.inf, stop="mid"), risk)
    assert live.halted
    assert any(e["event"] == "halt" and e["reason"] == "daily loss" for e in live.journal.events)


class FailingBroker(DryRunBroker):
    def market(self, symbol, qty, remark=""):
        raise BrokerError("rejected")


def test_broker_errors_halt_the_day():
    feed = ReplayFeed({"SPY": bars(SLOW), "A": bars(RALLY), "B": bars(RALLY), "C": bars(RALLY)})
    live = replay(feed, ORB(), broker=FailingBroker(feed.last_price))
    assert live.halted and live.errors >= 3 and not live.positions
    assert sum(e["event"] == "error" for e in live.journal.events) >= 3


class HoldingBroker(DryRunBroker):
    def broker_positions(self):
        return {"X": 100}


def test_symbols_already_held_are_not_traded():
    feed = ReplayFeed({"SPY": bars(SLOW), "X": bars(RALLY), "Y": bars(RALLY)})
    live = replay(feed, ORB(), broker=HoldingBroker(feed.last_price))
    assert {t["symbol"] for t in live.round_trips} == {"Y"}


# ---------------------------------------------------------------- journal, broker guard, command

def test_journal_file(tmp_path):
    path = tmp_path / "j.jsonl"
    replay({"SPY": bars(SLOW), "X": bars(RALLY)}, ORB(), journal=Journal(path, echo=False))
    j = read(path)
    assert j["event"].iloc[0] == "start" and j["event"].iloc[-1] == "end"
    assert {"wishes", "order", "fill"} <= set(j["event"])


def test_real_money_needs_explicit_permission():
    pytest.importorskip("moomoo")
    from intraday.live.broker import MoomooBroker

    with pytest.raises(BrokerError):
        MoomooBroker("live")
    with pytest.raises(ValueError):
        MoomooBroker("real")


def test_replay_command(tmp_path, monkeypatch):
    for s in ("SPY", "QQQ", "IWM", "AAPL"):
        store.write_parquet(bars(RALLY if s == "AAPL" else SLOW), store.bars_path(tmp_path, s, DAY))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--replay", "2026-12-22", "--root", str(tmp_path), "--strategy", "orb"]) == 0
    j = read(tmp_path / "runs" / "live" / "2026-12-22" / "orb-replay.jsonl")
    assert j["event"].iloc[-1] == "end" and (j["event"] == "fill").sum() >= 2
    assert cli.main(["--replay", "2026-12-23", "--root", str(tmp_path)]) == 1


def test_refuses_to_start_without_opend(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "opend_listening", lambda host, port: False)
    assert cli.main(["--strategy", "orb", "--root", str(tmp_path)]) == 1
    assert "OpenD is not running" in capsys.readouterr().out


def test_session_to_trade():
    flat = time(15, 58)
    ny = lambda x: pd.Timestamp(x, tz=NY)  # noqa: E731
    assert cli.session_to_trade(ny("2026-12-29 08:00"), flat) == date(2026, 12, 29)     # before the open
    assert cli.session_to_trade(ny("2026-12-29 12:00"), flat) == date(2026, 12, 29)     # during it
    assert cli.session_to_trade(ny("2026-12-29 19:53"), flat) == date(2026, 12, 30)     # after the close
    assert cli.session_to_trade(ny("2026-12-31 17:00"), flat) == date(2027, 1, 4)       # New Year, weekend
    assert cli.session_to_trade(ny("2026-12-24 13:30"), flat) == date(2026, 12, 28)     # after an early close


def test_waits_for_its_session_and_does_not_end_early():
    feed = ReplayFeed({"SPY": bars(SLOW), "X": bars(RALLY)})
    runner = LiveRunner(ORB(), RISK, DryRunBroker(feed.last_price), feed, costs=zero_cost(), day=DAY)
    evening_before = pd.Timestamp("2026-12-21 19:53", tz=NY).tz_convert("UTC")
    assert runner.step(evening_before) == "waiting" and not runner.finished
    assert runner.step(pd.Timestamp("2026-12-22 09:00", tz=NY).tz_convert("UTC")) == "waiting"
    assert runner.step(pd.Timestamp("2026-12-22 10:00", tz=NY).tz_convert("UTC")) == "trading"


# ---------------------------------------------------------------- started late

def test_a_late_start_does_not_chase_signals_from_earlier(tmp_path):
    session = {"SPY": bars(SLOW), "A": bars(RALLY)}
    on_time = replay(session, ORB(reward=math.inf))
    assert [t["symbol"] for t in on_time.round_trips] == ["A"]          # A breaks out at 09:46
    path = tmp_path / "late.jsonl"
    late = replay(session, ORB(reward=math.inf), start="11:00", journal=Journal(path, echo=False))
    assert late.round_trips == [] and late.entries == {}
    events = read(path)
    missed = events[events["event"] == "missed"]
    assert list(missed["symbol"]) == ["A"]                              # logged once, not every minute


def test_a_late_start_still_takes_a_fresh_signal():
    # A is flat until 13:00, then breaks out: started at 11:00, the runner should take it
    quiet = np.r_[RANGE, np.full(195, 100.0), np.linspace(101.5, 108, 180)]
    session = {"SPY": bars(SLOW), "A": bars(quiet)}
    late = replay(session, ORB(reward=math.inf), start="11:00")
    assert [t["symbol"] for t in late.round_trips] == ["A"]


class AboveTheStop:
    """Wants A long from 10:00 with a stop above the price: the entry must be skipped."""

    def __call__(self, day, bars, history):
        b = bars["A"]
        late = b["ts"].dt.tz_convert(NY).dt.time >= time(10, 0)
        return {"A": pd.DataFrame({"ts": b["ts"], "target": late.astype(float), "stop": b["close"] + 1.0})}


def test_an_entry_already_past_its_stop_is_skipped(tmp_path):
    path = tmp_path / "j.jsonl"
    live = replay({"SPY": bars(SLOW), "A": bars(SLOW)}, AboveTheStop(), journal=Journal(path, echo=False))
    assert live.round_trips == [] and not live.positions
    assert (read(path)["event"] == "skip").sum() == 1                   # once, not every minute
