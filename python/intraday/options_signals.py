"""Signals from option chain snapshots: implied volatility, expected move, implied vs realized, dealer gamma.

Built on optlib (``pip install -e ".[optlib]"``): its put-call-parity forward, implied-vol solver,
Black-Scholes Greeks and realized-volatility estimators.

Two conventions matter for intraday use:

* **Trading time.** Option prices carry variance for the time to expiry, but stocks only move while the
  market is open. Implied vols are quoted per calendar year; ``trading_years`` counts only the session
  minutes left until an expiry (NYSE calendar, 252 x 390 minutes a year), and ``atm_iv_trading`` is the
  implied vol per trading year, the one to compare with realized vol from bars and to turn into an
  expected move for the rest of a session.
* **No look-ahead.** A snapshot reflects quotes up to the time it was taken (Yahoo's are also delayed
  about 15 minutes). Use ``store.load_chain(symbol, at=t)`` to get the latest snapshot at or before t.

Dealer gamma (GEX) rests on an assumption, stated here and in the README: dealers are long the calls and
short the puts that customers hold. It is the usual simplification in public GEX figures and can be wrong
for a given strike; treat the sign of the total as the signal, not its exact size.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from intraday.market_calendar import NY, session_bounds, trading_days

RATE = 0.04                          # discount rate; over days to weeks its effect on IV is negligible
MINUTES_PER_YEAR = 252 * 390


def _optlib():
    try:
        import optlib
        from optlib import smile
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError('optlib is not installed; run pip install -e ".[optlib]"') from exc
    return optlib, smile


# ---------------------------------------------------------------- trading time

def trading_minutes_until(start: pd.Timestamp, end: pd.Timestamp) -> float:
    """Session minutes (regular hours, NYSE calendar) between two times."""
    start, end = pd.Timestamp(start).tz_convert(NY), pd.Timestamp(end).tz_convert(NY)
    if end <= start:
        return 0.0
    total = 0.0
    for day in trading_days(start.date(), end.date()):
        open_, close = (pd.Timestamp(t) for t in session_bounds(day))
        lo, hi = max(open_, start), min(close, end)
        if hi > lo:
            total += (hi - lo).total_seconds() / 60.0
    return total


def trading_years(snapshot_ts: pd.Timestamp, expiry) -> float:
    """Trading time from a snapshot to an expiry's 16:00 close, in trading years (252 x 390 minutes)."""
    close = pd.Timestamp(expiry).normalize().tz_localize(None) + pd.Timedelta(hours=16)
    return trading_minutes_until(snapshot_ts, close.tz_localize(NY)) / MINUTES_PER_YEAR


# ---------------------------------------------------------------- implied volatility

def _market(T: float, spot: float, forward: float, rate: float = RATE) -> tuple[float, float]:
    """(r, q) such that spot e^{(r - q) T} equals the parity forward."""
    return rate, rate - math.log(forward / spot) / T


def expiry_markets(chain: pd.DataFrame, rate: float = RATE) -> dict:
    """Per expiry: ``(T, F, r, q)`` with F the put-call-parity forward and q set so S e^{(r-q)T} = F.

    Expiries whose parity fit fails get ``F = spot`` and ``q = rate`` (zero carry).
    """
    _, smile = _optlib()
    spot = float(chain["spot"].iloc[0])
    out = {}
    for expiry, g in chain.groupby("expiry", sort=True):
        T = float(g["T"].iloc[0])
        if T <= 0:
            continue
        try:
            F, _ = smile.implied_forward(g)
            if not (np.isfinite(F) and F > 0):
                raise ValueError(F)
        except (ValueError, np.linalg.LinAlgError):
            F = spot
        r, q = _market(T, spot, F, rate)
        out[pd.Timestamp(expiry)] = (T, F, r, q)
    return out


