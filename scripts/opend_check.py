"""Check what this machine's moomoo OpenD gives the project. Read-only: no orders.

Start OpenD and log in first, then:

    pip install moomoo-api
    python scripts/opend_check.py                       # OpenD on 127.0.0.1:11111
    python scripts/opend_check.py --host 127.0.0.1 --port 11111 --symbol SPY

It prints:
  1. OpenD's state: logged in for quotes and trading, US market state, server time.
  2. The trading accounts: real and simulated (paper), and which have US trading.
  3. The paper account's cash, if there is one (paper only: the real account is not queried).
  4. A US stock snapshot, with its update time, to see whether quotes are real-time.
  5. The nearest option expiry and the at-the-money call and put, with bid, ask and implied vol.

It never places, changes or cancels an order and never asks for the trade password.
"""
from __future__ import annotations

import argparse
import socket
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd

try:
    from moomoo import (
        RET_OK,
        OpenQuoteContext,
        OpenSecTradeContext,
        SecurityFirm,
        TrdEnv,
        TrdMarket,
    )
except ImportError:
    sys.exit("moomoo-api is not installed: pip install moomoo-api")

NY = ZoneInfo("America/New_York")
pd.set_option("display.width", 160)
pd.set_option("display.max_columns", 20)


def title(text: str) -> None:
    print(f"\n=== {text}")


def show(ret, data, columns=None) -> pd.DataFrame | None:
    """Print a result (or its error) and return the data when it succeeded."""
    if ret != RET_OK:
        print(f"  error: {data}")
        return None
    if isinstance(data, pd.DataFrame):
        cols = [c for c in (columns or data.columns) if c in data.columns]
        print(data[cols].to_string(index=False) if len(data) else "  (empty)")
    else:
        print(f"  {data}")
    return data


def check_state(quote: OpenQuoteContext) -> None:
    title("OpenD state")
    ret, state = quote.get_global_state()
    if ret != RET_OK:
        print(f"  error: {state}")
        return
    for key in ("qot_logined", "trd_logined", "market_us", "server_ver", "timestamp"):
        if key in state:
            value = state[key]
            if key == "timestamp":
                value = datetime.fromtimestamp(int(value), NY).strftime("%Y-%m-%d %H:%M:%S New York")
            print(f"  {key:12} {value}")


def check_accounts(host: str, port: int) -> None:
    title("Trading accounts (moomoo Japan, US market)")
    trade = OpenSecTradeContext(filter_trdmarket=TrdMarket.US, host=host, port=port,
                                security_firm=SecurityFirm.FUTUJP)
    try:
        accounts = show(*trade.get_acc_list(),
                        columns=["acc_id", "trd_env", "acc_type", "sim_acc_type", "trdmarket_auth",
                                 "acc_status", "security_firm"])
        if accounts is None or accounts.empty:
            print("  no account listed for moomoo Japan with US trading")
            return
        paper = accounts[accounts["trd_env"] == TrdEnv.SIMULATE]
        real = accounts[accounts["trd_env"] == TrdEnv.REAL]
        print(f"\n  real accounts: {len(real)}, paper (simulated) accounts: {len(paper)}")
        if paper.empty:
            print("  no US paper account: open paper trading in the moomoo app first")
            return
        acc_id = int(paper["acc_id"].iloc[0])
        title(f"Paper account {acc_id}: cash and buying power (USD)")
        show(*trade.accinfo_query(trd_env=TrdEnv.SIMULATE, acc_id=acc_id, currency="USD"),
             columns=["total_assets", "cash", "power", "market_val", "currency"])
    finally:
        trade.close()


def check_stock(quote: OpenQuoteContext, code: str) -> float | None:
    title(f"Snapshot {code}")
    snap = show(*quote.get_market_snapshot([code]),
                columns=["code", "update_time", "last_price", "bid_price", "ask_price",
                         "bid_vol", "ask_vol", "volume", "prev_close_price"])
    if snap is None or snap.empty:
        return None
    now = datetime.now(NY)
    print(f"\n  now: {now:%Y-%m-%d %H:%M:%S} New York. During the session the update time should be")
    print("  within a few seconds of now; minutes behind would mean delayed quotes.")
    return float(snap["last_price"].iloc[0])


def check_options(quote: OpenQuoteContext, code: str, spot: float) -> None:
    title(f"Option expiries for {code} (first 5)")
    ret, expiries = quote.get_option_expiration_date(code=code)
    if ret != RET_OK or expiries.empty:
        print(f"  error: {expiries}" if ret != RET_OK else "  (no expiries)")
        return
    show(ret, expiries.head(5), columns=["strike_time", "option_expiry_date_distance"])
    first = str(expiries["strike_time"].iloc[0])

    title(f"At-the-money options expiring {first} (spot {spot:.2f})")
    ret, chain = quote.get_option_chain(code=code, start=first, end=first)
    if ret != RET_OK or chain.empty:
        print(f"  error: {chain}" if ret != RET_OK else "  (empty chain)")
        return
    strikes = chain["strike_price"].astype(float)
    atm = strikes.iloc[(strikes - spot).abs().argsort().iloc[0]]
    codes = chain.loc[strikes == atm, "code"].tolist()
    show(*quote.get_market_snapshot(codes),
         columns=["code", "update_time", "bid_price", "ask_price", "last_price",
                  "option_implied_volatility", "option_delta", "option_open_interest"])
    print("\n  implied volatility is in percent (e.g. 12.5 = 12.5%).")


def opend_listening(host: str, port: int, timeout: float = 3.0) -> bool:
    """Whether something accepts connections on OpenD's port (the SDK would retry forever)."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Read-only check of moomoo OpenD for intraday-quant")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=11111)
    p.add_argument("--symbol", default="SPY", help="US symbol to check (default: SPY)")
    a = p.parse_args(argv)
    code = f"US.{a.symbol.upper()}"
    if not opend_listening(a.host, a.port):
        print(f"OpenD is not reachable on {a.host}:{a.port}: start OpenD, log in, and check its API port.")
        return 1

    quote = OpenQuoteContext(host=a.host, port=a.port)
    try:
        check_state(quote)
        spot = check_stock(quote, code)
        if spot:
            check_options(quote, code, spot)
    finally:
        quote.close()
    check_accounts(a.host, a.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
