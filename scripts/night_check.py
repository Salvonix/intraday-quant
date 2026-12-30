"""Read-only check: what moomoo OpenD gives for the US night session (21:00-04:00 New York).

    python scripts/night_check.py                     # SPY, QQQ, NVDA, TSLA, AAPL; last 10 days
    python scripts/night_check.py --symbols SPY NVDA --days 5

For each symbol it asks OpenD for 1-minute bars of every session (``Session.ALL``: OpenD's history
does not take OVERNIGHT alone) and prints per New York hour how many bars there are, the median volume
per bar and the median high-low range in basis points, then compares the night session (21:00-04:00
New York) with the regular one (09:30-16:00): how much thinner it is, and how far back the history
goes. It also shows the latest quote and, from the order book, the bid-ask spread right now.

Sends no orders and changes nothing. Needs moomoo OpenD running and logged in (python -m pip install
-e ".[broker]" for the SDK). Run it during Tokyo daytime (the night session is 11:00-18:00 Tokyo in
US winter, 10:00-17:00 in summer) to also see live night quotes.
"""
from __future__ import annotations

import argparse
import socket
import sys
from datetime import date, timedelta

import pandas as pd

NY = "America/New_York"


def opend_listening(host: str, port: int, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def history(ctx, mm, code: str, start: str, end: str, session) -> pd.DataFrame:
    """All 1-minute K-lines between two dates for one session type (follows the pages)."""
    frames, key = [], None
    for _ in range(500):                     # 1,000 bars a page; 60 days of all sessions is ~85 pages
        ret, data, key = ctx.request_history_kline(code, start=start, end=end, ktype=mm.KLType.K_1M,
                                                   autype=mm.AuType.NONE, max_count=1000, page_req_key=key,
                                                   session=session)
        if ret != mm.RET_OK:
            raise RuntimeError(str(data))
        frames.append(data)
        if key is None:
            break
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def by_hour(k: pd.DataFrame) -> pd.DataFrame:
    """Bars, median volume and median range (bp) per New York hour of the K-line's time."""
    t = pd.to_datetime(k["time_key"])
    rng = (k["high"] - k["low"]) / k["close"] * 1e4
    df = pd.DataFrame({"hour": t.dt.hour, "volume": k["volume"], "range_bp": rng})
    out = df.groupby("hour").agg(bars=("volume", "size"), median_volume=("volume", "median"),
                                 median_range_bp=("range_bp", "median"))
    return out.round(1)


def session_of(time_key: pd.Series) -> pd.Series:
    """'night' (21:00-04:00 New York), 'regular' (09:30-16:00) or 'other' for each K-line time."""
    t = pd.to_datetime(time_key)
    minute = t.dt.hour * 60 + t.dt.minute
    night = (minute > 21 * 60) | (minute <= 4 * 60)          # K-lines are stamped with their end
    regular = (minute > 9 * 60 + 30) & (minute <= 16 * 60)
    names = ["night" if n else "regular" if r else "other" for n, r in zip(night, regular, strict=True)]
    return pd.Series(names, index=time_key.index)


def compare(k: pd.DataFrame) -> str:
    """One line: the night session's median volume and range against the regular session's."""
    s = session_of(k["time_key"])
    rng = (k["high"] - k["low"]) / k["close"] * 1e4
    med = {n: (k["volume"][s == n].median(), rng[s == n].median()) for n in ("night", "regular")}
    (nv, nr), (rv, rr) = med["night"], med["regular"]
    if not (nv > 0 and rv > 0):
        return "night vs regular: not enough bars of both"
    return (f"night vs regular: median volume {nv:,.0f} vs {rv:,.0f} a minute ({rv / nv:,.0f}x thinner), "
            f"median 1-minute range {nr:.1f} vs {rr:.1f} bp")


def spread(ctx, mm, code: str) -> None:
    """The bid-ask spread now, from the top of the order book (any session)."""
    ret, err = ctx.subscribe([code], [mm.SubType.QUOTE, mm.SubType.ORDER_BOOK], subscribe_push=False,
                             session=mm.Session.ALL)
    if ret != mm.RET_OK:
        print(f"  subscription: {err}")
        return
    ret, q = ctx.get_stock_quote([code])
    if ret == mm.RET_OK and not q.empty:
        cols = [c for c in ("data_date", "data_time", "last_price", "overnight_price", "overnight_volume")
                if c in q.columns]
        print("  latest quote: " + ", ".join(f"{c}={q[c].iloc[0]}" for c in cols))
    ret, book = ctx.get_order_book(code, num=1)
    if ret != mm.RET_OK or not book.get("Bid") or not book.get("Ask"):
        print(f"  order book: {book if ret != mm.RET_OK else 'empty (no session trading now?)'}")
        return
    bid, ask = float(book["Bid"][0][0]), float(book["Ask"][0][0])
    mid = (bid + ask) / 2
    print(f"  order book now: bid {bid} x {book['Bid'][0][1]}, ask {ask} x {book['Ask'][0][1]}, "
          f"spread {ask - bid:.2f} USD = {(ask - bid) / mid * 1e4:.1f} bp")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Read-only check of the US night session through OpenD")
    p.add_argument("--symbols", nargs="+", default=["SPY", "QQQ", "NVDA", "TSLA", "AAPL"])
    p.add_argument("--days", type=int, default=10)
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

    end = date.today()
    start = end - timedelta(days=a.days)
    ctx = mm.OpenQuoteContext(host=a.host, port=a.port)
    try:
        for s in a.symbols:
            code = f"US.{s}"
            print(f"\n==== {s} ====")
            try:
                k = history(ctx, mm, code, str(start), str(end), mm.Session.ALL)
            except Exception as exc:
                print(f"  history: error: {exc}")
                k = pd.DataFrame()
            if k.empty:
                print("  history: no bars")
            else:
                print(f"  {len(k)} bars from {k['time_key'].iloc[0]} to {k['time_key'].iloc[-1]}"
                      " (New York time)")
                print("    per New York hour:")
                print("    " + by_hour(k).to_string().replace("\n", "\n    "))
                print("    " + compare(k))
            spread(ctx, mm, code)
    finally:
        ctx.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
