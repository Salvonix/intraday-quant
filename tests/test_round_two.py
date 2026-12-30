import math
from datetime import date, time

import numpy as np
import pandas as pd
import pytest

from intraday.backtest import RiskManager, run
from intraday.backtest.costs import zero_cost
from intraday.collect.allbars import ALLBAR_COLUMNS, allbars_path, session_of
from intraday.store import write_parquet
from intraday.strategies import Gap, IntradayMomentum, QuietBreakout, RelativeStrength
from intraday.strategies.gap import premarket_rvol

NY = "America/New_York"
DAY = date(2026, 12, 22)
RISK = RiskManager(capital=10_000, max_position=1.0, risk_per_trade=1.0, max_daily_loss=0.5,
                   no_entry_after=time(15, 30))


def bars(closes, day="2026-12-22", first_open=None, volume=1000):
    closes = np.asarray(closes, float)
    ts = pd.date_range(f"{day} 09:30", periods=len(closes), freq="1min", tz=NY).tz_convert("UTC")
    opens = np.r_[closes[0] if first_open is None else first_open, closes[:-1]]
    return pd.DataFrame({"ts": ts, "open": opens, "high": np.maximum(opens, closes),
                         "low": np.minimum(opens, closes), "close": closes, "volume": volume})


def yesterday(close=100.0, day="2026-12-21"):
    return bars(np.full(390, close), day)


# ---------------------------------------------------------------- gaps

def test_gap_and_go_buys_a_holding_gap_up_and_ignores_small_gaps():
    up = np.r_[np.linspace(103, 103.5, 10), np.linspace(103.5, 106, 380)]      # opens +3%, keeps going
    w = Gap("go", 0.02).wishes(bars(up), 100.0)
    assert (w["target"].iloc[:5] == 0).all() and (w["target"].iloc[5:] == 1).all()
    assert w["stop"].iloc[5] == pytest.approx(bars(up)["low"].iloc[:6].min())
    assert (Gap("go", 0.05).wishes(bars(up), 100.0)["target"] == 0).all()     # gap under 5%
    fading = np.r_[np.linspace(103, 102, 10), np.full(380, 102.0)]
    assert (Gap("go", 0.02).wishes(bars(fading), 100.0)["target"] == 0).all()  # below its first price


def test_gap_fade_buys_a_bouncing_gap_down_and_exits_at_the_fill():
    down = np.r_[np.linspace(97, 96.5, 3), np.linspace(96.6, 100.5, 100), np.full(287, 100.5)]
    w = Gap("fade", 0.02).wishes(bars(down), 100.0)
    first = int(np.argmax(w["target"].to_numpy() != 0))
    assert first == 5
    filled = int(np.argmax(down >= 100.0))
    assert (w["target"].iloc[first:filled] == 1).all() and (w["target"].iloc[filled:] == 0).all()
    assert not (Gap("fade", 0.02).wishes(bars(200 - down), 100.0)["target"] != 0).any()   # long only
    assert (Gap("fade", 0.02, sides="both").wishes(bars(200 - down), 100.0)["target"] == -1).any()


def test_gap_backtest_uses_the_previous_close(tmp_path):
    up = np.r_[np.linspace(103, 103.5, 10), np.linspace(103.5, 106, 380)]
    sessions = [(date(2026, 12, 21), {"SPY": yesterday(), "X": yesterday()}),
                (DAY, {"SPY": bars(np.full(390, 100.0)), "X": bars(up)})]
    res = run(sessions, Gap("go", 0.02), RISK, zero_cost())
    assert len(res.round_trips) == 1 and res.round_trips["pnl"].iloc[0] > 0


def all_day(day, pre_volume):
    ts = pd.date_range(f"{day} 00:00", periods=1440, freq="1min", tz=NY)
    b = pd.DataFrame({"ts": ts.tz_convert("UTC"), "open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0,
                      "volume": 1})
    b["session"] = session_of(ts.to_series(index=b.index))
    b.loc[b["session"] == "pre", "volume"] = pre_volume
    return b[ALLBAR_COLUMNS]


