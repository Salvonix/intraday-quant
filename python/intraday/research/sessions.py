"""How each US trading session moves, and whether one session predicts the next.

Since 2026-12 US stocks trade 23 hours a day, five days a week. A **trading day** D is built from the
all-session bars (intraday.collect.allbars) as five checkpoints, New York time:

    prev   the end of D-1's after-hours (19:59 bar)        night1 = prev  -> mid       (20:00-23:00)
    mid    23:00 the night before                            night2 = mid   -> night   (23:00-04:00)
    night  the end of the night (03:59 bar)                  night  = prev  -> night
    pre    the end of the pre-market (09:29 bar)             pre    = night -> pre
    close  the end of the regular session (15:59 bar)        regular = pre  -> close

Returns are in basis points, measured close to close, never from a session's first open: the first
bar of a session often opens at a stale price. The checkpoint price can be the last close or, with
``window=n``, the volume-weighted average of the last n bars' closes, which removes most of the
bid-ask bounce of thinly traded nights (a last price that happens to be a bid or an ask makes the
next move look like a reversal that nobody could trade).

``rule_test`` measures a simple rule: hold, in the direction of a signal session, through a target
session, paying ``cost`` basis points per round trip (moomoo basic course: about 26).

    python -m intraday.research.sessions --root ../intraday-quant-data
"""
from __future__ import annotations

import argparse
import math
from datetime import timedelta

import numpy as np
import pandas as pd

from intraday import universe
from intraday.collect.allbars import load_allbars
from intraday.store import NY

COST_BP = 26.4        # two commissions of 0.132% (moomoo basic course); spread not included
CHECKPOINTS = {"prev": (19, 59), "mid": (22, 59), "night": (3, 59), "pre": (9, 29), "close": (15, 59)}
LEGS = {"night1": ("prev", "mid"), "night2": ("mid", "night"), "night": ("prev", "night"),
        "pre": ("night", "pre"), "regular": ("pre", "close")}


def checkpoint_prices(bars: pd.DataFrame, window: int = 1) -> pd.DataFrame:
    """Price at each checkpoint per New York date (columns: CHECKPOINTS), NaN where a bar is missing.

    ``window`` > 1: volume-weighted average close of the ``window`` bars ending at the checkpoint.
    """
    if bars.empty:
        return pd.DataFrame(columns=list(CHECKPOINTS))
    ny = bars["ts"].dt.tz_convert(NY)
    minute = (ny.dt.hour * 60 + ny.dt.minute).to_numpy()
    close, vol = bars["close"].to_numpy(float), bars["volume"].to_numpy(float)
    day = ny.dt.date.to_numpy()
    out = {}
    for name, (h, m) in CHECKPOINTS.items():
        end = h * 60 + m
        values = {}
        for i in np.flatnonzero(minute == end):
            lo = max(0, i - window + 1)
            w = vol[lo:i + 1]
            c = close[lo:i + 1]
            ok = (day[lo:i + 1] == day[i])
            w, c = w[ok], c[ok]
            values[day[i]] = float(np.average(c, weights=w)) if w.sum() > 0 else float(c[-1])
        out[name] = pd.Series(values, dtype=float)
    return pd.DataFrame(out).sort_index()


def session_returns(bars: pd.DataFrame, window: int = 1) -> pd.DataFrame:
    """One row per trading day: the legs of LEGS in basis points (days with a missing checkpoint dropped).

    The night of day D starts on the previous weekday evening (Sunday evening for a Monday); a gap of
    more than three calendar days (a holiday week) is not bridged.
    """
    p = checkpoint_prices(bars, window)
    if p.empty:
        return pd.DataFrame(columns=list(LEGS))
    rows = {}
    days = list(p.index)
    for d in days:
        prev_days = [x for x in days if d - timedelta(days=3) <= x < d]
        if not prev_days:
            continue
        e = prev_days[-1]                                   # the evening the night starts from
        price = {"prev": p.at[e, "prev"], "mid": p.at[e, "mid"], "night": p.at[d, "night"],
                 "pre": p.at[d, "pre"], "close": p.at[d, "close"]}
        if any(not np.isfinite(v) for v in price.values()):
            continue
        rows[d] = {leg: (price[b] / price[a] - 1.0) * 1e4 for leg, (a, b) in LEGS.items()}
    return pd.DataFrame.from_dict(rows, orient="index")


