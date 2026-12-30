"""Where orders go: a dry run (nothing leaves the PC) or moomoo OpenD (paper by default).

Both brokers fill market orders and report the fill as ``Fill(qty, price)`` (signed qty: + bought,
- sold). The runner keeps its own positions from these fills; the broker's account (moomoo's paper
account holds 1,000,000 USD of play money) is never used for sizing.

**Real money.** moomoo's ``place_order`` defaults to the REAL environment. This module always passes
the environment explicitly, and ``MoomooBroker`` refuses REAL unless constructed with
``allow_live=True``, which only ``python -m intraday.live --live`` does, after a typed confirmation.
Unlocking real trading (the trade password) is done in OpenD itself, never by this code.
"""
from __future__ import annotations

import time as _time
from collections.abc import Callable
from dataclasses import dataclass

import pandas as pd


@dataclass(frozen=True)
class Fill:
    qty: int          # signed: + bought, - sold
    price: float
    order_id: str = ""


class BrokerError(RuntimeError):
    pass


class DryRunBroker:
    """Fills every market order at once at the price ``price_fn(symbol)`` returns; sends nothing.

    ``price_fn`` is the live feed's latest price in a dry run, or the next bar's open in a replay.
    """

    def __init__(self, price_fn: Callable[[str], float], slippage_bps: float = 0.0):
        self.price_fn = price_fn
        self.slippage_bps = slippage_bps
        self.positions: dict[str, int] = {}
        self.orders: list[dict] = []

    def market(self, symbol: str, qty: int, remark: str = "") -> Fill:
        price = self.price_fn(symbol) * (1 + (1 if qty > 0 else -1) * self.slippage_bps / 1e4)
        oid = f"dry-{len(self.orders) + 1}"
        self.orders.append(dict(order_id=oid, symbol=symbol, qty=qty, price=price, remark=remark))
        self.positions[symbol] = self.positions.get(symbol, 0) + qty
        return Fill(qty, price, oid)

    def broker_positions(self) -> dict[str, int]:
        return {s: q for s, q in self.positions.items() if q}

    def close(self) -> None:
        pass


class MoomooBroker:
    """Market orders through moomoo OpenD for US stocks.

    ``env``: "paper" (TrdEnv.SIMULATE, the default) or "live" (TrdEnv.REAL, needs ``allow_live``).
    ``acc_id``: the account to use; default the first US account of that environment.
    """

    STATUS_DONE = {"FILLED_ALL", "CANCELLED_PART", "CANCELLED_ALL", "FAILED", "SUBMIT_FAILED", "DISABLED",
                   "DELETED", "FILL_CANCELLED"}

    def __init__(self, env: str = "paper", host: str = "127.0.0.1", port: int = 11111, acc_id: int = 0,
                 allow_live: bool = False, fill_timeout: float = 30.0):
        import moomoo as mm

        if env not in ("paper", "live"):
            raise ValueError("env must be 'paper' or 'live'")
        if env == "live" and not allow_live:
            raise BrokerError("real-money trading needs allow_live=True (python -m intraday.live --live)")
        self.mm = mm
        self.env = mm.TrdEnv.SIMULATE if env == "paper" else mm.TrdEnv.REAL
        self.fill_timeout = fill_timeout
        self.ctx = mm.OpenSecTradeContext(filter_trdmarket=mm.TrdMarket.US, host=host, port=port,
                                          security_firm=mm.SecurityFirm.FUTUJP)
        self.acc_id = acc_id or self._first_account()

    def _first_account(self) -> int:
        ret, accs = self.ctx.get_acc_list()
        if ret != self.mm.RET_OK:
            raise BrokerError(f"get_acc_list: {accs}")
        mine = accs[accs["trd_env"] == self.env]
        if mine.empty:
            raise BrokerError(f"no {self.env} account in OpenD")
        return int(mine["acc_id"].iloc[0])

    def market(self, symbol: str, qty: int, remark: str = "") -> Fill:
        mm = self.mm
        side = mm.TrdSide.BUY if qty > 0 else mm.TrdSide.SELL
        ret, data = self.ctx.place_order(price=0.0, qty=abs(qty), code=f"US.{symbol}", trd_side=side,
                                         order_type=mm.OrderType.MARKET, trd_env=self.env, acc_id=self.acc_id,
                                         remark=remark[:60] or None, time_in_force=mm.TimeInForce.DAY)
        if ret != mm.RET_OK:
            raise BrokerError(f"place_order {symbol} {qty}: {data}")
        oid = str(data["order_id"].iloc[0])
        deadline = _time.monotonic() + self.fill_timeout
        row = None
        while _time.monotonic() < deadline:
            ret, orders = self.ctx.order_list_query(order_id=oid, trd_env=self.env, acc_id=self.acc_id,
                                                    refresh_cache=True)
            if ret == mm.RET_OK and not orders.empty:
                row = orders.iloc[0]
                if str(row["order_status"]) in self.STATUS_DONE:
                    break
            _time.sleep(0.5)
        if row is None or str(row["order_status"]) not in self.STATUS_DONE:
            self.ctx.modify_order(mm.ModifyOrderOp.CANCEL, oid, 0, 0, trd_env=self.env, acc_id=self.acc_id)
        filled = int(row["dealt_qty"]) if row is not None else 0
        if filled == 0:
            raise BrokerError(f"order {oid} ({symbol} {qty}) not filled: "
                              f"{row['order_status'] if row is not None else 'no status'}")
        sign = 1 if qty > 0 else -1
        return Fill(sign * filled, float(row["dealt_avg_price"]), oid)

    def broker_positions(self) -> dict[str, int]:
        ret, pos = self.ctx.position_list_query(trd_env=self.env, acc_id=self.acc_id, refresh_cache=True)
        if ret != self.mm.RET_OK:
            raise BrokerError(f"position_list_query: {pos}")
        out = {}
        for _, r in pos.iterrows():
            q = int(r["qty"]) * (-1 if str(r.get("position_side", "LONG")) == "SHORT" else 1)
            if q:
                out[str(r["code"]).split(".", 1)[-1]] = q
        return out

    def close(self) -> None:
        self.ctx.close()


def now_utc() -> pd.Timestamp:
    return pd.Timestamp.now(tz="UTC")
