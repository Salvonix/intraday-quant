"""Compare the strategies on the stored sessions.

    python -m intraday.strategies --root data
    python -m intraday.strategies --root data --capital 10000 --course advanced --slippage 2

Trades the index ETFs and the stocks of intraday.universe (SPY doubles as the market), on the
sessions the data checks accept, and prints one row per variant (see intraday.strategies.evaluate).
The dealer-gamma variants trade only on sessions with SPY chain snapshots; on the others they stay flat.
"""
from __future__ import annotations

import argparse
import math

import pandas as pd

from intraday import universe
from intraday.backtest import RiskManager
from intraday.backtest.costs import moomoo_advanced, moomoo_basic
from intraday.backtest.data import load_sessions
from intraday.strategies import (
    ORB,
    GammaRegime,
    Gap,
    Hold,
    IntradayMomentum,
    QuietBreakout,
    RelativeStrength,
    VWAPRevert,
)
from intraday.strategies.evaluate import compare, out_of_sample_table, walk_forward

VARIANTS = {
    "hold SPY (benchmark)": Hold("SPY"),
    "ORB 15m, 2R": ORB(),
    "ORB 15m, to the close": ORB(reward=math.inf),
    "ORB 30m, 2R": ORB(minutes=30),
    "ORB 15m, 2R, stop at mid": ORB(stop="mid"),
    "ORB 15m, 2R, with market": ORB(with_market=True),
    "ORB 15m, 2R, rel. volume >= 1.5": ORB(min_rvol=1.5),
    "VWAP revert 2σ": VWAPRevert(),
    "VWAP revert 2σ, exit at -0.5σ": VWAPRevert(exit_z=0.5),
    "VWAP revert 2.5σ": VWAPRevert(entry_z=2.5, stop_z=4.0),
    "VWAP revert 2σ, with market": VWAPRevert(with_market=True),
    "VWAP revert 2σ, max 3σ": VWAPRevert(max_z=3.0),
}


def round_two(root: str) -> dict:
    """Strategies built for few trades and large moves (see the README's Results so far)."""
    return {
        "gap and go 2%": Gap("go", 0.02),
        "gap and go 2%, pre-market volume >= 2x": Gap("go", 0.02, min_pre_rvol=2.0, root=root),
        "gap fade 2%": Gap("fade", 0.02),
        "gap fade 2%, pre-market volume < 1x": Gap("fade", 0.02, max_pre_rvol=1.0, root=root),
        "relative strength 10:30, top 1": RelativeStrength(),
        "relative strength 10:30, top 2, 1%": RelativeStrength(top=2, min_excess=0.01),
        "intraday momentum 0.5% (SPY, QQQ)": IntradayMomentum(),
        "intraday momentum 1% (SPY, QQQ)": IntradayMomentum(min_move=0.01),
        "quiet breakout (yesterday < 0.7 ATR)": QuietBreakout(),
    }


def all_variants(root: str, options: bool = True) -> dict:
    """Every variant the comparison runs, by name (the gamma and expected-move ones need optlib)."""
    variants = dict(VARIANTS) | round_two(root)
    if options:
        variants |= {
            "gamma regime (ORB if < 0, VWAP if > 0)": GammaRegime(root),
            "ORB only when gamma < 0": GammaRegime(root, revert=None),
            "VWAP revert only when gamma > 0": GammaRegime(root, trend=None),
            "breakout when SPY expected move >= 0.8%": QuietBreakout(max_range_ratio=None,
                                                                     min_expected_move=0.008, root=root),
        }
    return variants


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m intraday.strategies", description=__doc__.splitlines()[0])
    p.add_argument("--root", default="data")
    p.add_argument("--capital", type=float, default=10_000.0)
    p.add_argument("--course", choices=["basic", "advanced"], default="basic", help="moomoo fee course")
    p.add_argument("--slippage", type=float, default=2.0, help="basis points per side")
    p.add_argument("--source", choices=["auto", "bars", "allbars"], default="auto",
                   help="regular-session bars: OpenD all-session data where stored, else Yahoo (auto)")
    p.add_argument("--train", type=int, default=20, help="walk-forward: training sessions per window")
    p.add_argument("--test", type=int, default=5, help="walk-forward: test sessions per window")
    p.add_argument("--no-options", action="store_true",
                   help="skip the dealer-gamma variants (they need optlib and the chain snapshots)")
    a = p.parse_args(argv)

    symbols = list(dict.fromkeys(universe.ETFS + universe.STOCKS))
    sessions, skipped = load_sessions(a.root, symbols, source=a.source)
    print(f"{len(sessions)} sessions: {', '.join(str(d) for d, _ in sessions)}")
    for day, why in skipped:
        print(f"  skipped {day}: {why}")
    if not sessions:
        return 1
    variants = all_variants(a.root, options=not a.no_options)
    costs = (moomoo_basic if a.course == "basic" else moomoo_advanced)(a.slippage)
    returns: dict = {}
    table = compare(sessions, variants, RiskManager(capital=a.capital), costs, returns_out=returns)
    pct = ["total_return", "gross_return", "max_drawdown", "win_rate", "alpha"]
    shown = table.copy()
    shown[pct] = (shown[pct] * 100).round(2)
    with pd.option_context("display.width", 200, "display.max_columns", 20):
        print(shown.round(2).rename(columns={c: c + " %" for c in pct}).to_string())
    if len(sessions) < 100:
        print("\nA few weeks of sessions: differences between rows are mostly noise.")
    else:
        print(f"\n{len(sessions)} sessions. In-sample rows flatter whatever fits this period: "
              "judge by the walk-forward part below.")
    if len(sessions) >= a.train + a.test:
        windows, oos = walk_forward(returns, a.train, a.test, exclude=("hold SPY (benchmark)",))
        print(f"\nWalk-forward: choose the best variant on {a.train} sessions, hold it for the next {a.test}")
        shown = windows.copy()
        shown[["train_return", "test_return"]] = (shown[["train_return", "test_return"]] * 100).round(2)
        with pd.option_context("display.width", 200, "display.max_colwidth", 40):
            shown = shown.rename(columns={"train_return": "train %", "test_return": "test %"})
            print(shown.to_string(index=False))
            oos_table = out_of_sample_table(returns, oos)
            print(f"\nOver the {len(oos)} out-of-sample sessions (%):")
            print((oos_table * 100).round(2).to_string())
    else:
        print(f"\nWalk-forward needs at least {a.train + a.test} sessions ({len(sessions)} so far).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
