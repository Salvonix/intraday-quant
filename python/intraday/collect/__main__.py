"""Command line for the collectors.

    python -m intraday.collect bars --root data                  # every symbol in the universe
    python -m intraday.collect bars --root data --symbols SPY QQQ
    python -m intraday.collect status --root data                # bars stored per session and symbol

Exit code 1 if the download failed or some symbols came back empty, 0 otherwise.
"""
from __future__ import annotations

import argparse
import sys

from intraday import store, universe
from intraday.collect import bars


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m intraday.collect", description=__doc__.splitlines()[0])
    p.add_argument("what", choices=["bars", "status"])
    p.add_argument("--root", default="data", help="data folder (default: data)")
    p.add_argument("--symbols", nargs="*", default=None, help="default: every symbol in the universe")
    p.add_argument("--days", type=int, default=10, help="status: sessions to show (default: 10)")
    a = p.parse_args(argv)
    symbols = [s.upper() for s in (a.symbols or universe.collected())]

    if a.what == "status":
        table = store.coverage(a.root, symbols).tail(a.days)
        print("no bars stored" if table.empty else table.to_string())
        return 0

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
