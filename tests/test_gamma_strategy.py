from datetime import date, time

import numpy as np
import pandas as pd
import pytest

from intraday import store
from intraday.backtest import RiskManager, run
from intraday.backtest.costs import zero_cost
from intraday.strategies import ORB, GammaRegime, VWAPRevert
from intraday.strategies.gamma import gamma_by_snapshot, regime_at

NY = "America/New_York"
DAY = date(2026, 12, 22)
RISK = RiskManager(capital=10_000, max_position=1.0, risk_per_trade=1.0, max_daily_loss=0.5,
                   no_entry_after=time(16, 0))


def at(hhmm, day="2026-12-22"):
    return pd.Timestamp(f"{day} {hhmm}", tz=NY).tz_convert("UTC")


def bars(closes, day="2026-12-22"):
    closes = np.asarray(closes, float)
    ts = pd.date_range(f"{day} 09:30", periods=len(closes), freq="1min", tz=NY).tz_convert("UTC")
    opens = np.r_[closes[0], closes[:-1]]
    return pd.DataFrame({"ts": ts, "open": opens, "high": np.maximum(opens, closes),
                         "low": np.minimum(opens, closes), "close": closes, "volume": 1000})


RALLY = np.r_[np.tile([99.0, 101.0, 100.0], 5), np.linspace(100.5, 110, 375)]


# ---------------------------------------------------------------- the regime over time

def test_regime_uses_only_earlier_snapshots():
    gamma = pd.Series([5.0, -3.0], index=pd.DatetimeIndex([at("10:00"), at("11:00")]))
    times = [at("09:59"), at("10:00"), at("10:30"), at("10:59"), at("11:00"), at("15:00")]
    assert list(regime_at(times, gamma)) == [0, 1, 1, 1, -1, -1]
    assert list(regime_at(times, pd.Series(dtype=float))) == [0] * 6


# ---------------------------------------------------------------- choosing between the strategies

def wish(targets, stop=1.0):
    t = np.asarray(targets, float)
    return pd.DataFrame({"target": t, "stop": np.where(t != 0, stop, np.nan)})


def test_combine_follows_the_regime_when_flat():
    reg = np.array([-1, -1, -1, 1, 1, 1])
    trend = wish([0, 1, 1, 1, 1, 0], stop=90)
    revert = wish([1, 1, 0, 0, 1, 1], stop=95)
    out = GammaRegime.combine(reg, trend, revert, 6)
    # short gamma: the breakout's entry at row 1 is taken and kept after the regime flips at row 3
    assert list(out["target"]) == [0, 1, 1, 1, 1, 0]
    assert out["stop"].iloc[1] == 90


def test_combine_switches_after_an_exit():
    reg = np.array([1, 1, 1, -1, -1, -1])
    trend = wish([0, 0, 0, 0, 1, 1], stop=90)
    revert = wish([1, 1, 0, 0, 0, 0], stop=95)
    out = GammaRegime.combine(reg, trend, revert, 6)
    assert list(out["target"]) == [1, 1, 0, 0, 1, 1]
    assert list(out["stop"].dropna()) == [95, 95, 90, 90]


def test_combine_as_a_filter():
    reg = np.array([1, 1, 1, 1])
    trend = wish([1, 1, 1, 1])
    assert (GammaRegime.combine(reg, trend, None, 4)["target"] == 0).all()     # breakout needs gamma < 0
    assert (GammaRegime.combine(-reg, trend, None, 4)["target"] == 1).all()
    assert (GammaRegime.combine(np.zeros(4), trend, trend, 4)["target"] == 0).all()   # unknown: no trade


# ---------------------------------------------------------------- with real chains (needs optlib)

