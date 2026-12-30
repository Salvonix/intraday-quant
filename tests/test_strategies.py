import math
from datetime import date, time

import numpy as np
import pandas as pd
import pytest

from intraday import signals, store
from intraday.backtest import RiskManager, run
from intraday.backtest.costs import zero_cost
from intraday.strategies import ORB, Hold, VWAPRevert
from intraday.strategies import __main__ as cli
from intraday.strategies.evaluate import compare

NY = "America/New_York"
RISK = RiskManager(capital=10_000, max_position=1.0, risk_per_trade=1.0, max_daily_loss=0.5,
                   no_entry_after=time(16, 0))


def bars(closes, day="2026-12-22", volume=1000):
    closes = np.asarray(closes, float)
    ts = pd.date_range(f"{day} 09:30", periods=len(closes), freq="1min", tz=NY).tz_convert("UTC")
    opens = np.r_[closes[0], closes[:-1]]
    return pd.DataFrame({"ts": ts, "open": opens, "high": np.maximum(opens, closes),
                         "low": np.minimum(opens, closes), "close": closes, "volume": volume})


def path(after, start=100.0):
    """15 minutes swinging between 99 and 101, then ``after`` (the rest of the session)."""
    rng = np.tile([99.0, 101.0, 100.0], 5)
    after = np.r_[after, np.full(max(375 - len(after), 0), after[-1])]
    return np.r_[rng, after][:390]


RALLY = path(np.linspace(100.5, 110, 375))          # breaks out at 101.x and keeps going
FADE = path(np.r_[np.linspace(100.5, 101.5, 10), np.linspace(101.5, 98, 365)])  # breaks out, then fails


def test_breakout_entry_stop_and_target():
    w = ORB(reward=2.0).wishes(bars(RALLY), [])
    first = int(np.argmax(w["target"].to_numpy() != 0))
    assert first >= 15 and RALLY[first] > 101 and RALLY[first - 1] <= 101    # first close above the range
    assert (w["target"].iloc[:first] == 0).all()
    assert w["stop"].iloc[first] == 99.0                                          # the range low
    take = RALLY[first] + 2 * (RALLY[first] - 99.0)
    hit = int(np.argmax(RALLY >= take))
    assert (w["target"].iloc[first:hit] == 1).all() and (w["target"].iloc[hit:] == 0).all()


def test_hold_to_close_and_mid_stop():
    w = ORB(reward=math.inf).wishes(bars(RALLY), [])
    assert w["target"].iloc[-1] == 1
    assert ORB(stop="mid").wishes(bars(RALLY), [])["stop"].dropna().iloc[0] == 100.0


def test_long_only_by_default_and_short_with_both():
    down = path(np.linspace(99.5, 92, 375))
    assert (ORB().wishes(bars(down), [])["target"] == 0).all()
    w = ORB(sides="both").wishes(bars(down), [])
    assert (w["target"] == -1).any() and w["stop"].dropna().iloc[0] == 101.0


def test_wide_range_filter():
    assert (ORB(max_width=0.01).wishes(bars(RALLY), [])["target"] == 0).all()     # range is 2% wide
    assert (ORB(max_width=0.03).wishes(bars(RALLY), [])["target"] != 0).any()


def test_relative_volume_filter():
    busy_history = [bars(RALLY, "2026-12-21", volume=5000)]
    assert (ORB(min_rvol=1.5).wishes(bars(RALLY), busy_history)["target"] == 0).all()
    quiet_history = [bars(RALLY, "2026-12-21", volume=200)]
    assert (ORB(min_rvol=1.5).wishes(bars(RALLY), quiet_history)["target"] != 0).any()


def test_market_filter_follows_spy():
    up = {"SPY": bars(RALLY), "AAPL": bars(RALLY)}
    down = {"SPY": bars(path(np.linspace(99.5, 92, 375))), "AAPL": bars(RALLY)}
    assert (ORB(with_market=True)(None, up, {})["AAPL"]["target"] != 0).any()
    assert (ORB(with_market=True)(None, down, {})["AAPL"]["target"] == 0).all()
    assert "SPY" not in ORB()(None, up, {})                                         # the market is not traded


def test_no_look_ahead():
    """Wishes up to minute k do not depend on prices after k."""
    base = bars(FADE)
    full = ORB().wishes(base, [])
    for k in (20, 60, 200):
        changed = base.copy()
        changed.loc[k + 1:, ["open", "high", "low", "close"]] *= 1.3
        assert full.iloc[:k + 1].equals(ORB().wishes(changed, []).iloc[:k + 1])


def test_backtest_wins_on_a_rally_and_stops_on_a_fade():
    win = run([(date(2026, 12, 22), {"SPY": bars(RALLY), "X": bars(RALLY)})], ORB(), RISK, zero_cost())
    assert win.round_trips["exit_reason"].iloc[0] == "signal" and win.daily["pnl"].iloc[0] > 0
    loss = run([(date(2026, 12, 22), {"SPY": bars(FADE), "X": bars(FADE)})], ORB(), RISK, zero_cost())
    rt = loss.round_trips.iloc[0]
    assert rt["exit_reason"] == "stop" and rt["exit_price"] == pytest.approx(99.0)


def test_hold_benchmark():
    w = Hold("SPY")(None, {"SPY": bars(RALLY)}, {})
    assert (w["SPY"]["target"] == 1).all()
    assert Hold("QQQ")(None, {"SPY": bars(RALLY)}, {}) == {}