def term_structure(chain: pd.DataFrame, rate: float = RATE, min_minutes: float = 30.0) -> pd.DataFrame:
    """At-the-money implied vol per expiry, in calendar and in trading time.

    For each expiry: the forward F from put-call parity (optlib.smile.implied_forward), the European
    implied vols of the out-of-the-money calls and puts nearest F (optlib.implied_vol, with r = ``rate``
    and q set so the Black-Scholes forward equals F), linearly interpolated at K = F. Expiries with less
    than ``min_minutes`` of trading time left are skipped: a few minutes before expiry the quotes are
    too coarse to carry an implied vol.

    Columns: expiry, T (calendar years), T_trading, F, atm_iv (per calendar year), atm_iv_trading
    (per trading year: the same total variance over the trading time only).
    """
    optlib, _ = _optlib()
    snap = pd.Timestamp(chain["snapshot_ts"].iloc[0])
    spot = float(chain["spot"].iloc[0])
    markets = expiry_markets(chain, rate)
    rows = []
    for expiry, g in chain.groupby("expiry", sort=True):
        expiry = pd.Timestamp(expiry)
        if expiry not in markets:
            continue
        T, F, r, q = markets[expiry]
        T_tr = trading_years(snap, expiry)
        if T_tr * MINUTES_PER_YEAR < min_minutes:
            continue
        below = g[(g["type"] == "P") & (g["strike"] < F)].nlargest(2, "strike")
        above = g[(g["type"] == "C") & (g["strike"] >= F)].nsmallest(2, "strike")
        pts = []
        for _, row in pd.concat([below, above]).iterrows():
            kind = optlib.OptionType.Put if row["type"] == "P" else optlib.OptionType.Call
            spec = optlib.OptionSpec(kind, optlib.ExerciseStyle.European, float(row["strike"]), T)
            res = optlib.implied_vol(float(row["mid"]), spec, spot, r, q)
            if res.status == optlib.IVStatus.Ok:
                pts.append((math.log(row["strike"] / F), res.sigma))
        pts.sort()
        if len(pts) < 2 or pts[0][0] > 0 or pts[-1][0] < 0:
            continue
        iv = float(np.interp(0.0, [p[0] for p in pts], [p[1] for p in pts]))
        rows.append(dict(expiry=pd.Timestamp(expiry), T=T, T_trading=T_tr, F=F, atm_iv=iv,
                         atm_iv_trading=iv * math.sqrt(T / T_tr)))
    return pd.DataFrame(rows, columns=["expiry", "T", "T_trading", "F", "atm_iv", "atm_iv_trading"])


def implied_trading_vol(terms: pd.DataFrame, horizon_minutes: float) -> float:
    """Implied vol per trading year over the next ``horizon_minutes`` of trading.

    Total trading variance (atm_iv_trading^2 x T_trading) is interpolated linearly in trading time between
    the expiries around the horizon; before the first expiry the first one's vol is used.
    """
    if terms.empty:
        return float("nan")
    t = terms["T_trading"].to_numpy()
    w = (terms["atm_iv_trading"].to_numpy() ** 2) * t
    h = horizon_minutes / MINUTES_PER_YEAR
    if h <= t[0]:
        return float(terms["atm_iv_trading"].iloc[0])
    return float(math.sqrt(np.interp(h, t, w) / h))


def expected_move(spot: float, vol_trading: float, minutes: float) -> float:
    """One-standard-deviation move in dollars over ``minutes`` of trading: spot x vol x sqrt(minutes/year)."""
    return float(spot * vol_trading * math.sqrt(minutes / MINUTES_PER_YEAR))


def minutes_to_close(ts: pd.Timestamp) -> float:
    """Session minutes left today at ``ts`` (0 outside the session)."""
    ny = pd.Timestamp(ts).tz_convert(NY)
    try:
        _, close = session_bounds(ny.date())
    except ValueError:
        return 0.0
    return trading_minutes_until(ny, pd.Timestamp(close))


# ---------------------------------------------------------------- implied against realized