def chain(snap, oi_call, oi_put, spot=100.0):
    optlib = pytest.importorskip("optlib")
    rows = []
    for e in ("2026-12-31", "2027-01-08"):
        T = (pd.Timestamp(e + " 16:00", tz=NY) - snap).total_seconds() / (365 * 24 * 3600)
        for K in np.arange(90, 111, 1.0):
            for kind, oi in (("C", oi_call), ("P", oi_put)):
                ot = optlib.OptionType.Call if kind == "C" else optlib.OptionType.Put
                spec = optlib.OptionSpec(ot, optlib.ExerciseStyle.European, float(K), T)
                p = optlib.bs_price(spec, optlib.MarketData(spot, 0.04, 0.01, 0.2)).price
                rows.append(dict(snapshot_ts=snap, asof=snap, expiry=pd.Timestamp(e), T=T, strike=float(K),
                                 type=kind, bid=p, ask=p, mid=p, last=p, volume=10, open_interest=oi,
                                 implied_vol=0.2, contract=f"{e}{kind}{K}", last_trade_ts=snap, spot=spot))
    return pd.DataFrame(rows)[store.CHAIN_COLUMNS]


def write_chain(root, hhmm, oi_call, oi_put):
    snap = at(hhmm)
    store.write_parquet(chain(snap, oi_call, oi_put), store.chain_path(root, "SPY", snap))


def test_gamma_by_snapshot_signs(tmp_path):
    write_chain(tmp_path, "09:40", 1000, 0)          # calls only: dealers long gamma
    write_chain(tmp_path, "10:10", 0, 1000)          # puts only: dealers short gamma
    g = gamma_by_snapshot(tmp_path, "SPY", DAY)
    assert list(g.index) == [at("09:40"), at("10:10")]
    assert g.iloc[0] > 0 > g.iloc[1]
    assert gamma_by_snapshot(tmp_path, "SPY", date(2026, 12, 23)).empty


def test_breakout_traded_only_in_short_gamma(tmp_path):
    write_chain(tmp_path, "09:40", 0, 1000)
    sessions = [(DAY, {"SPY": bars(RALLY), "X": bars(RALLY)})]
    res = run(sessions, GammaRegime(str(tmp_path), revert=None), RISK, zero_cost())
    plain = run(sessions, ORB(), RISK, zero_cost())
    assert len(res.round_trips) == 1
    pd.testing.assert_frame_equal(res.round_trips, plain.round_trips)


def test_nothing_traded_without_snapshots_or_in_the_wrong_regime(tmp_path):
    sessions = [(DAY, {"SPY": bars(RALLY), "X": bars(RALLY)})]
    assert run(sessions, GammaRegime(str(tmp_path), revert=None), RISK, zero_cost()).trades.empty
    write_chain(tmp_path, "09:40", 1000, 0)          # long gamma: no breakouts
    assert run(sessions, GammaRegime(str(tmp_path), revert=None), RISK, zero_cost()).trades.empty


def test_previous_day_snapshot_covers_the_open(tmp_path):
    for d in ("2026-12-21", "2026-12-22"):
        store.write_parquet(bars(RALLY, d), store.bars_path(tmp_path, "SPY", pd.Timestamp(d).date()))
    snap = pd.Timestamp("2026-12-21 15:50", tz=NY).tz_convert("UTC")
    store.write_parquet(chain(snap, 0, 1000), store.chain_path(tmp_path, "SPY", snap))
    ts = bars(RALLY)["ts"]
    assert (GammaRegime(str(tmp_path)).regime(DAY, ts) == 0).all()
    assert (GammaRegime(str(tmp_path), use_previous_day=True).regime(DAY, ts) == -1).all()


def test_vwap_side_used_in_long_gamma(tmp_path):
    write_chain(tmp_path, "09:31", 1000, 0)
    calm = 100 + 0.3 * np.sin(2 * np.pi * np.arange(60) / 20)
    dip = np.r_[calm, np.linspace(100, 99.3, 6)[1:], np.linspace(99.3, 100.3, 40), np.full(285, 100.3)]
    sessions = [(DAY, {"SPY": bars(dip), "X": bars(dip)})]
    res = run(sessions, GammaRegime(str(tmp_path)), RISK, zero_cost())
    plain = run(sessions, VWAPRevert(), RISK, zero_cost())
    assert len(res.round_trips) == 1
    pd.testing.assert_frame_equal(res.round_trips, plain.round_trips)
