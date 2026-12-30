"""Benchmarks to compare strategies with."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class Hold:
    """Long ``symbol`` from the first minute to the close, every session: the market, net of costs."""
    symbol: str = "SPY"

    def __call__(self, day, bars, history):
        b = bars.get(self.symbol)
        return {} if b is None else {self.symbol: pd.DataFrame({"target": 1}, index=b.index)}
