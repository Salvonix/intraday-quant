"""Trading costs: broker commission and slippage.

Defaults are moomoo Japan's US-stock fees (checked 2026-12, tax included; check them again before
trusting a result: https://www.moomoo.com/jp/support/topic7_184):

* Basic course: 0.132% of the trade value, at most 22 USD and at least 0.01 USD per order.
* Advanced course: per share 0.00539 USD commission + 0.0055 USD platform fee + 0.006 USD clearing,
  at least 1.08 + 1.1 USD per order, at most 0.55% + 0.55% of the trade value.

Currency conversion is free at moomoo apart from a spread of about 0.03 yen per dollar; it is paid
once when funding the account, not per trade, so it is left out.

Slippage is charged on every fill as a fraction of the price: half the bid-ask spread plus whatever
the price moves while the order is filled. On 1-minute bars of liquid large caps a few basis points
per side is a conservative default; ``slippage_bps`` sets it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


def _cents_up(x: float) -> float:
    return math.ceil(round(x * 100, 6)) / 100


@dataclass(frozen=True)
class CostModel:
    """Commission per order, from a rate on the trade value and/or an amount per share."""
    rate: float = 0.0              # fraction of the trade value
    per_share: float = 0.0         # USD per share
    minimum: float = 0.0           # USD per order
    cap_rate: float = math.inf     # at most this fraction of the trade value
    cap: float = math.inf          # at most this many USD per order
    extra_per_share: float = 0.0   # USD per share outside the cap (clearing)
    slippage_bps: float = 2.0      # per side, in basis points of the price
    name: str = "custom"

    def commission(self, price: float, qty: float) -> float:
        """USD charged for one order of ``qty`` shares (sign ignored) at ``price``."""
        qty = abs(qty)
        if qty == 0:
            return 0.0
        value = price * qty
        fee = max(self.rate * value + self.per_share * qty, self.minimum)
        fee = min(fee, self.cap, self.cap_rate * value)
        return _cents_up(fee + self.extra_per_share * qty)

    def fill_price(self, price: float, side: int) -> float:
        """The price paid (side +1, buying) or received (side -1, selling) after slippage."""
        return price * (1.0 + side * self.slippage_bps / 1e4)


def moomoo_basic(slippage_bps: float = 2.0) -> CostModel:
    """moomoo Japan, US stocks, basic course: 0.132% (tax included), 0.01 to 22 USD per order."""
    return CostModel(rate=0.00132, minimum=0.01, cap=22.0, slippage_bps=slippage_bps, name="moomoo basic")


def moomoo_advanced(slippage_bps: float = 2.0) -> CostModel:
    """moomoo Japan, US stocks, advanced course (tax included): per-share fees with a minimum per order."""
    return CostModel(per_share=0.00539 + 0.0055, minimum=1.08 + 1.1, cap_rate=0.0055 + 0.0055,
                     extra_per_share=0.006, slippage_bps=slippage_bps, name="moomoo advanced")


def zero_cost() -> CostModel:
    """No commission and no slippage (to measure what costs take away)."""
    return CostModel(slippage_bps=0.0, name="zero")