def realized_trading_vol(bars: pd.DataFrame, daily: bool) -> float:
    """Realized vol per trading year: Yang-Zhang on daily bars (gaps included), Rogers-Satchell on
    1-minute bars of a session (no gaps within it, robust to the day's trend)."""
    optlib, _ = _optlib()
    est = optlib.RVEstimator.YangZhang if daily else optlib.RVEstimator.RogersSatchell
    per_year = 252.0 if daily else float(MINUTES_PER_YEAR)
    return float(optlib.realized_vol(bars["open"], bars["high"], bars["low"], bars["close"], est, per_year))


def iv_rv_ratio(implied: float, realized: float) -> float:
    """Implied over realized vol. Above 1: options price more movement than recently seen."""
    return float(implied / realized) if realized > 0 else float("nan")


# ---------------------------------------------------------------- dealer gamma

def _gamma(optlib, kind: str, K: float, T: float, spot: float, r: float, q: float, sigma: float) -> float:
    ot = optlib.OptionType.Put if kind == "P" else optlib.OptionType.Call
    spec = optlib.OptionSpec(ot, optlib.ExerciseStyle.European, K, T)
    return optlib.bs_price(spec, optlib.MarketData(spot, r, q, sigma)).greeks.gamma


def gamma_exposure(chain: pd.DataFrame, spot: float | None = None, rate: float = RATE,
                   min_minutes: float = 30.0, markets: dict | None = None) -> pd.DataFrame:
    """Dealer gamma per strike, in dollars of delta change per 1% move of the stock.

    GEX = sign x gamma x open interest x 100 x S^2 x 0.01, with sign +1 for calls and -1 for puts (the
    assumption in the module docstring). Gamma is Black-Scholes at the chain's own implied vol (Yahoo's
    column), for the expiry's calendar T. ``spot`` recomputes everything at another stock price (used
    by ``gamma_flip``), with r and q from the parity forward (``markets``: a precomputed
    :func:`expiry_markets`). Expiries with under ``min_minutes`` of trading time left are skipped.
    Columns: strike, gex_calls, gex_puts, gex.
    """
    optlib, _ = _optlib()
    snap = pd.Timestamp(chain["snapshot_ts"].iloc[0])
    s0 = float(chain["spot"].iloc[0])
    S = float(spot) if spot is not None else s0
    markets = markets if markets is not None else expiry_markets(chain, rate)
    rows = []
    for expiry, g in chain.groupby("expiry", sort=True):
        expiry = pd.Timestamp(expiry)
        if expiry not in markets or trading_years(snap, expiry) * MINUTES_PER_YEAR < min_minutes:
            continue
        T, _, r, q = markets[expiry]
        for row in g.itertuples(index=False):
            sigma = float(row.implied_vol)
            if not (np.isfinite(sigma) and 0.01 < sigma < 3.0) or row.open_interest <= 0:
                continue
            gam = _gamma(optlib, row.type, float(row.strike), T, S, r, q, sigma)
            gex = gam * row.open_interest * 100 * S * S * 0.01
            rows.append((row.strike, gex if row.type == "C" else 0.0, -gex if row.type == "P" else 0.0))
    if not rows:
        return pd.DataFrame(columns=["strike", "gex_calls", "gex_puts", "gex"], dtype=float)
    df = pd.DataFrame(rows, columns=["strike", "gex_calls", "gex_puts"])
    out = df.groupby("strike", as_index=False).sum()
    out["gex"] = out["gex_calls"] + out["gex_puts"]
    return out.sort_values("strike").reset_index(drop=True)


