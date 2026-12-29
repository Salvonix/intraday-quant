"""Sessions for a backtest, read from the store, with the sessions the data checks reject left out."""
from __future__ import annotations

from datetime import date

import pandas as pd

from intraday import checks, store


def load_sessions(root, symbols, start: date | None = None, end: date | None = None,
                  skip_errors: bool = True) -> tuple[list[tuple[date, dict]], list[tuple[date, str]]]:
    """``([(day, {symbol: bars})...], [(day, reason)...])`` for the sessions stored for any of ``symbols``.

    A session is left out (and listed with the reason) if a symbol has no bars that day, or, with
    ``skip_errors``, if the data checks find an error in any symbol's bars (2026-12-24, for instance,
    when Yahoo has no bars after 12:45 for the NYSE-listed symbols). Trading on the rest of that day
    would make the backtest depend on which symbols happened to be complete.
    """
    symbols = [s.upper() for s in symbols]
    days = sorted(set().union(*[store.sessions(root, s) for s in symbols])) if symbols else []
    out, skipped = [], []
    for day in days:
        if (start and day < start) or (end and day > end):
            continue
        bars, reason = {}, None
        for s in symbols:
            path = store.bars_path(root, s, day)
            if not path.exists():
                reason = f"no bars for {s}"
                break
            b = pd.read_parquet(path)
            errors = [i for i in checks.check_bars(b, s, day) if i.severity == "error"] if skip_errors else []
            if errors:
                reason = f"{s}: {errors[0].kind} ({errors[0].detail})"
                break
            bars[s] = b
        if reason:
            skipped.append((day, reason))
        else:
            out.append((day, bars))
    return out, skipped
