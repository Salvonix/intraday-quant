"""The risk manager: how many shares a strategy's wish becomes, and when trading stops.

Kept apart from the strategies so that no strategy can size its own bets. Its capital is configured,
never read from a broker account (moomoo's paper account holds 1,000,000 USD of play money).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import time


@dataclass(frozen=True)
class RiskManager:
    capital: float = 10_000.0          # USD the strategy may use (the starting equity)
    risk_per_trade: float = 0.005      # lose at most 0.5% of equity if the stop is hit
    max_position: float = 0.25         # at most 25% of equity in one symbol
    max_gross: float = 1.0             # at most 100% of equity across symbols (no leverage)
    max_daily_loss: float = 0.02       # down 2% on the day: flatten and stop until tomorrow
    long_only: bool = True             # a cash account cannot sell short
    max_entries_per_symbol: int = 1    # per day; also keeps clear of Japan's 差金決済 rule in a cash account
    no_entry_after: time = time(15, 30)

    def shares(self, direction: int, price: float, stop: float, equity: float, gross_used: float) -> int:
        """Signed shares for a new position, or 0.

        Size from the stop: risk_per_trade x equity / |price - stop| shares, capped by max_position and
        by what is left under max_gross (``gross_used``: USD already in other positions). Without a
        usable stop (NaN, or on the wrong side of the price) only the caps apply.
        """
        if direction == 0 or price <= 0 or equity <= 0:
            return 0
        if direction < 0 and self.long_only:
            return 0
        cap_value = min(self.max_position * equity, max(self.max_gross * equity - gross_used, 0.0))
        n = cap_value / price
        distance = (price - stop) * direction if stop is not None and math.isfinite(stop) else math.nan
        if distance > 0:
            n = min(n, self.risk_per_trade * equity / distance)
        return direction * int(math.floor(n))
