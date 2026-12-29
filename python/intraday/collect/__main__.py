"""Command line for the collectors.

    python -m intraday.collect bars --root data                  # every symbol in the universe
    python -m intraday.collect bars --root data --symbols SPY QQQ
    python -m intraday.collect chains --root data                # SPY and QQQ, if the market is open
    python -m intraday.collect chains --root data --force        # take a snapshot now, open or not
    python -m intraday.collect status --root data                # what is stored, per session

Exit code 1 if a download failed or some symbols came back empty, 0 otherwise (including a
chains run with the market closed, which has nothing to do).
"""
from __future__ import annotations

import argparse
import sys

from intraday import store, universe
from intraday.collect import bars, chains


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m intraday.collect", description=__doc__.splitlines()[0])
    p.add_argument("what", choices=["bars", "chains", "status"])
    p.add_argument("--root", default="data", help="data folder (default: data)")
    p.add_argument("--symbols", nargs="*", default=None,
                   help="default: every symbol (bars) or the chain symbols (chains)")
    p.add_argument("--days", type=int, default=10, help="status: sessions to show (default: 10)")
    p.add_argument("--force", action="store_true", help="chains: snapshot now, even if closed or not due")
    p.add_argument("--max-days", type=int, default=chains.MAX_DAYS,
                   help=f"chains: farthest expiry in days (default: {chains.MAX_DAYS})")
    p.add_argument("--moneyness", type=float, default=chains.MONEYNESS,
                   help=f"chains: keep strikes within this share of spot (default: {chains.MONEYNESS})")
    a = p.parse_args(argv)

    if a.what == "status":
        bar_table = store.coverage(a.root, [s.upper() for s in (a.symbols or universe.collected())])
        chain_table = store.chain_counts(a.root, [s.upper() for s in (a.symbols or universe.CHAINS)])
        print("Bars per session (390 = full day, 210 = early close):")
        print("  none stored" if bar_table.empty else bar_table.tail(a.days).to_string())
        print("\nChain snapshots per session:")
        print("  none stored" if chain_table.empty else chain_table.tail(a.days).to_string())
        return 0

    if a.what == "chains":
        symbols = [s.upper() for s in (a.symbols or universe.CHAINS)]
        lines, failed = chains.collect(symbols, a.root, force=a.force, max_days=a.max_days,
                                       moneyness=a.moneyness)
        for line in lines:
            print(line)
        return 1 if failed else 0

    symbols = [s.upper() for s in (a.symbols or universe.collected())]
    try:
        lines, empty = bars.collect(symbols, a.root)
    except RuntimeError as exc:
        print(f"bars: FAILED: {exc}", file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    if empty:
        print(f"no bars for: {', '.join(empty)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
