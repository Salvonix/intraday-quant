"""Turn a backtest (or a live journal) into the data the HTML report draws.

Everything the page needs goes into one JSON object, embedded in the page:

* ``summary``: the headline numbers (backtest.metrics.summary);
* ``equity``: the equity curve, one point every 30 minutes of trading;
* ``trades``: every round trip (entry, exit, prices, stop, P&L, why it ended);
* ``charts``: for each (session, symbol) with a trade, its 1-minute bars, VWAP, the 15-minute
  opening range and the previous close, and the fills to mark on the chart.

Times are sent as "chart seconds": the New York wall-clock time written as if it were UTC, so the
chart's axis reads New York time (09:30 is 09:30) without any time-zone handling in the browser.
"""
from __future__ import annotations

import math
from datetime import date

import numpy as np
import pandas as pd

from intraday import signals
from intraday.backtest import metrics
from intraday.backtest.engine import Result
from intraday.store import NY


def chart_seconds(ts) -> np.ndarray:
    """UTC timestamps to New York wall-clock seconds (what the chart's axis shows)."""
    t = pd.DatetimeIndex(pd.to_datetime(ts, utc=True)).tz_convert(NY).tz_localize(None)
    return (t.as_unit("s").asi8).astype("int64")


def _r(x, nd=4):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), nd)


def chart_for(bars: pd.DataFrame, fills: pd.DataFrame, prev_close: float | None) -> dict:
    """One session of one symbol: candles, VWAP, opening range, previous close and fill markers."""
    t = chart_seconds(bars["ts"])
    rng = signals.opening_range(bars, 15)
    vwap = signals.vwap(bars)
    out = {
        "candles": [[int(a), _r(o), _r(h), _r(lo), _r(c)] for a, o, h, lo, c in
                    zip(t, bars["open"], bars["high"], bars["low"], bars["close"], strict=True)],
        "vwap": [[int(a), _r(v)] for a, v in zip(t, vwap, strict=True)],
        "or_high": _r(rng["or_high"].dropna().iloc[0]) if rng["or_high"].notna().any() else None,
        "or_low": _r(rng["or_low"].dropna().iloc[0]) if rng["or_low"].notna().any() else None,
        "or_from": int(t[min(14, len(t) - 1)]),
        "prev_close": _r(prev_close),
        "fills": [],
    }
    if len(fills):
        ft = chart_seconds(fills["ts"])
        for a, (_, f) in zip(ft, fills.iterrows(), strict=True):
            out["fills"].append({"time": int(a), "side": int(f["side"]), "qty": int(f["qty"]),
                                 "price": _r(f["price"]), "reason": str(f["reason"]),
                                 "stop": _r(f.get("stop", math.nan))})
    return out


def from_result(result: Result, sessions, title: str, capital: float | None = None) -> dict:
    """Report data for a backtest ``result`` over ``sessions`` ((day, {symbol: bars}) pairs)."""
    by_day = {d: b for d, b in sessions}
    days = [d for d, _ in sessions]
    rt = result.round_trips.copy()
    trades = []
    charts = {}
    for i, r in rt.reset_index(drop=True).iterrows():
        day = pd.Timestamp(r["entry_ts"]).tz_convert(NY).date()
        key = f"{day}|{r['symbol']}"
        trades.append({"id": int(i), "key": key, "day": str(day), "symbol": r["symbol"],
                       "direction": int(r["direction"]), "qty": int(r["qty"]),
                       "entry": int(chart_seconds([r["entry_ts"]])[0]),
                       "exit": int(chart_seconds([r["exit_ts"]])[0]),
                       "entry_price": _r(r["entry_price"]), "exit_price": _r(r["exit_price"]),
                       "stop": _r(r.get("stop", math.nan)), "pnl": _r(r["pnl"], 2),
                       "ret": _r(r["return"] * 100, 3), "reason": str(r["exit_reason"])})
        if key in charts or day not in by_day or r["symbol"] not in by_day[day]:
            continue
        idx = days.index(day)
        prev = None
        for d in reversed(days[:idx]):
            if r["symbol"] in by_day[d]:
                prev = float(by_day[d][r["symbol"]]["close"].iloc[-1])
                break
        f = result.trades
        f = f[(f["symbol"] == r["symbol"]) &
              (pd.to_datetime(f["ts"], utc=True).dt.tz_convert(NY).dt.date == day)]
        charts[key] = chart_for(by_day[day][r["symbol"]], f, prev)
    eq = result.equity
    if len(eq):
        eq = eq[~eq.index.duplicated(keep="last")]
        five = eq.groupby(pd.DatetimeIndex(eq.index).floor("30min")).last()
        equity = [[int(a), _r(v, 2)] for a, v in zip(chart_seconds(five.index), five.to_numpy(), strict=True)]
    else:
        equity = []
    summary = metrics.summary(result) if len(result.daily) else {}
    return {"title": title, "kind": "backtest", "capital": capital,
            "first": str(days[0]) if days else None, "last": str(days[-1]) if days else None,
            "summary": {k: (_r(v, 6) if isinstance(v, float) else v) for k, v in summary.items()},
            "equity": equity, "trades": trades, "charts": charts}