def rule_test(signal: pd.Series, target: pd.Series, cost: float = COST_BP, fade: bool = False) -> dict:
    """Hold sign(signal) (or the opposite with ``fade``) through ``target``; per-trade statistics in bp."""
    pnl = np.sign(signal) * target * (-1 if fade else 1)
    pnl = pnl[np.sign(signal) != 0].dropna()
    n = len(pnl)
    sd = pnl.std(ddof=1) if n > 1 else math.nan
    return {"n": n, "gross_bp": float(pnl.mean()) if n else math.nan,
            "net_bp": float(pnl.mean() - cost) if n else math.nan,
            "t": float(pnl.mean() / sd * math.sqrt(n)) if n > 1 and sd > 0 else math.nan,
            "hit_%": float((pnl > 0).mean() * 100) if n else math.nan}


RULES = {
    "follow night1 into night2": ("night1", "night2", False),
    "fade night1 in night2": ("night1", "night2", True),
    "follow night into pre": ("night", "pre", False),
    "follow night+pre into regular": ("night+pre", "regular", False),
}


def study(root, symbols=None, window: int = 1,
          cost: float = COST_BP) -> tuple[pd.DataFrame, pd.DataFrame, int]:
    """``(per-symbol table, rule table, trading days)`` over the stored all-session bars."""
    symbols = list(symbols or dict.fromkeys(universe.ETFS + universe.STOCKS))
    per, pooled = {}, []
    for s in symbols:
        r = session_returns(load_allbars(s, root), window)
        if len(r) < 3:
            continue
        r["night+pre"] = r["night"] + r["pre"]
        r["symbol"] = s
        pooled.append(r)
        per[s] = {
            "days": len(r),
            "night |median| bp": r["night"].abs().median(),
            "night > cost %": (r["night"].abs() > cost).mean() * 100,
            "pre |median| bp": r["pre"].abs().median(),
            "regular |median| bp": r["regular"].abs().median(),
            "corr night1, night2": r["night1"].corr(r["night2"]),
            "corr night, pre": r["night"].corr(r["pre"]),
            "corr night+pre, regular": r["night+pre"].corr(r["regular"]),
        }
    if not pooled:
        return pd.DataFrame(), pd.DataFrame(), 0
    allr = pd.concat(pooled)
    rules = {name: rule_test(allr[sig], allr[tgt], cost, fade) for name, (sig, tgt, fade) in RULES.items()}
    table = pd.DataFrame.from_dict(per, orient="index").sort_values("night |median| bp", ascending=False)
    return table, pd.DataFrame.from_dict(rules, orient="index"), allr.index.nunique()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m intraday.research.sessions",
                                description=__doc__.splitlines()[0])
    p.add_argument("--root", default="data")
    p.add_argument("--symbols", nargs="*", default=None)
    p.add_argument("--window", type=int, default=1,
                   help="checkpoint price: VWAP of the last n bars (default 1)")
    p.add_argument("--cost", type=float, default=COST_BP, help="round-trip cost in basis points")
    a = p.parse_args(argv)
    table, rules, days = study(a.root, a.symbols, a.window, a.cost)
    if table.empty:
        print("no all-session bars stored (python -m intraday.collect allbars)")
        return 1
    with pd.option_context("display.width", 220, "display.max_columns", 20):
        print(f"{days} trading days, checkpoint = VWAP of the last {a.window} bar(s), cost {a.cost:.1f} bp\n")
        print(table.round(2).to_string())
        print("\nRules, pooled over symbols (per trade, basis points):")
        print(rules.round(2).to_string())
    print("\nA t below 2 is indistinguishable from luck; with many rules and symbols tested, ask for more.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
