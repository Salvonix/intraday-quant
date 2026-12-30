import numpy as np
import pandas as pd
import pytest

from intraday import signals


def session(day="2026-12-22", minutes=390, close=None, volume=None):
    ts = pd.date_range(f"{day} 09:30", periods=minutes, freq="1min", tz="America/New_York")
    close = np.asarray(close if close is not None else 100 + np.arange(minutes) * 0.01, float)
    volume = np.asarray(volume if volume is not None else np.full(minutes, 1000), float)
    return pd.DataFrame({"ts": ts.tz_convert("UTC"), "open": close, "high": close + 0.05,
                         "low": close - 0.05, "close": close, "volume": volume})


def random_session(seed=1, day="2026-12-22", minutes=390):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.001, minutes)))
    bars = session(day, minutes, close, rng.integers(100, 5000, minutes))
    bars["open"] = np.r_[close[0], close[:-1]]
    bars["high"] = np.maximum(bars["open"], close) * (1 + rng.uniform(0, 0.0005, minutes))
    bars["low"] = np.minimum(bars["open"], close) * (1 - rng.uniform(0, 0.0005, minutes))
    return bars


SESSION_SIGNALS = {
    "vwap": signals.vwap,
    "vwap_distance": signals.vwap_distance,
    "vwap_z": lambda b: signals.vwap_zscore(b)["vwap_z"],
    "opening_range": lambda b: signals.opening_range(b)["or_high"],
    "breakout": signals.breakout,
    "session_return": signals.session_return,
    "realized_vol": signals.realized_vol,
    "relative_volume": lambda b: signals.relative_volume(b, [random_session(2), random_session(3)]),
    "regime": lambda b: signals.regime(b)["trend"],
}


@pytest.mark.parametrize("name", sorted(SESSION_SIGNALS))
def test_no_look_ahead(name):
    """Changing the bars after minute k must not change any value up to minute k."""
    fn = SESSION_SIGNALS[name]
    bars = random_session()
    before = fn(bars)
    for k in (0, 14, 15, 100, 388):
        later = bars.copy()
        cols = ["open", "high", "low", "close"]
        later.loc[k + 1:, cols] = later.loc[k + 1:, cols] * 1.10
        later.loc[k + 1:, "volume"] = later.loc[k + 1:, "volume"] * 7
        after = fn(later)
        pd.testing.assert_series_equal(before.iloc[: k + 1], after.iloc[: k + 1], check_names=False)


def test_vwap_by_hand():
    bars = session(minutes=3, close=[10.0, 11.0, 12.0], volume=[100, 300, 0])
    typical = (bars["high"] + bars["low"] + bars["close"]) / 3
    expected_second = (typical[0] * 100 + typical[1] * 300) / 400
    v = signals.vwap(bars)
    assert v[0] == pytest.approx(typical[0])
    assert v[1] == pytest.approx(expected_second)
    assert v[2] == pytest.approx(expected_second)           # a bar with no volume changes nothing
    assert signals.vwap_distance(bars)[1] == pytest.approx(11.0 / expected_second - 1)


def test_vwap_before_any_volume_is_the_typical_price():
    bars = session(minutes=2, close=[10.0, 11.0], volume=[0, 0])
    assert signals.vwap(bars)[1] == pytest.approx(11.0)


def test_opening_range_known_after_its_last_minute():
    close = np.r_[100 + np.arange(15) * 0.1, np.full(375, 100.5)]
    rng = signals.opening_range(session(close=close), minutes=15)
    assert rng["or_high"].iloc[:14].isna().all()
    assert rng["or_high"].iloc[14] == pytest.approx(101.4 + 0.05)
    assert rng["or_low"].iloc[14] == pytest.approx(100.0 - 0.05)
    assert rng["or_width"].iloc[200] == pytest.approx(1.5 / 100.7)


def test_breakout_direction():
    close = np.r_[np.full(15, 100.0), 99.0, 100.0, 101.0, np.full(372, 100.0)]
    b = signals.breakout(session(close=close), minutes=15)
    assert list(b.iloc[14:18]) == [0, -1, 0, 1]
    assert (b.iloc[:14] == 0).all()


def test_relative_volume():
    history = [session("2026-12-18", volume=np.full(390, 1000)),
               session("2026-12-19", volume=np.full(390, 3000))]
    today = session(volume=np.full(390, 4000))                  # twice the 2000 average
    rv = signals.relative_volume(today, history)
    assert rv.iloc[0] == pytest.approx(2.0) and rv.iloc[389] == pytest.approx(2.0)
    early = session("2026-12-24", minutes=210, volume=np.full(210, 2000))
    assert np.isnan(signals.relative_volume(today, [early]).iloc[300])   # no history after 12:59
    assert signals.relative_volume(today, []).isna().all()


def test_realized_vol_matches_a_known_volatility():
    rng = np.random.default_rng(7)
    sigma_minute = 0.2 / np.sqrt(252 * 390)                      # 20% a year
    close = 100 * np.exp(np.cumsum(rng.normal(0, sigma_minute, 390)))
    rv = signals.realized_vol(session(close=close), window=300)
    assert rv.iloc[:300].isna().all()
    assert rv.iloc[-1] == pytest.approx(0.2, rel=0.12)


def test_daily_bars_gap_and_atr():
    days = {f"2026-12-{d:02d}": None for d in (15, 16, 17, 18)}
    sessions = {}
    for k, d in enumerate(days):
        close = np.full(390, 100.0 + k)
        bars = session(d, close=close)
        bars.loc[100, "high"] = 102.0 + k                       # range 102+k - (99.95+k) = 2.05
        sessions[pd.Timestamp(d).date()] = bars
    daily = signals.daily_bars(sessions)
    assert list(daily["close"]) == [100.0, 101.0, 102.0, 103.0]
    g = signals.gap(daily)
    # each day opens at 100 + k, one above the previous close
    assert np.isnan(g.iloc[0]) and g.iloc[1] == pytest.approx(1 / 100.0)
    a = signals.atr(daily, n=3)
    assert a.iloc[:2].isna().all()
    # true ranges: day 0 high - low = 2.05; later days |high - previous close| = 3.0 is larger
    assert a.iloc[2] == pytest.approx((2.05 + 3.0 + 3.0) / 3 / 102.0)


def test_regime():
    close = np.r_[np.full(15, 100.0), np.linspace(100.1, 102, 375)]
    r = signals.regime(session(close=close))
    assert r["trend"].iloc[10] == 0                              # opening range not known yet
    assert r["trend"].iloc[-1] == 1                              # above VWAP and above the range
    assert r["session_return"].iloc[-1] == pytest.approx(0.02)


def test_vwap_zscore_matches_a_direct_computation():
    b = random_session(5)
    out = signals.vwap_zscore(b, min_bars=30)
    assert out["vwap_z"].iloc[:29].isna().all() and out["vwap_z"].iloc[29:].notna().all()
    k = 200
    typ = ((b["high"] + b["low"] + b["close"]) / 3).iloc[:k + 1].to_numpy()
    w = b["volume"].iloc[:k + 1].to_numpy(float)
    mean = np.average(typ, weights=w)
    std = np.sqrt(np.average((typ - mean) ** 2, weights=w))
    assert out["vwap"].iloc[k] == pytest.approx(mean)
    assert out["vwap_std"].iloc[k] == pytest.approx(std)
    assert out["vwap_z"].iloc[k] == pytest.approx((b["close"].iloc[k] - mean) / std)
