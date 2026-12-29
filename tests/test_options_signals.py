import math

import numpy as np
import pandas as pd
import pytest

optlib = pytest.importorskip("optlib")

from intraday import options_signals as osig  # noqa: E402
from intraday.store import CHAIN_COLUMNS  # noqa: E402

NY = "America/New_York"
SNAP = pd.Timestamp("2026-12-29 15:00", tz=NY).tz_convert("UTC")      # Tuesday, 60 minutes before the close
EXPIRIES = ("2026-12-31", "2027-01-08", "2027-01-15")


def bs(kind, K, T, S, r, q, sigma):
    ot = optlib.OptionType.Call if kind == "C" else optlib.OptionType.Put
    spec = optlib.OptionSpec(ot, optlib.ExerciseStyle.European, K, T)
    res = optlib.bs_price(spec, optlib.MarketData(S, r, q, sigma))
    return res.price


def make_chain(spot=100.0, sigma=0.20, r=0.04, q=0.01, oi_call=1000, oi_put=1000, expiries=EXPIRIES,
               strikes=None, snap=SNAP):
    """A chain priced by Black-Scholes at one flat vol, with T on the collector's calendar convention."""
    strikes = np.arange(90, 111, 1.0) if strikes is None else strikes
    rows = []
    for e in expiries:
        close = pd.Timestamp(e + " 16:00", tz=NY)
        T = (close - snap).total_seconds() / (365 * 24 * 3600)
        for K in strikes:
            for kind, oi in (("C", oi_call), ("P", oi_put)):
                p = bs(kind, float(K), T, spot, r, q, sigma)
                rows.append(dict(snapshot_ts=snap, asof=snap, expiry=pd.Timestamp(e), T=T, strike=float(K),
                                 type=kind, bid=p, ask=p, mid=p, last=p, volume=10, open_interest=oi,
                                 implied_vol=sigma, contract=f"X{e}{kind}{K}", last_trade_ts=snap, spot=spot))
    return pd.DataFrame(rows)[CHAIN_COLUMNS]


# ---------------------------------------------------------------- trading time

def test_trading_minutes_full_and_partial_sessions():
    day = lambda h: pd.Timestamp(f"2026-12-22 {h}", tz=NY)  # noqa: E731
    assert osig.trading_minutes_until(day("09:30"), day("16:00")) == 390
    assert osig.trading_minutes_until(day("08:00"), day("10:00")) == 30       # pre-market not counted
    assert osig.trading_minutes_until(day("15:00"), pd.Timestamp("2026-12-23 10:30", tz=NY)) == 120
    assert osig.trading_minutes_until(day("16:00"), day("09:30")) == 0


def test_trading_minutes_skip_weekends_holidays_and_early_closes():
    start = pd.Timestamp("2026-12-24 09:30", tz=NY)            # early close (13:00), then Christmas, weekend
    end = pd.Timestamp("2026-12-28 16:00", tz=NY)
    assert osig.trading_minutes_until(start, end) == 210 + 390


def test_trading_years_to_expiry_close():
    assert osig.trading_years(SNAP, "2026-12-31") * osig.MINUTES_PER_YEAR == pytest.approx(60 + 390 + 390)


def test_minutes_to_close():
    assert osig.minutes_to_close(SNAP) == pytest.approx(60)
    assert osig.minutes_to_close(pd.Timestamp("2026-12-26 12:00", tz=NY)) == 0      # Saturday


# ---------------------------------------------------------------- implied volatility

def test_parity_forward_and_carry():
    chain = make_chain()
    for T, F, r, q in osig.expiry_markets(chain).values():
        assert F == pytest.approx(100 * math.exp((0.04 - 0.01) * T), rel=1e-9)
        assert r - q == pytest.approx(0.03, abs=1e-6)


def test_term_structure_recovers_flat_vol():
    terms = osig.term_structure(make_chain(sigma=0.25))
    assert len(terms) == len(EXPIRIES)
    assert np.allclose(terms["atm_iv"], 0.25, atol=1e-6)
    # same total variance over trading time only
    assert np.allclose(terms["atm_iv_trading"] ** 2 * terms["T_trading"], terms["atm_iv"] ** 2 * terms["T"])


def test_term_structure_skips_expiries_about_to_expire():
    snap = pd.Timestamp("2026-12-31 15:45", tz=NY).tz_convert("UTC")     # 15 minutes left on the 12-31 expiry
    terms = osig.term_structure(make_chain(snap=snap))
    assert pd.Timestamp("2026-12-31") not in set(terms["expiry"])
    assert len(terms) == 2


