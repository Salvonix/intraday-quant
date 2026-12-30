"""Write an HTML report of a backtest or a live journal: price charts with every trade, equity, a trade list.

    python -m intraday.report --root ../intraday-quant-data --list
    python -m intraday.report --root ../intraday-quant-data --strategy "gap fade 2%"
    python -m intraday.report --root ../intraday-quant-data --strategy orb-15m-2r --start 2026-12-01
    python -m intraday.report --root ../intraday-quant-data --journal runs/live/<day>/orb-market-dry.jsonl

The page is one file (default runs/report-<strategy>.html); open it in a browser. Click a trade to see
its session: 1-minute candles, VWAP, the opening range, the previous close, the stop while the trade
was open, and every buy and sell. A strategy is named as in ``python -m intraday.strategies`` or by its
short form (lower case, words joined by "-").
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

from intraday import universe
from intraday.backtest import RiskManager, run
from intraday.backtest.costs import moomoo_advanced, moomoo_basic
from intraday.backtest.data import load_sessions, regular_bars
from intraday.live.journal import read as read_journal
from intraday.report.build import from_journal, from_result
from intraday.report.template import render
from intraday.strategies.__main__ import all_variants


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def find(variants: dict, name: str):
    if name in variants:
        return name, variants[name]
    by_slug = {slug(k): k for k in variants}
    if slug(name) in by_slug:
        k = by_slug[slug(name)]
        return k, variants[k]
    return None, None


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m intraday.report", description=__doc__.splitlines()[0])
    p.add_argument("--root", default="data")
    p.add_argument("--strategy", help="a variant name or its short form (see --list)")
    p.add_argument("--journal", help="a live/paper/dry/replay journal (.jsonl) instead of a backtest")
    p.add_argument("--list", action="store_true", help="list the strategies and their short names")
    p.add_argument("--symbols", nargs="*", default=None, help="default: the index ETFs and the 10 stocks")
    p.add_argument("--start", type=date.fromisoformat)
    p.add_argument("--end", type=date.fromisoformat)
    p.add_argument("--capital", type=float, default=10_000.0)
    p.add_argument("--course", choices=["basic", "advanced"], default="basic")
    p.add_argument("--slippage", type=float, default=2.0)
    p.add_argument("--out", help="output file (default runs/report-<name>.html)")
    a = p.parse_args(argv)

    variants = all_variants(a.root)
    if a.list:
        for k in variants:
            print(f"{slug(k):45s} {k}")
        return 0

    if a.journal:
        if not Path(a.journal).exists():
            found = sorted(Path("runs/live").glob("*/*.jsonl"))
            print(f"no journal at {a.journal}" + ("; journals here:\n  " + "\n  ".join(map(str, found))
                                                 if found else "; the live runner writes them in runs/live/"),
                  file=sys.stderr)
            return 1
        journal = read_journal(a.journal)
        name = Path(a.journal).stem
        data = from_journal(journal, lambda d, s: regular_bars(a.root, s, d), f"Journal {name}", a.capital)
    else:
        if not a.strategy:
            p.error("give --strategy (see --list) or --journal")
        name, strategy = find(variants, a.strategy)
        if strategy is None:
            print(f"unknown strategy {a.strategy!r}; see --list", file=sys.stderr)
            return 1
        symbols = a.symbols or list(dict.fromkeys(universe.ETFS + universe.STOCKS))
        sessions, _ = load_sessions(a.root, symbols, a.start, a.end)
        if not sessions:
            print("no sessions stored for those dates", file=sys.stderr)
            return 1
        costs = (moomoo_basic if a.course == "basic" else moomoo_advanced)(a.slippage)
        result = run(sessions, strategy, RiskManager(capital=a.capital), costs)
        data = from_result(result, sessions, name, a.capital)
    out = Path(a.out or f"runs/report-{slug(name)}.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(data), encoding="utf-8")
    print(f"{len(data['trades'])} trades -> {out} ({out.stat().st_size / 1e6:.1f} MB); open it in a browser")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