def test_compare_table():
    sessions = [(date(2026, 12, d), {"SPY": bars(RALLY, f"2026-12-{d}"), "X": bars(RALLY, f"2026-12-{d}")})
                for d in (21, 22, 23)]
    t = compare(sessions, {"hold": Hold(), "orb": ORB()}, RISK)
    assert list(t.index) == ["hold", "orb"] and t.loc["orb", "round_trips"] == 3
    assert (t["gross_return"] >= t["total_return"]).all()               # costs only take away


def test_cli(tmp_path, capsys):
    for d in ("2026-12-21", "2026-12-22"):
        for s in ("SPY", "QQQ", "IWM", "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "TSLA", "AMD", "JPM",
                  "XOM"):
            store.write_parquet(bars(RALLY, d), store.bars_path(tmp_path, s, pd.Timestamp(d).date()))
    assert cli.main(["--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "2 sessions" in out and "ORB 15m, 2R" in out and "hold SPY" in out
    assert cli.main(["--root", str(tmp_path / "empty")]) == 1


# ---------------------------------------------------------------- VWAP mean reversion

def dip(depth=0.7, recover=True):
    """An hour swinging slowly 0.3 either side of 100 (within 1.5σ), a dip of ``depth``, then back
    above 100 or further down."""
    calm = 100 + 0.3 * np.sin(2 * np.pi * np.arange(60) / 20)
    down = np.linspace(100, 100 - depth, 6)[1:]
    after = np.linspace(100 - depth, 100.3, 40) if recover else np.linspace(100 - depth, 100 - 4 * depth, 40)
    return np.r_[calm, down, after, np.full(390 - 105, after[-1])]


def test_vwap_revert_buys_the_stretch_and_sells_at_vwap():
    b = bars(dip())
    w = VWAPRevert().wishes(b)
    z = signals.vwap_zscore(b, 30)["vwap_z"].to_numpy()
    first = int(np.argmax(w["target"].to_numpy() != 0))
    assert z[first] <= -2.0 and (z[30:first] > -2.0).all()                 # the first close 2σ below
    zs = signals.vwap_zscore(b, 30)
    assert w["stop"].iloc[first] == pytest.approx(zs["vwap"].iloc[first] - 3.5 * zs["vwap_std"].iloc[first])
    back = first + 1 + int(np.argmax(z[first + 1:] >= 0))
    assert (w["target"].iloc[first:back] == 1).all() and (w["target"].iloc[back:] == 0).all()


def test_vwap_revert_backtest_profit_and_stop():
    win = run([(date(2026, 12, 22), {"SPY": bars(dip()), "X": bars(dip())})], VWAPRevert(), RISK, zero_cost())
    assert win.round_trips["exit_reason"].iloc[0] == "signal" and win.daily["pnl"].iloc[0] > 0
    lose = run([(date(2026, 12, 22), {"SPY": bars(dip()), "X": bars(dip(1.0, recover=False))})], VWAPRevert(),
               RISK, zero_cost())
    assert lose.round_trips["exit_reason"].iloc[0] == "stop"


def test_vwap_revert_filters_and_cutoffs():
    assert (VWAPRevert(max_z=2.0).wishes(bars(dip(depth=10)))["target"] == 0).all()      # a crash, skipped
    assert (VWAPRevert(last_entry_minute=60).wishes(bars(dip()))["target"] == 0).all()   # dip comes later
    spy_down = bars(path(np.linspace(99.5, 92, 375)))
    w = VWAPRevert(with_market=True)(None, {"SPY": spy_down, "X": bars(dip())}, {})
    assert (w["X"]["target"] == 0).all()
    assert (VWAPRevert()(None, {"SPY": spy_down, "X": bars(dip())}, {})["X"]["target"] != 0).any()


def test_vwap_revert_short_side():
    up = 200 - dip()                                   # a spike above VWAP
    assert not (VWAPRevert().wishes(bars(up))["target"] == -1).any()
    assert (VWAPRevert(sides="both").wishes(bars(up))["target"] == -1).any()


def test_vwap_revert_no_look_ahead():
    base = bars(dip())
    full = VWAPRevert().wishes(base)
    for k in (40, 75, 150):
        changed = base.copy()
        changed.loc[k + 1:, ["open", "high", "low", "close"]] *= 0.9
        changed.loc[k + 1:, "volume"] = 7
        assert full.iloc[:k + 1].equals(VWAPRevert().wishes(changed).iloc[:k + 1])


# ---------------------------------------------------------------- walk-forward selection

def test_walk_forward_picks_on_train_and_judges_on_test():
    from intraday.strategies.evaluate import FLAT, out_of_sample_table, walk_forward

    days = pd.bdate_range("2026-11-02", periods=30).date
    good_then_bad = pd.Series([0.01] * 20 + [-0.04] * 10, index=days)
    steady = pd.Series([0.001] * 30, index=days)
    quiet = pd.Series([0.0] * 29 + [0.5], index=days)                  # traded once: never chosen
    rets = {"a": good_then_bad, "b": steady, "quiet": quiet}
    windows, oos = walk_forward(rets, train=20, test=5)
    assert list(windows["chosen"]) == ["a", "b"]                       # a won 20..., then lost its lead
    assert len(oos) == 10 and oos.index.is_monotonic_increasing
    assert windows["test_return"].iloc[0] == pytest.approx(0.96 ** 5 - 1)
    t = out_of_sample_table(rets, oos)
    assert t.index[0] == "walk-forward selection" and FLAT not in t.index
    losers = {"x": pd.Series([-0.01] * 30, index=days)}
    w, o = walk_forward(losers, train=20, test=5)
    assert set(w["chosen"]) == {FLAT} and (o == 0).all()               # all lost: stay out