def test_implied_trading_vol_interpolates_total_variance():
    terms = pd.DataFrame({"T_trading": [1 / 252, 5 / 252], "atm_iv_trading": [0.10, 0.20]})
    assert osig.implied_trading_vol(terms, 390 / 2) == pytest.approx(0.10)          # before the first expiry
    h = 3 / 252
    w = np.interp(h, [1 / 252, 5 / 252], [0.01 / 252, 0.04 * 5 / 252])
    assert osig.implied_trading_vol(terms, 3 * 390) == pytest.approx(math.sqrt(w / h))
    assert math.isnan(osig.implied_trading_vol(terms.iloc[:0], 390))


def test_expected_move():
    # 16% a year is about 1% a day (sqrt(252) is about 15.9)
    assert osig.expected_move(500.0, 0.16, 252 * 390) == pytest.approx(500 * 0.16)
    assert osig.expected_move(100.0, 0.20, 390) == pytest.approx(100 * 0.20 / math.sqrt(252))


# ---------------------------------------------------------------- implied against realized

def test_realized_vol_and_ratio():
    # daily bars from a 1-minute random walk at 20% a trading year
    rng = np.random.default_rng(7)
    days, sigma = 300, 0.20
    step = sigma / math.sqrt(osig.MINUTES_PER_YEAR * 10)                 # ten steps a minute
    path = 100 * np.exp(np.cumsum(rng.normal(0, step, days * 3900))).reshape(days, 3900)
    daily = pd.DataFrame({"open": path[:, 0], "high": path.max(1), "low": path.min(1), "close": path[:, -1]})
    assert osig.realized_trading_vol(daily, daily=True) == pytest.approx(sigma, rel=0.1)
    # range estimators read low when a bar holds few price changes (optlib notebook 09): use 200 a minute
    fine = 100 * np.exp(np.cumsum(rng.normal(0, sigma / math.sqrt(osig.MINUTES_PER_YEAR * 200), 390 * 200)))
    minutes = fine.reshape(390, 200)
    today = pd.DataFrame({"open": minutes[:, 0], "high": minutes.max(1), "low": minutes.min(1),
                          "close": minutes[:, -1]})
    assert osig.realized_trading_vol(today, daily=False) == pytest.approx(sigma, rel=0.15)
    assert osig.iv_rv_ratio(0.30, 0.15) == pytest.approx(2.0)
    assert math.isnan(osig.iv_rv_ratio(0.30, 0.0))


# ---------------------------------------------------------------- dealer gamma

def test_gex_signs_follow_the_dealer_assumption():
    calls_only = osig.gamma_exposure(make_chain(oi_put=0))
    puts_only = osig.gamma_exposure(make_chain(oi_call=0))
    assert (calls_only["gex"] >= 0).all() and calls_only["gex"].sum() > 0
    assert (puts_only["gex"] <= 0).all() and puts_only["gex"].sum() < 0
    # Calls and puts add up strike by strike. (Not with equal open interest: call and put gamma are
    # equal, so the total is zero up to rounding and a relative comparison with 0 means nothing.)
    both = osig.gamma_exposure(make_chain(oi_call=1500, oi_put=1000))
    calls = osig.gamma_exposure(make_chain(oi_call=1500, oi_put=0))
    assert np.allclose(both["gex_calls"], calls["gex_calls"], rtol=1e-9)
    assert np.allclose(both["gex_puts"], puts_only["gex_puts"], rtol=1e-9)
    assert both["gex"].sum() == pytest.approx(calls["gex"].sum() + puts_only["gex"].sum(), rel=1e-9)
    assert both["gex"].sum() == pytest.approx(calls["gex"].sum() / 3, rel=1e-9)        # 1500 - 1000 = 500


def test_gex_peaks_at_the_money():
    gex = osig.gamma_exposure(make_chain(oi_put=0))
    assert gex.loc[gex["gex"].idxmax(), "strike"] == 100.0


def test_gex_scale():
    """One call, one contract: GEX = gamma x 100 x S^2 x 1%."""
    chain = make_chain(oi_put=0, expiries=("2027-01-15",), strikes=np.array([100.0]))
    chain = chain[chain["type"] == "C"].assign(open_interest=1)
    T, _, r, q = next(iter(osig.expiry_markets(make_chain(expiries=("2027-01-15",))).values()))
    spec = optlib.OptionSpec(optlib.OptionType.Call, optlib.ExerciseStyle.European, 100.0, T)
    gamma = optlib.bs_price(spec, optlib.MarketData(100.0, r, q, 0.20)).greeks.gamma
    assert osig.gamma_exposure(chain)["gex"].sum() == pytest.approx(gamma * 100 * 100**2 * 0.01, rel=1e-3)


