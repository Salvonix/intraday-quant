import math
from datetime import date, time

import numpy as np
import pandas as pd
import pytest

from intraday import store
from intraday.backtest import RiskManager, metrics, run
from intraday.backtest.costs import CostModel, moomoo_advanced, moomoo_basic, zero_cost
from intraday.backtest.data import load_sessions

NY = "America/New_York"


def bars(day="2026-12-22", closes=None, minutes=390, spread=0.0):
    """Bars whose open is the previous close (no gaps unless the closes jump)."""
    closes = np.asarray(closes if closes is not None else np.full(minutes, 100.0), float)
    ts = pd.date_range(f"{day} 09:30", periods=len(closes), freq="1min", tz=NY).tz_convert("UTC")
    opens = np.r_[closes[0], closes[:-1]]
    return pd.DataFrame({"ts": ts, "open": opens, "high": np.maximum(opens, closes) + spread,
                         "low": np.minimum(opens, closes) - spread, "close": closes, "volume": 1000})


def wish_from(rows: dict, n=390, stop=None):
    """A strategy that wants ``target`` from the given row on (rows: {row: target})."""
    def strategy(day, b, hist):
        out = {}
        for s, df in b.items():
            t = pd.Series(np.nan, index=df.index)
            for r, v in rows.items():
                t.iloc[r:] = v
            out[s] = pd.DataFrame({"target": t.fillna(0), "stop": stop if stop is not None else np.nan})
        return out
    return strategy


def three_days():
    rising = 100 + np.arange(390) * 0.01
    return [(date(2026, 12, d), {"X": bars(f"2026-12-{d}", rising)}) for d in (21, 22, 23)]


RISK = RiskManager(capital=10_000, max_position=1.0, risk_per_trade=1.0, max_daily_loss=0.5,
                   no_entry_after=time(16, 0))


# ---------------------------------------------------------------- costs

def test_moomoo_basic_commission():
    c = moomoo_basic()
    assert c.commission(100.0, 10) == pytest.approx(1.32)          # 0.132% of 1000
    assert c.commission(100.0, -10) == pytest.approx(1.32)         # sells too
    assert c.commission(200.0, 100) == 22.0                         # 26.40 capped at 22
    assert c.commission(5.0, 1) == 0.01                             # minimum
    assert c.commission(100.0, 0) == 0.0


def test_moomoo_advanced_commission():
    c = moomoo_advanced()
    assert c.commission(50.0, 100) == pytest.approx(2.18 + 0.6)     # minimum per order + clearing
    assert c.commission(1.0, 1000) == pytest.approx(10.89 + 6.0)    # per share + clearing
    assert c.commission(0.5, 1000) == pytest.approx(5.5 + 6.0)      # capped at 1.1% of 500


def test_slippage_against_the_trader():
    c = CostModel(slippage_bps=10)
    assert c.fill_price(100.0, +1) == pytest.approx(100.1)
    assert c.fill_price(100.0, -1) == pytest.approx(99.9)


# ---------------------------------------------------------------- risk manager

def test_size_from_the_stop_and_caps():
    r = RiskManager(capital=10_000, risk_per_trade=0.005, max_position=0.25, max_gross=1.0)
    assert r.shares(+1, 100.0, 98.0, 10_000, 0) == 25        # 50 USD at risk / 2 USD a share
    assert r.shares(+1, 100.0, 99.5, 10_000, 0) == 25        # 100 shares by risk, capped at 25% of equity
    assert r.shares(+1, 100.0, math.nan, 10_000, 0) == 25    # no stop: caps only
    assert r.shares(+1, 100.0, 101.0, 10_000, 0) == 25       # stop on the wrong side is ignored
    assert r.shares(+1, 100.0, 98.0, 10_000, 9_000) == 10    # only 1000 USD left under max_gross
    assert r.shares(+1, 100.0, 98.0, 10_000, 12_000) == 0
    assert r.shares(-1, 100.0, 102.0, 10_000, 0) == 0        # long only
    assert RiskManager(long_only=False).shares(-1, 100.0, 102.0, 10_000, 0) == -25


# ---------------------------------------------------------------- engine