def test_premarket_relative_volume(tmp_path):
    days = pd.bdate_range("2026-12-08", "2026-12-22").date
    for d in days:
        write_parquet(all_day(str(d), 30 if d == days[-1] else 10), allbars_path(tmp_path, "X", d))
    assert premarket_rvol(tmp_path, "X", days[-1]) == pytest.approx(3.0)
    assert math.isnan(premarket_rvol(tmp_path, "X", date(2026, 12, 23)))
    assert math.isnan(premarket_rvol(None, "X", days[-1]))
    up = np.r_[np.linspace(103, 103.5, 10), np.linspace(103.5, 106, 380)]
    bars_today = {"SPY": bars(np.full(390, 100.0)), "X": bars(up)}
    hist = {"X": [yesterday()], "SPY": [yesterday()]}
    assert (Gap("go", 0.02, min_pre_rvol=2.0, root=str(tmp_path))(days[-1], bars_today, hist)["X"]["target"]
            != 0).any()
    assert (Gap("go", 0.02, min_pre_rvol=4.0, root=str(tmp_path))(days[-1], bars_today, hist)["X"]["target"]
            == 0).all()


# ---------------------------------------------------------------- relative strength, momentum

def test_relative_strength_buys_the_leader_at_10_30():
    flat = np.full(390, 100.0)
    strong = np.r_[np.linspace(100, 102, 61), np.full(329, 102.0)]
    mild = np.r_[np.linspace(100, 100.3, 61), np.full(329, 100.3)]
    session = {"SPY": bars(flat), "AAPL": bars(strong), "MSFT": bars(mild)}
    hist = {s: [yesterday()] for s in session}
    w = RelativeStrength()(DAY, session, hist)
    assert (w["AAPL"]["target"].iloc[60:] == 1).all() and (w["AAPL"]["target"].iloc[:60] == 0).all()
    assert (w["MSFT"]["target"] == 0).all()                       # +0.3% is under the 0.5% threshold
    sector = {"XLK": bars(np.r_[np.linspace(100, 102.5, 61), np.full(329, 102.5)])}
    w2 = RelativeStrength()(DAY, session | sector, hist | {"XLK": [yesterday()]})
    assert (w2["AAPL"]["target"] == 0).all()                      # its sector did better


def test_intraday_momentum_last_half_hour():
    morning_up = np.r_[np.linspace(100, 101, 30), np.full(360, 101.0)]
    w = IntradayMomentum()(DAY, {"SPY": bars(morning_up)}, {"SPY": [yesterday()]})
    assert (w["SPY"]["target"].iloc[359:] == 1).all() and (w["SPY"]["target"].iloc[:359] == 0).all()
    quiet = np.full(390, 100.2)
    assert (IntradayMomentum()(DAY, {"SPY": bars(quiet)}, {"SPY": [yesterday()]})["SPY"]["target"] == 0).all()
    res = run([(date(2026, 12, 21), {"SPY": yesterday()}), (DAY, {"SPY": bars(morning_up)})],
              IntradayMomentum(), RISK, zero_cost())
    assert len(res.round_trips) == 1                    # entered at 15:30, the risk manager's last minute
    assert res.round_trips["entry_ts"].iloc[0].tz_convert(NY).strftime("%H:%M") == "15:30"


# ---------------------------------------------------------------- quiet breakout

def history_days(n, quiet_last):
    out = []
    for i, d in enumerate(pd.bdate_range("2026-11-20", periods=n).date):
        rng = 0.5 if (quiet_last and i == n - 1) else 2.0
        c = np.r_[np.full(195, 100.0 + rng / 2), np.full(195, 100.0 - rng / 2)]
        out.append(bars(c, str(d)))
    return out


def test_quiet_breakout_needs_a_narrow_yesterday():
    q = QuietBreakout()
    assert q.symbol_ok(history_days(20, quiet_last=True))
    assert not q.symbol_ok(history_days(20, quiet_last=False))
    assert not q.symbol_ok(history_days(5, quiet_last=True))      # not enough history for the ATR
    assert QuietBreakout(max_range_ratio=None).symbol_ok([])


def test_expected_move_filter_skips_days_without_a_snapshot(tmp_path):
    q = QuietBreakout(max_range_ratio=None, min_expected_move=0.008, root=str(tmp_path))
    assert not q.day_ok(DAY)
    assert q(DAY, {"SPY": bars(np.full(390, 100.0))}, {}) == {}
