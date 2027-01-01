"""Read-only: buying power, cash and the stocks held, from moomoo OpenD.

    python scripts/account.py                 # the paper account (TrdEnv.SIMULATE)
    python scripts/account.py --real          # the real account (read only: no orders, no unlock)
    python scripts/account.py --real --currency JPY

Prints the account summary (total assets, cash, market value, buying power, cash you can withdraw,
unrealized and realized P&L) and every US position (quantity, sellable quantity, average cost,
current price, value, P&L). Queries only: nothing is sent, and the trade password is never needed or
asked for. Needs OpenD running and logged in.

Keep the output to yourself: it is your account. Nothing here is written to disk.
"""
from __future__ import annotations

import argparse
import socket
import sys

import pandas as pd

SUMMARY = [("total_assets", "Total assets"), ("cash", "Cash"), ("market_val", "Market value of positions"),
           ("power", "Buying power"), ("net_cash_power", "Buying power from cash only"),
           ("avl_withdrawal_cash", "Cash you can withdraw"), ("frozen_cash", "Cash held for open orders"),
           ("unrealized_pl", "Unrealized P&L"), ("realized_pl", "Realized P&L"),
           ("us_cash", "USD cash"), ("jp_cash", "JPY cash")]
POSITIONS = [("code", "Code"), ("stock_name", "Name"), ("qty", "Qty"), ("can_sell_qty", "Sellable"),
             ("average_cost", "Avg cost"), ("nominal_price", "Price"), ("market_val", "Value"),
             ("pl_val", "P&L"), ("pl_ratio", "P&L %"), ("today_pl_val", "Today P&L")]


def opend_listening(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def number(v) -> str:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return "–"
    return "–" if x != x else f"{x:,.2f}"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Read-only: buying power, cash and positions from moomoo OpenD")
    p.add_argument("--real", action="store_true", help="the real account (default: the paper account)")
    p.add_argument("--currency", default="USD", choices=["USD", "JPY"], help="currency of the summary")
    p.add_argument("--acc-id", type=int, default=0, help="account id (default: the first one of that kind)")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=11111)
    a = p.parse_args(argv)

    try:
        import moomoo as mm
    except ImportError:
        print('moomoo-api is not installed: .venv\\Scripts\\python.exe -m pip install -e ".[broker]"')
        return 1
    if not opend_listening(a.host, a.port):
        print(f"OpenD is not running on {a.host}:{a.port}: start moomoo OpenD, log in, and run this again")
        return 1

    env = mm.TrdEnv.REAL if a.real else mm.TrdEnv.SIMULATE
    ctx = mm.OpenSecTradeContext(filter_trdmarket=mm.TrdMarket.US, host=a.host, port=a.port,
                                 security_firm=mm.SecurityFirm.FUTUJP)
    try:
        acc_id = a.acc_id
        if not acc_id:
            ret, accs = ctx.get_acc_list()
            if ret != mm.RET_OK:
                print(f"accounts: {accs}")
                return 1
            mine = accs[accs["trd_env"] == env]
            if mine.empty:
                print(f"no {env} account in OpenD")
                return 1
            acc_id = int(mine["acc_id"].iloc[0])
            kind = mine["acc_type"].iloc[0] if "acc_type" in mine else ""
        else:
            kind = ""
        print(f"{'REAL' if a.real else 'PAPER'} account {acc_id} {kind}".rstrip())

        ret, info = ctx.accinfo_query(trd_env=env, acc_id=acc_id, refresh_cache=True,
                                      currency=getattr(mm.Currency, a.currency))
        if ret != mm.RET_OK:
            print(f"account info: {info}")
            return 1
        row = info.iloc[0]
        print(f"\nSummary ({a.currency}):")
        for key, label in SUMMARY:
            if key in info.columns and number(row[key]) != "–":
                print(f"  {label:<30} {number(row[key]):>16}")

        ret, pos = ctx.position_list_query(trd_env=env, acc_id=acc_id, refresh_cache=True)
        if ret != mm.RET_OK:
            print(f"positions: {pos}")
            return 1
        pos = pos[pos["qty"].astype(float) != 0] if len(pos) else pos
        print(f"\nPositions: {len(pos)}")
        if len(pos):
            cols = [(k, lbl) for k, lbl in POSITIONS if k in pos.columns]
            table = pd.DataFrame({lbl: pos[k] for k, lbl in cols})
            for k, lbl in cols:
                if k not in ("code", "stock_name", "qty", "can_sell_qty"):
                    table[lbl] = table[lbl].map(number)
            with pd.option_context("display.width", 200, "display.max_columns", 20):
                print(table.to_string(index=False))
    finally:
        ctx.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
