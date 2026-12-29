from datetime import date

import numpy as np
import pandas as pd
import pytest

from intraday import checks, store
from intraday.collect import __main__ as cli

DAY = date(2026, 12, 22)


def session(day: str = "2026-12-22", minutes: int = 390, start: str = "09:30") -> pd.DataFrame:
    """Clean 1-minute bars in the stored format (UTC timestamps)."""
    ts = pd.date_range(f"{day} {start}", periods=minutes, freq="1min", tz="America/New_York")
    ts = ts.tz_convert("UTC")
    close = 600 + np.arange(minutes) * 0.01
    return pd.DataFrame({"ts": ts, "open": close, "high": close + 0.05, "low": close - 0.05,
                         "close": close, "volume": 1000})


def kinds(issues):
    return {(i.severity, i.kind) for i in issues}


def test_clean_session_has_no_issues():
    assert checks.check_bars(session(), "SPY", DAY) == []


def test_ranges_are_compact():
    t = pd.Timestamp("2026-12-22 12:46", tz="America/New_York")
    times = [t + pd.Timedelta(minutes=k) for k in range(14)] + [t + pd.Timedelta(minutes=30)]
    assert checks._ranges(times) == "12:46-12:59 (14), 13:16"


def test_missing_minutes_warning_then_error():
    few = session().drop(index=[100, 101])
    (issue,) = checks.check_bars(few, "SPY", DAY)
    assert (issue.severity, issue.kind) == ("warning", "missing minutes")
    assert "2 of 390" in issue.detail and "11:10-11:11 (2)" in issue.detail
    # the 2026-12-24 case: an early close with its last 14 minutes missing (6.7%)
    early = session("2026-12-24", minutes=196)
    (issue,) = checks.check_bars(early, "SPY", date(2026, 12, 24))
    assert issue.severity == "error" and "12:46-12:59 (14)" in issue.detail


def test_bars_outside_the_session_and_off_grid():
    bars = session(minutes=395, start="09:25")                    # 5 pre-open bars
    assert ("error", "outside the session") in kinds(checks.check_bars(bars, "SPY", DAY))
    bars = session()
    bars.loc[5, "ts"] += pd.Timedelta(seconds=30)
    assert ("error", "off the minute grid") in kinds(checks.check_bars(bars, "SPY", DAY))


def test_duplicates_and_inconsistent_ohlc():
    bars = pd.concat([session(), session().iloc[[3]]], ignore_index=True)
    assert ("error", "duplicate times") in kinds(checks.check_bars(bars, "SPY", DAY))
    bars = session()
    bars.loc[10, "high"] = bars.loc[10, "close"] - 0.01
    assert ("error", "inconsistent OHLC") in kinds(checks.check_bars(bars, "SPY", DAY))


def test_zero_volume_and_large_moves():
    bars = session()
    bars.loc[:9, "volume"] = 0                                    # 10 of 390 = 2.6%
    assert ("warning", "zero volume") in kinds(checks.check_bars(bars, "SPY", DAY))
    bars = session()
    bars.loc[200:, ["open", "high", "low", "close"]] *= 1.05       # a 5% jump at 12:50
    (issue,) = checks.check_bars(bars, "SPY", DAY)
    assert issue.kind == "large one-minute move" and "at 12:50" in issue.detail


def test_non_trading_day_and_empty():
    assert ("error", "not a trading day") in kinds(checks.check_bars(session("2026-12-25"), "SPY",
                                                                     date(2026, 12, 25)))
    assert ("error", "empty session") in kinds(checks.check_bars(session().head(0), "SPY", DAY))


# ---------------------------------------------------------------- chains

TAKEN = pd.Timestamp("2026-12-22 11:00", tz="America/New_York")


def chain(spot=600.0, expiries=("2026-12-23", "2026-12-24", "2026-12-31"), iv=0.2,
          last_trade="2026-12-22 15:59"):
    rows = [{"snapshot_ts": TAKEN.tz_convert("UTC"), "asof": pd.Timestamp("2026-12-22"),
             "expiry": pd.Timestamp(e), "T": 0.01, "strike": k, "type": t, "bid": 1.0, "ask": 1.1,
             "mid": 1.05, "last": 1.05, "volume": 1, "open_interest": 10, "implied_vol": iv,
             "contract": f"{e}{t}{k}", "last_trade_ts": pd.Timestamp(last_trade, tz="UTC"), "spot": spot}
            for e in expiries for t in ("C", "P") for k in (590.0, 600.0, 610.0)]
    return pd.DataFrame(rows)[store.CHAIN_COLUMNS]


def test_clean_chain_has_no_issues():
    assert checks.check_chain(chain(), "SPY", TAKEN, session()) == []


@pytest.mark.parametrize("snapshot, expected", [
    (dict(last_trade="2026-12-19 20:59"), ("error", "stale chain")),
    (dict(expiries=("2026-12-23", "2026-12-24")), ("warning", "few expiries")),
    (dict(iv=0.0), ("warning", "implausible implied vols")),
    (dict(spot=610.0), ("warning", "spot differs from bars")),
])
def test_chain_problems(snapshot, expected):
    assert expected in kinds(checks.check_chain(chain(**snapshot), "SPY", TAKEN, session()))


# ---------------------------------------------------------------- the store and the command

def test_check_store_and_cli(tmp_path, capsys):
    store.write_parquet(session(), store.bars_path(tmp_path, "SPY", DAY))
    store.write_parquet(session().drop(index=range(300, 315)), store.bars_path(tmp_path, "QQQ", DAY))   # 3.8%
    store.write_parquet(chain(), store.chain_path(tmp_path, "SPY", TAKEN))
    issues = checks.check_store(tmp_path, ["SPY", "QQQ", "IWM"], ["SPY"])
    table = checks.as_table(issues)
    # both on the same day, so ordered by symbol
    pairs = list(zip(table["symbol"], table["kind"], strict=True))
    assert pairs == [("IWM", "session not stored"), ("QQQ", "missing minutes")]

    assert cli.main(["check", "--root", str(tmp_path), "--symbols", "SPY", "QQQ"]) == 0
    out = capsys.readouterr().out
    assert "0 error(s), 1 warning(s)" in out and "QQQ" in out

    store.write_parquet(session(minutes=200), store.bars_path(tmp_path, "SPY", DAY))   # half a day
    assert cli.main(["check", "--root", str(tmp_path), "--symbols", "SPY"]) == 1


def test_cli_reports_a_clean_store(tmp_path, capsys):
    store.write_parquet(session(), store.bars_path(tmp_path, "SPY", DAY))
    assert cli.main(["check", "--root", str(tmp_path), "--symbols", "SPY"]) == 0
    assert "no issues" in capsys.readouterr().out
