"""Command line for the collectors.

    python -m intraday.collect bars --root data                  # every symbol in the universe
    python -m intraday.collect bars --root data --symbols SPY QQQ
    python -m intraday.collect chains --root data                # SPY and QQQ, if the market is open
    python -m intraday.collect chains --root data --force        # take a snapshot now, open or not
    python -m intraday.collect status --root data                # what is stored, per session
    python -m intraday.collect check --root data                 # problems in the stored data
    python -m intraday.collect allbars --root data --days 60     # every session, from moomoo OpenD

Exit code 1 if a download failed or some symbols came back empty, or if check finds an error;
0 otherwise (including a chains run with the market closed, which has nothing to do).
"""
from __future__ import annotations

import argparse
import sys

import pandas as pd

from intraday import checks, store, universe
from intraday.collect import allbars, bars, chains


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m intraday.collect", description=__doc__.splitlines()[0])
    p.add_argument("what", choices=["bars", "chains", "allbars", "status", "check"])
    p.add_argument("--root", default="data", help="data folder (default: data)")
    p.add_argument("--symbols", nargs="*", default=None,
                   help="default: every symbol (bars) or the chain symbols (chains)")
    p.add_argument("--days", type=int, default=10,
                   help="status and check: last sessions; allbars: days to download (default: 10)")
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
        all_symbols = [s.upper() for s in (a.symbols or universe.ETFS + universe.STOCKS)]
        all_table = allbars.coverage(a.root, all_symbols)
        print("\nAll-session bars per New York day (from OpenD):")
        print("  none stored" if all_table.empty else all_table.tail(a.days).to_string())
        return 0

    if a.what == "check":
        bar_symbols = [s.upper() for s in (a.symbols or universe.collected())]
        chain_symbols = [s for s in universe.CHAINS if s in bar_symbols]
        table = checks.as_table(checks.check_store(a.root, bar_symbols, chain_symbols, days=a.days))
        if table.empty:
            print(f"no issues in the last {a.days} sessions")
            return 0
        n_err = int((table["severity"] == "error").sum())
        print(f"{n_err} error(s), {len(table) - n_err} warning(s) in the last {a.days} sessions:")
        with pd.option_context("display.width", 200, "display.max_colwidth", 100):
            print(table.to_string(index=False))
        return 1 if n_err else 0

    if a.what == "allbars":
        symbols = [s.upper() for s in (a.symbols or universe.ETFS + universe.STOCKS)]
        try:
            lines, failed = allbars.collect(symbols, a.root, days=a.days)
        except RuntimeError as exc:
            print(f"allbars: FAILED: {exc}", file=sys.stderr)
            return 1
        for line in lines:
            print(line)
        return 1 if failed else 0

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
