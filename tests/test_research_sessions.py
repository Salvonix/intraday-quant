import math
from datetime import date

import numpy as np
import pandas as pd
import pytest

from intraday.collect.allbars import ALLBAR_COLUMNS, allbars_path, session_of
from intraday.research import sessions
from intraday.store import write_parquet

NY = "America/New_York"


def day_bars(day: str, prices: dict, base: float = 100.0, volume=100) -> pd.DataFrame:
    """1,440 bars of one New York day at ``base``, with closes set at the given HH:MM bars."""
    ts = pd.date_range(f"{day} 00:00", periods=1440, freq="1min", tz=NY)
    close = np.full(1440, base)
    for hhmm, px in prices.items():
        h, m = map(int, hhmm.split(":"))
        close[h * 60 + m] = px
    b = pd.DataFrame({"ts": ts.tz_convert("UTC"), "open": close, "high": close, "low": close, "close": close,
                      "volume": volume})
    b["session"] = session_of(ts.to_series(index=b.index))
    return b[ALLBAR_COLUMNS]


def two_days():
    mon = day_bars("2026-12-14", {"19:59": 100.0, "22:59": 101.0})
    tue = day_bars("2026-12-15", {"03:59": 102.0, "09:29": 101.0, "15:59": 103.02})
    return pd.concat([mon, tue], ignore_index=True)


def test_checkpoint_prices():
    p = sessions.checkpoint_prices(two_days())
    assert p.loc[date(2026, 12, 14), "prev"] == 100.0 and p.loc[date(2026, 12, 14), "mid"] == 101.0
    assert p.loc[date(2026, 12, 15), "night"] == 102.0 and p.loc[date(2026, 12, 15), "close"] == 103.02


def test_vwap_window_smooths_a_bounce():
    b = two_days()
    p1 = sessions.checkpoint_prices(b, window=1)
    p3 = sessions.checkpoint_prices(b, window=3)          # 22:57, 22:58 at 100, 22:59 at 101
    assert p1.loc[date(2026, 12, 14), "mid"] == 101.0
    assert p3.loc[date(2026, 12, 14), "mid"] == pytest.approx((100 + 100 + 101) / 3)


def test_session_returns_close_to_close():
    r = sessions.session_returns(two_days())
    row = r.loc[date(2026, 12, 15)]
    assert row["night1"] == pytest.approx(100.0)                     # 100 -> 101
    assert row["night2"] == pytest.approx((102 / 101 - 1) * 1e4)
    assert row["night"] == pytest.approx(200.0)                      # 100 -> 102
    assert row["pre"] == pytest.approx((101 / 102 - 1) * 1e4)
    assert row["regular"] == pytest.approx(200.0)                    # 101 -> 103.02
    assert date(2026, 12, 14) not in r.index                         # no evening before it


def test_weekend_bridged_but_not_a_long_gap():
    fri = day_bars("2026-12-11", {"19:59": 100.0})
    sun = day_bars("2026-12-13", {"19:59": 100.0, "22:59": 100.5})
    mon = day_bars("2026-12-14", {"03:59": 101.0})
    r = sessions.session_returns(pd.concat([fri, sun, mon], ignore_index=True))
    assert r.loc[date(2026, 12, 14), "night"] == pytest.approx(100.0)      # from Sunday evening
    far = sessions.session_returns(pd.concat([day_bars("2026-12-01", {}), mon], ignore_index=True))
    assert far.empty


def test_rule_test():
    signal = pd.Series([1.0, -1.0, 2.0, 0.0])
    target = pd.Series([10.0, -20.0, -5.0, 99.0])
    r = sessions.rule_test(signal, target, cost=5)
    assert r["n"] == 3 and r["gross_bp"] == pytest.approx((10 + 20 - 5) / 3)
    assert r["net_bp"] == pytest.approx(r["gross_bp"] - 5) and r["hit_%"] == pytest.approx(200 / 3)
    assert sessions.rule_test(signal, target, cost=5, fade=True)["gross_bp"] == pytest.approx(-r["gross_bp"])
    assert math.isnan(sessions.rule_test(pd.Series(dtype=float), pd.Series(dtype=float))["gross_bp"])


def test_study_and_command(tmp_path, capsys):
    rng = np.random.default_rng(0)
    for d in pd.bdate_range("2026-12-01", "2026-12-12"):
        px = {k: 100 + rng.normal() for k in ("19:59", "22:59", "03:59", "09:29", "15:59")}
        b = day_bars(str(d.date()), px)
        for s in ("SPY", "NVDA"):
            write_parquet(b, allbars_path(tmp_path, s, d.date()))
    table, rules, days = sessions.study(tmp_path, ["SPY", "NVDA"])
    assert set(table.index) == {"SPY", "NVDA"} and days >= 5
    assert set(rules.index) == set(sessions.RULES)
    assert sessions.main(["--root", str(tmp_path), "--symbols", "SPY", "NVDA"]) == 0
    assert "Rules, pooled" in capsys.readouterr().out
    assert sessions.main(["--root", str(tmp_path / "none")]) == 1
