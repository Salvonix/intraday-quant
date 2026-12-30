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
            market: str = "SPY") -> pd.DataFrame:
    """One row per variant: results after costs, the same before costs, and beta/alpha against the market.

    ``gross_return`` is the result with no commission and no slippage, so the table shows how much
    of each variant the costs take.
    """
    bench = metrics.session_returns({d: b[market] for d, b in sessions if market in b})
    rows = {}
    for name, strategy in variants.items():
        result = run(sessions, strategy, risk, costs)
        row = metrics.summary(result)
        row["gross_return"] = metrics.summary(run(sessions, strategy, risk, zero_cost()))["total_return"]
        row.update({k: v for k, v in metrics.attribution(result.daily.set_index("day")["ret"], bench).items()
                    if k in ("beta", "alpha")})
        rows[name] = row
    return pd.DataFrame.from_dict(rows, orient="index")[COLUMNS]
