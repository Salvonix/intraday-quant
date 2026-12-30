"""Run several strategies over the same sessions and compare them in one table.

Every row carries the number of sessions and round trips: on a few weeks of data the differences
between variants are mostly noise, and the table says so by showing how little it rests on.
"""
from __future__ import annotations

import pandas as pd

from intraday.backtest import RiskManager, metrics, run
from intraday.backtest.costs import CostModel, zero_cost

COLUMNS = ["sessions", "round_trips", "total_return", "gross_return", "sharpe", "max_drawdown", "win_rate",
           "profit_factor", "commission", "turnover", "beta", "alpha"]


def compare(sessions, variants: dict, risk: RiskManager | None = None, costs: CostModel | None = None,
            market: str = "SPY", returns_out: dict | None = None) -> pd.DataFrame:
    """One row per variant: results after costs, the same before costs, and beta/alpha against the market.

    ``gross_return`` is the result with no commission and no slippage, so the table shows how much
    of each variant the costs take. ``returns_out``, if given, receives each variant's daily returns
    after costs (a Series per name), for ``walk_forward``.
    """
    bench = metrics.session_returns({d: b[market] for d, b in sessions if market in b})
    rows = {}
    for name, strategy in variants.items():
        result = run(sessions, strategy, risk, costs)
        if returns_out is not None:
            returns_out[name] = result.daily.set_index("day")["ret"]
        row = metrics.summary(result)
        row["gross_return"] = metrics.summary(run(sessions, strategy, risk, zero_cost()))["total_return"]
        row.update({k: v for k, v in metrics.attribution(result.daily.set_index("day")["ret"], bench).items()
                    if k in ("beta", "alpha")})
        rows[name] = row
    return pd.DataFrame.from_dict(rows, orient="index")[COLUMNS]


FLAT = "stay flat"


def walk_forward(returns: dict, train: int = 20, test: int = 5, exclude: tuple[str, ...] = (),
                 min_active: int = 5) -> tuple[pd.DataFrame, pd.Series]:
    """Choose a variant on each training window, judge it only on the days after it.

    ``returns``: daily returns after costs per variant (from ``compare(returns_out=...)``). For each
    window of ``train`` sessions, the variant with the best compounded return is chosen, then held
    for the next ``test`` sessions; windows roll forward by ``test`` (``metrics.walk_forward``), so the
    test days never overlap and together form one out-of-sample record. ``exclude``: variants that
    may not be chosen (a benchmark). A variant that traded on fewer than ``min_active`` of the
    training sessions is not chosen either (a filter that never fired has proved nothing), and
    "stay flat" (no trades, return 0) is always a candidate: when everything lost money in training,
    the honest choice is not to trade.

    Returns ``(one row per window: dates, the variant chosen, its training and test return;
    the out-of-sample daily returns)``. A selection that works should beat most fixed variants on the
    same test days; one that only fits noise will not.
    """
    r = pd.DataFrame(returns).sort_index().fillna(0.0)
    r[FLAT] = 0.0
    choosable = [c for c in r.columns if c not in exclude]
    rows, oos = [], []
    for tr, te in metrics.walk_forward(list(r.index), train, test):
        active = (r.loc[tr, choosable] != 0).sum()
        candidates = [c for c in choosable if c == FLAT or active[c] >= min_active]
        growth = (1 + r.loc[tr, candidates]).prod() - 1
        best = growth.idxmax()
        test_ret = r.loc[te, best]
        oos.append(test_ret)
        rows.append({"train": f"{tr[0]}..{tr[-1]}", "test": f"{te[0]}..{te[-1]}", "chosen": best,
                     "train_return": growth[best], "test_return": (1 + test_ret).prod() - 1})
    oos_series = pd.concat(oos) if oos else pd.Series(dtype=float)
    return pd.DataFrame(rows), oos_series


def out_of_sample_table(returns: dict, oos: pd.Series) -> pd.DataFrame:
    """Compounded return over the out-of-sample days: the walk-forward selection against every variant."""
    if oos.empty:
        return pd.DataFrame()
    r = pd.DataFrame(returns).sort_index().fillna(0.0).loc[oos.index]
    out = {name: (1 + r[name]).prod() - 1 for name in r.columns}
    out = {"walk-forward selection": (1 + oos).prod() - 1, **out}
    return pd.Series(out, name="return over the test days").to_frame()