def test_gamma_flip_between_put_and_call_open_interest():
    chain = make_chain()
    chain.loc[(chain["type"] == "P") & (chain["strike"] > 97), "open_interest"] = 0     # puts below 97
    chain.loc[(chain["type"] == "C") & (chain["strike"] < 103), "open_interest"] = 0    # calls above 103
    flip = osig.gamma_flip(chain)
    assert 97 < flip < 103
    assert osig.gamma_exposure(chain, spot=flip - 1)["gex"].sum() < 0
    assert osig.gamma_exposure(chain, spot=flip + 1)["gex"].sum() > 0


def test_gamma_flip_nan_when_one_sign():
    assert math.isnan(osig.gamma_flip(make_chain(oi_put=0)))


def test_gex_ignores_bad_vols_and_zero_open_interest():
    chain = make_chain()
    chain["implied_vol"] = 0.0
    assert osig.gamma_exposure(chain).empty


# ---------------------------------------------------------------- summary

def test_summary_fields():
    chain = make_chain()
    rng = np.random.default_rng(3)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 30)))
    daily = pd.DataFrame({"open": close, "high": close * 1.01, "low": close * 0.99, "close": close})
    s = osig.summary(chain, daily=daily)
    assert s["spot"] == 100.0
    assert s["expected_move_rest_of_day"] == pytest.approx(
        osig.expected_move(100.0, osig.implied_trading_vol(osig.term_structure(chain), 60), 60))
    assert s["expected_move_1d"] > s["expected_move_rest_of_day"]
    assert s["gex_total"] == pytest.approx(osig.gamma_exposure(chain)["gex"].sum())
    assert {"realized_vol_daily", "iv_rv_daily", "gamma_flip", "top_gamma_strike"} <= set(s)
    assert "iv_rv_today" not in s


# ---------------------------------------------------------------- stored data, no look-ahead

def write_bars(root, day, closes):
    from intraday import store

    ts = pd.date_range(f"{day} 09:30", periods=len(closes), freq="1min", tz=NY).tz_convert("UTC")
    c = np.asarray(closes, float)
    bars = pd.DataFrame({"ts": ts, "open": c, "high": c * 1.001, "low": c * 0.999, "close": c,
                         "volume": 1000})
    store.write_parquet(bars, store.bars_path(root, "SPY", pd.Timestamp(day).date()))


def test_inputs_at_uses_only_the_past(tmp_path):
    for day in ("2026-12-23", "2026-12-28"):
        write_bars(tmp_path, day, np.linspace(99, 101, 390))
    write_bars(tmp_path, "2026-12-29", np.linspace(100, 110, 390))
    snap = pd.Timestamp("2026-12-29 10:00", tz=NY)
    daily, today = osig.inputs_at(tmp_path, "SPY", snap)
    assert [d.isoformat() for d in daily.index] == ["2026-12-23", "2026-12-28"]       # not the 29th
    last = pd.Timestamp(today["ts"].iloc[-1]).tz_convert(NY)
    assert last == pd.Timestamp("2026-12-29 09:59", tz=NY) and len(today) == 30         # bars done by 10:00
    # changing anything after the snapshot changes nothing
    write_bars(tmp_path, "2026-12-29", np.r_[np.linspace(100, 110, 390)[:30], np.full(360, 1.0)])
    daily2, today2 = osig.inputs_at(tmp_path, "SPY", snap)
    pd.testing.assert_frame_equal(daily, daily2)
    pd.testing.assert_frame_equal(today, today2)


def test_signal_table_one_row_per_snapshot(tmp_path):
    from intraday import store

    for day in ("2026-12-22", "2026-12-23", "2026-12-28"):
        write_bars(tmp_path, day, 100 + np.random.default_rng(1).normal(0, 0.1, 390).cumsum())
    for hhmm in ("1400", "1500"):
        snap = pd.Timestamp(f"2026-12-29 {hhmm[:2]}:{hhmm[2:]}", tz=NY).tz_convert("UTC")
        chain = make_chain(snap=snap)
        store.write_parquet(chain, store.chain_path(tmp_path, "SPY", snap))
    table = osig.signal_table(tmp_path, "SPY")
    assert len(table) == 2 and table["snapshot_ts"].is_monotonic_increasing
    assert table["expected_move_rest_of_day"].iloc[0] > table["expected_move_rest_of_day"].iloc[1]
    assert "iv_rv_daily" in table