def gamma_flip(chain: pd.DataFrame, width: float = 0.05, steps: int = 41, **kw) -> float:
    """The stock price at which total dealer gamma changes sign, searched within spot x (1 +/- width).

    Above it dealers are net long gamma (their hedging tends to damp moves), below it short gamma (it
    tends to amplify them). NaN if the total keeps one sign over the whole range.
    """
    s0 = float(chain["spot"].iloc[0])
    markets = expiry_markets(chain, kw.get("rate", RATE))
    grid = np.linspace(s0 * (1 - width), s0 * (1 + width), steps)
    totals = np.array([gamma_exposure(chain, spot=s, markets=markets, **kw)["gex"].sum() for s in grid])
    change = np.flatnonzero(np.sign(totals[:-1]) != np.sign(totals[1:]))
    if not change.size:
        return float("nan")
    i = change[np.argmin(np.abs(grid[change] - s0))]          # the crossing nearest the spot
    a, b = totals[i], totals[i + 1]
    return float(grid[i] - a * (grid[i + 1] - grid[i]) / (b - a))


def summary(chain: pd.DataFrame, daily: pd.DataFrame | None = None,
            today: pd.DataFrame | None = None) -> dict:
    """Every options signal for one snapshot, as a dict (one row of a signal table).

    ``daily``: past daily bars (for realized vol over them, Yang-Zhang); ``today``: today's 1-minute bars
    up to the snapshot (Rogers-Satchell). Both optional.
    """
    snap = pd.Timestamp(chain["snapshot_ts"].iloc[0])
    spot = float(chain["spot"].iloc[0])
    terms = term_structure(chain)
    left = minutes_to_close(snap)
    vol_today = implied_trading_vol(terms, max(left, 1.0))
    vol_day = implied_trading_vol(terms, 390.0)
    gex = gamma_exposure(chain)
    out = {
        "snapshot_ts": snap, "spot": spot,
        "atm_iv_trading_1d": vol_day,
        "expected_move_rest_of_day": expected_move(spot, vol_today, left) if left > 0 else 0.0,
        "expected_move_1d": expected_move(spot, vol_day, 390.0),
        "gex_total": float(gex["gex"].sum()),
        "gamma_flip": gamma_flip(chain),
        "top_gamma_strike": float(gex.loc[gex["gex"].abs().idxmax(), "strike"]) if len(gex) else float("nan"),
    }
    if daily is not None and len(daily) >= 3:
        rv = realized_trading_vol(daily, daily=True)
        out["realized_vol_daily"] = rv
        out["iv_rv_daily"] = iv_rv_ratio(vol_day, rv)
    if today is not None and len(today) >= 2:
        rv = realized_trading_vol(today, daily=False)
        out["realized_vol_today"] = rv
        out["iv_rv_today"] = iv_rv_ratio(vol_today, rv)
    return out


def inputs_at(root, symbol: str, snapshot_ts: pd.Timestamp,
              rv_days: int = 20) -> tuple[pd.DataFrame, pd.DataFrame]:
    """The bars a snapshot may use, with no look-ahead: daily bars of the ``rv_days`` sessions before the
    snapshot's session, and that session's 1-minute bars completed by the snapshot time (a bar stamped
    t covers t to t + 1 minute)."""
    from intraday import signals, store

    snap = pd.Timestamp(snapshot_ts).tz_convert(NY)
    past = [d for d in store.sessions(root, symbol) if d < snap.date()][-rv_days:]
    daily = signals.daily_bars({d: pd.read_parquet(store.bars_path(root, symbol, d)) for d in past})
    path = store.bars_path(root, symbol, snap.date())
    empty = pd.DataFrame(columns=["ts", "open", "high", "low", "close"])
    today = pd.read_parquet(path) if path.exists() else empty
    if len(today):
        today = today[pd.to_datetime(today["ts"], utc=True) + pd.Timedelta(minutes=1) <= snap]
    return daily, today.reset_index(drop=True)


def signal_table(root, symbol: str, rv_days: int = 20) -> pd.DataFrame:
    """:func:`summary` for every stored snapshot of ``symbol``, oldest first, each from its own inputs."""
    from intraday import store

    rows = []
    for path in store.chain_snapshots(root, symbol):
        chain = pd.read_parquet(path)
        daily, today = inputs_at(root, symbol, chain["snapshot_ts"].iloc[0], rv_days)
        rows.append(summary(chain, daily=daily, today=today))
    return pd.DataFrame(rows)