def from_journal(journal: pd.DataFrame, bars_for, title: str, capital: float = 10_000.0) -> dict:
    """Report data for a live, paper, dry-run or replay journal (intraday.live.journal.read).

    ``bars_for(day, symbol)`` returns that session's bars. Fills are paired into round trips in
    order, per symbol; the equity curve steps at each exit by the realized P&L.
    """
    fills = journal[journal["event"] == "fill"].copy()
    if fills.empty:
        return {"title": title, "kind": "journal", "capital": capital, "summary": {}, "equity": [],
                "trades": [], "charts": {}, "first": None, "last": None}
    fills["ts"] = pd.to_datetime(fills["ts"], utc=True)
    fills["side"] = np.sign(fills["qty"]).astype(int)
    fills["qty_abs"] = fills["qty"].abs()
    trades, charts, open_ = [], {}, {}
    equity_val, equity = capital, []
    for _, f in fills.sort_values("ts").iterrows():
        s = f["symbol"]
        if f["reason"] == "entry":
            open_[s] = f
            continue
        e = open_.pop(s, None)
        if e is None:
            continue
        direction = int(e["side"])
        pnl = direction * e["qty_abs"] * (f["price"] - e["price"]) - e["commission"] - f["commission"]
        equity_val += pnl
        day = e["ts"].tz_convert(NY).date()
        key = f"{day}|{s}"
        trades.append({"id": len(trades), "key": key, "day": str(day), "symbol": s, "direction": direction,
                       "qty": int(e["qty_abs"]), "entry": int(chart_seconds([e["ts"]])[0]),
                       "exit": int(chart_seconds([f["ts"]])[0]), "entry_price": _r(e["price"]),
                       "exit_price": _r(f["price"]), "stop": None, "pnl": _r(pnl, 2),
                       "ret": _r(pnl / (e["qty_abs"] * e["price"]) * 100, 3), "reason": str(f["reason"])})
        equity.append([int(chart_seconds([f["ts"]])[0]), _r(equity_val, 2)])
        if key not in charts:
            b = bars_for(day, s)
            if b is not None and len(b):
                sf = fills[(fills["symbol"] == s) & (fills["ts"].dt.tz_convert(NY).dt.date == day)]
                sf = sf.assign(qty=sf["qty_abs"], stop=math.nan)
                charts[key] = chart_for(b, sf, None)
    pnl_total = equity_val - capital
    summary = {"round_trips": len(trades), "total_return": _r(pnl_total / capital, 6),
               "win_rate": _r(np.mean([t["pnl"] > 0 for t in trades]), 4) if trades else None,
               "commission": _r(float(fills["commission"].sum()), 2)}
    days = sorted({t["day"] for t in trades})
    return {"title": title, "kind": "journal", "capital": capital, "summary": summary, "equity": equity,
            "trades": trades, "charts": charts, "first": days[0] if days else None,
            "last": days[-1] if days else None}


def session_dates(sessions) -> list[date]:
    return [d for d, _ in sessions]
