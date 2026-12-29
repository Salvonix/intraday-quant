"""Summary statistics of a backtest, and attribution against a benchmark.

Sharpe ratios on a few weeks of sessions are noise; the numbers are reported with the number of
sessions and trades so that nobody reads more into them than they hold.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

from intraday.backtest.engine import Result


def max_drawdown(equity: pd.Series) -> float:
    """Largest fall from a running peak, as a fraction (0.05 = 5%); 0 for an empty curve."""
    if equity.empty:
        return 0.0
    peak = equity.cummax()
    return float(((peak - equity) / peak).max())


def summary(result: Result) -> dict:
    """Headline numbers of a backtest."""
    d, rt = result.daily, result.round_trips
    rets = d["ret"].to_numpy(float)
    n = len(rets)
    sd = rets.std(ddof=1) if n > 1 else math.nan
    wins, losses = rt.loc[rt["pnl"] > 0, "pnl"], rt.loc[rt["pnl"] <= 0, "pnl"]
    traded = (result.trades["qty"] * result.trades["price"]).sum()
    start = float(d["start"].iloc[0]) if n else math.nan
    return {
        "sessions": n,
        "round_trips": len(rt),
        "total_return": float(d["end"].iloc[-1] / start - 1.0) if n else 0.0,
        "mean_daily_return": float(rets.mean()) if n else math.nan,
        "sharpe": float(rets.mean() / sd * math.sqrt(252)) if n > 1 and sd > 0 else math.nan,
        "max_drawdown": max_drawdown(result.equity),
        "win_rate": len(wins) / len(rt) if len(rt) else math.nan,
        "avg_win": float(wins.mean()) if len(wins) else math.nan,
        "avg_loss": float(losses.mean()) if len(losses) else math.nan,
        "profit_factor": float(wins.sum() / -losses.sum()) if len(losses) and losses.sum() < 0 else math.nan,
        "commission": float(result.trades["commission"].sum()),
        "turnover": float(traded / start) if n else 0.0,     # USD traded per USD of capital
        "halted_days": int(d["halted"].sum()) if n else 0,
    }


def attribution(daily_returns: pd.Series, benchmark: pd.Series) -> dict:
    """Regress the strategy's session returns on the benchmark's (SPY open to close, same days).

    ``beta`` is how much of the result is just the market; ``alpha`` the average daily return left
    after removing it; ``correlation`` how closely the two move. Needs at least 3 common sessions.
    """
    both = pd.concat([daily_returns.rename("s"), benchmark.rename("b")], axis=1, join="inner").dropna()
    if len(both) < 3 or both["b"].var() == 0:
        return {"sessions": len(both), "beta": math.nan, "alpha": math.nan, "correlation": math.nan}
    beta, alpha = np.polyfit(both["b"], both["s"], 1)
    return {"sessions": len(both), "beta": float(beta), "alpha": float(alpha),
            "correlation": float(both["s"].corr(both["b"]))}


def session_returns(sessions) -> pd.Series:
    """Open-to-close return per session of one symbol's bars: ``{day: bars}`` -> Series."""
    return pd.Series({d: b["close"].iloc[-1] / b["open"].iloc[0] - 1.0 for d, b in sorted(sessions.items())})


def walk_forward(days, train: int, test: int):
    """Split ``days`` (oldest first) into (train_days, test_days) windows that roll forward by ``test``.

    Rules are tuned on each train window and judged only on the test window after it; the test
    windows do not overlap, so together they form one out-of-sample record.
    """
    days = list(days)
    out = []
    for i in range(train, len(days) - test + 1, test):
        out.append((days[i - train:i], days[i:i + test]))
    return out