def test_fills_at_the_next_open_and_flat_by_the_close():
    closes = 100 + np.arange(390) * 0.01
    res = run([(date(2026, 12, 22), {"SPY": bars(closes=closes)})], wish_from({10: 1}), RISK, zero_cost())
    t = res.trades
    assert len(t) == 2
    entry, exit_ = t.iloc[0], t.iloc[1]
    b = bars(closes=closes)
    assert entry["ts"] == b["ts"].iloc[11] and entry["price"] == pytest.approx(b["open"].iloc[11])
    assert exit_["ts"] == b["ts"].iloc[-1] and exit_["reason"] == "close"
    assert exit_["price"] == pytest.approx(closes[-1])
    qty = int(10_000 // closes[10])                               # sized at row 10's close, all-in
    assert entry["qty"] == qty
    assert res.daily["pnl"].iloc[0] == pytest.approx(qty * (closes[-1] - b["open"].iloc[11]))
    assert res.round_trips["pnl"].iloc[0] == pytest.approx(res.daily["pnl"].iloc[0])


def test_no_look_ahead_in_execution():
    """Changing prices after the decision minute does not change what was decided or its fill."""
    a = 100 + np.arange(390) * 0.01
    b = a.copy()
    b[12:] *= 1.5
    ra = run([(date(2026, 12, 22), {"X": bars(closes=a)})], wish_from({10: 1}), RISK, zero_cost())
    rb = run([(date(2026, 12, 22), {"X": bars(closes=b)})], wish_from({10: 1}), RISK, zero_cost())
    assert ra.trades.iloc[0].equals(rb.trades.iloc[0])


def test_costs_are_charged():
    closes = np.full(390, 100.0)
    costs = CostModel(rate=0.001, slippage_bps=10)
    res = run([(date(2026, 12, 22), {"X": bars(closes=closes)})], wish_from({0: 1}), RISK, costs)
    rt = res.round_trips.iloc[0]
    qty = rt["qty"]
    assert rt["entry_price"] == pytest.approx(100.1) and rt["exit_price"] == pytest.approx(99.9)
    fees = res.trades["commission"].sum()
    assert fees == pytest.approx(math.ceil(qty * 100.1 * 0.1) / 100 + math.ceil(qty * 99.9 * 0.1) / 100)
    assert res.daily["pnl"].iloc[0] == pytest.approx(-qty * 0.2 - fees)
    assert res.daily["end"].iloc[0] == pytest.approx(10_000 + res.daily["pnl"].iloc[0])


def test_stop_fills_at_the_stop_or_at_a_gap_open():
    closes = np.r_[np.full(20, 100.0), np.full(370, 97.0)]           # bar 20 opens 100, closes 97
    res = run([(date(2026, 12, 22), {"X": bars(closes=closes)})], wish_from({0: 1}, stop=98.0), RISK,
              zero_cost())
    rt = res.round_trips.iloc[0]
    assert rt["exit_reason"] == "stop" and rt["exit_price"] == pytest.approx(98.0)
    assert len(res.round_trips) == 1                                   # done for the day after a stop
    gap = bars(closes=closes)
    gap.loc[20, ["open", "high"]] = 96.0                               # opens below the stop
    res = run([(date(2026, 12, 22), {"X": gap})], wish_from({0: 1}, stop=98.0), RISK, zero_cost())
    assert res.round_trips["exit_price"].iloc[0] == pytest.approx(96.0)


def test_exit_on_signal_and_one_entry_a_day():
    closes = 100 + np.arange(390) * 0.01
    res = run([(date(2026, 12, 22), {"X": bars(closes=closes)})], wish_from({5: 1, 50: 0, 100: 1}), RISK,
              zero_cost())
    assert len(res.round_trips) == 1
    rt = res.round_trips.iloc[0]
    assert rt["exit_reason"] == "signal"
    assert rt["exit_ts"] == bars(closes=closes)["ts"].iloc[51]


def test_no_entry_after_the_cutoff():
    risk = RiskManager(capital=10_000, max_position=1.0, no_entry_after=time(15, 30))
    res = run([(date(2026, 12, 22), {"X": bars()})], wish_from({361: 1}), risk, zero_cost())   # 15:31
    assert res.trades.empty
    res = run([(date(2026, 12, 22), {"X": bars()})], wish_from({359: 1}), risk, zero_cost())   # 15:29
    assert len(res.round_trips) == 1


def test_daily_loss_limit_flattens_and_halts():
    closes = np.r_[np.full(30, 100.0), np.linspace(100, 90, 360)]
    risk = RiskManager(capital=10_000, max_position=1.0, max_daily_loss=0.02)
    res = run([(date(2026, 12, 22), {"X": bars(closes=closes)})], wish_from({0: 1}), risk, zero_cost())
    rt = res.round_trips
    assert len(rt) == 1 and rt["exit_reason"].iloc[0] == "daily loss"
    assert res.daily["halted"].iloc[0]
    assert -0.03 < res.daily["ret"].iloc[0] <= -0.02


def test_short_when_allowed():
    closes = 100 - np.arange(390) * 0.01
    risk = RiskManager(capital=10_000, max_position=1.0, long_only=False, no_entry_after=time(16, 0))
    res = run([(date(2026, 12, 22), {"X": bars(closes=closes)})], wish_from({0: -1}), risk, zero_cost())
    assert res.round_trips["direction"].iloc[0] == -1 and res.daily["pnl"].iloc[0] > 0
    long_only = run([(date(2026, 12, 22), {"X": bars(closes=closes)})], wish_from({0: -1}), RISK, zero_cost())
    assert long_only.trades.empty


def test_gross_cap_across_symbols():
    risk = RiskManager(capital=10_000, max_position=0.6, max_gross=1.0, no_entry_after=time(16, 0))
    res = run([(date(2026, 12, 22), {"A": bars(), "B": bars()})], wish_from({0: 1}), risk, zero_cost())
    entries = res.trades[res.trades["reason"] == "entry"]
    assert sorted(entries["qty"]) == [40, 60]                          # 6000 USD, then the 4000 left


def test_equity_carries_and_history_grows():
    seen = []

    def strategy(day, b, hist):
        seen.append(len(hist["X"]))
        return wish_from({0: 1})(day, b, hist)

    days = three_days()
    res = run(days, strategy, RISK, zero_cost())
    assert seen == [0, 1, 2]
    assert (res.daily["start"].iloc[1:].to_numpy() == res.daily["end"].iloc[:-1].to_numpy()).all()
    assert res.equity.index.is_monotonic_increasing


# ---------------------------------------------------------------- data and metrics

def test_load_sessions_skips_days_the_checks_reject(tmp_path):
    for d in ("2026-12-22", "2026-12-23"):
        for s in ("SPY", "AAPL"):
            store.write_parquet(bars(d), store.bars_path(tmp_path, s, pd.Timestamp(d).date()))
    store.write_parquet(bars("2026-12-23").iloc[:300], store.bars_path(tmp_path, "SPY", date(2026, 12, 23)))
    sessions, skipped = load_sessions(tmp_path, ["SPY", "AAPL"])
    assert [d for d, _ in sessions] == [date(2026, 12, 22)]
    assert skipped[0][0] == date(2026, 12, 23) and "SPY" in skipped[0][1]
    sessions, _ = load_sessions(tmp_path, ["SPY", "AAPL"], skip_errors=False)
    assert len(sessions) == 2


def test_max_drawdown():
    assert metrics.max_drawdown(pd.Series([100, 120, 90, 130, 117])) == pytest.approx(0.25)
    assert metrics.max_drawdown(pd.Series(dtype=float)) == 0.0


def test_summary():
    days = three_days()
    s = metrics.summary(run(days, wish_from({0: 1}), RISK, moomoo_basic()))
    assert s["sessions"] == 3 and s["round_trips"] == 3 and s["win_rate"] == 1.0
    assert s["total_return"] > 0 and s["commission"] > 0 and s["turnover"] > 5


def test_attribution_recovers_beta_and_alpha():
    b = pd.Series([0.01, -0.02, 0.005, 0.015, -0.01])
    a = metrics.attribution(2 * b + 0.001, b)
    assert a["beta"] == pytest.approx(2.0) and a["alpha"] == pytest.approx(0.001)
    assert a["correlation"] == pytest.approx(1.0)
    assert math.isnan(metrics.attribution(b[:2], b[:2])["beta"])


def test_walk_forward_windows():
    w = metrics.walk_forward(range(10), train=4, test=2)
    assert w[0] == ([0, 1, 2, 3], [4, 5]) and w[-1] == ([4, 5, 6, 7], [8, 9]) and len(w) == 3
    tests = [d for _, t in w for d in t]
    assert tests == sorted(set(tests))                                  # no overlap


def test_sessions_from_opend_allbars_and_auto(tmp_path):
    from intraday.collect.allbars import ALLBAR_COLUMNS, allbars_path, session_of

    def all_day(day):
        ts = pd.date_range(f"{day} 00:00", periods=1440, freq="1min", tz=NY)
        b = pd.DataFrame({"ts": ts.tz_convert("UTC"), "open": 100.0, "high": 100.1, "low": 99.9,
                          "close": 100.0, "volume": 10})
        b["session"] = session_of(ts.to_series(index=b.index))
        return b[ALLBAR_COLUMNS]

    store.write_parquet(all_day("2026-12-22"), allbars_path(tmp_path, "SPY", date(2026, 12, 22)))
    store.write_parquet(all_day("2026-12-24"), allbars_path(tmp_path, "SPY", date(2026, 12, 24)))
    store.write_parquet(bars("2026-12-23"), store.bars_path(tmp_path, "SPY", date(2026, 12, 23)))
    auto, skipped = load_sessions(tmp_path, ["SPY"])
    assert [d for d, _ in auto] == [date(2026, 12, d) for d in (22, 23, 24)] and not skipped
    lengths = {d: len(b["SPY"]) for d, b in auto}
    assert lengths[date(2026, 12, 22)] == 390 and lengths[date(2026, 12, 24)] == 210     # early close
    assert [d for d, _ in load_sessions(tmp_path, ["SPY"], source="bars")[0]] == [date(2026, 12, 23)]
    assert len(load_sessions(tmp_path, ["SPY"], source="allbars")[0]) == 2
    with pytest.raises(ValueError):
        load_sessions(tmp_path, ["SPY"], source="nope")


def test_a_bar_whose_high_and_low_miss_the_close_is_repaired_on_loading(tmp_path):
    b = bars("2026-12-22")
    b.loc[0, ["open", "high", "low", "close"]] = [161.83, 161.83, 161.83, 163.32]   # XOM, 2026-09-17
    store.write_parquet(b, store.bars_path(tmp_path, "SPY", date(2026, 12, 22)))
    sessions, skipped = load_sessions(tmp_path, ["SPY"])
    assert not skipped and len(sessions) == 1
    first = sessions[0][1]["SPY"].iloc[0]
    assert (first["open"], first["high"], first["low"], first["close"]) == (161.83, 163.32, 161.83, 163.32)
