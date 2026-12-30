from datetime import date

import numpy as np
import pandas as pd
import pytest

from intraday.collect import __main__ as cli
from intraday.collect import allbars

NY = "America/New_York"
NOW = pd.Timestamp("2026-12-30 10:00", tz="Asia/Tokyo")          # 2026-12-29 20:00 in New York


def klines(start="2026-12-27 20:01", end="2026-12-29 19:59"):
    """OpenD-style K-lines: ``time_key`` is the New York time at which each minute ends."""
    t = pd.date_range(start, end, freq="1min")
    n = len(t)
    close = 100 + np.arange(n) * 0.001
    return pd.DataFrame({"time_key": t.strftime("%Y-%m-%d %H:%M:%S"), "open": close, "high": close + 0.01,
                         "low": close - 0.01, "close": close, "volume": np.arange(n) % 50 + 1})


def test_to_bars_stamps_starts_and_sessions():
    b = allbars.to_bars(klines("2026-12-28 03:59", "2026-12-28 20:01"))
    ny = b["ts"].dt.tz_convert(NY)
    first = b.iloc[0]
    assert ny.iloc[0].strftime("%H:%M") == "03:58" and first["session"] == "overnight"
    by_time = dict(zip(ny.dt.strftime("%H:%M"), b["session"], strict=True))
    assert by_time["03:59"] == "overnight" and by_time["04:00"] == "pre"
    assert by_time["09:29"] == "pre" and by_time["09:30"] == "regular"
    assert by_time["15:59"] == "regular" and by_time["16:00"] == "post"
    assert by_time["19:59"] == "post" and by_time["20:00"] == "overnight"
    assert allbars.to_bars(pd.DataFrame()).empty


def test_only_finished_new_york_days_are_kept():
    days = allbars.complete_days(allbars.to_bars(klines()), NOW)
    assert sorted(days) == [date(2026, 12, 27), date(2026, 12, 28)]       # the 29th is still going
    assert len(days[date(2026, 12, 28)]) == 1440                            # every minute of the day


def test_collect_stores_once_and_replaces_with_more(tmp_path):
    lines, failed = allbars.collect(["NVDA"], tmp_path, days=3, now=NOW, fetch=lambda s, a, b: klines())
    assert not failed and len(lines) == 3 and "1440 bars" in lines[1]
    assert "overnight=480 pre=330 regular=390 post=240" in lines[1]
    assert "2 day(s) stored" in lines[2]
    again, _ = allbars.collect(["NVDA"], tmp_path, days=3, now=NOW, fetch=lambda s, a, b: klines())
    assert again == ["NVDA: up to date"]
    short = klines().iloc[:-200]                   # an earlier, shorter download of the 28th
    path = allbars.allbars_path(tmp_path, "NVDA", date(2026, 12, 28))
    pd.read_parquet(path).iloc[:100].to_parquet(path)
    lines, _ = allbars.collect(["NVDA"], tmp_path, days=3, now=NOW, fetch=lambda s, a, b: short)
    assert any("replaced 100" in line for line in lines)


def test_one_failing_symbol_does_not_stop_the_others(tmp_path):
    def fetch(symbol, start, end):
        if symbol == "BAD":
            raise RuntimeError("quota exceeded")
        return klines()

    lines, failed = allbars.collect(["BAD", "QQQ"], tmp_path, days=3, now=NOW, fetch=fetch)
    assert failed == ["BAD"] and any("QQQ 2026-12-28" in line for line in lines)


def test_load_joins_nights_across_midnight(tmp_path):
    allbars.collect(["QQQ"], tmp_path, days=3, now=NOW, fetch=lambda s, a, b: klines())
    b = allbars.load_allbars("QQQ", tmp_path)
    assert b["ts"].is_monotonic_increasing and b["ts"].is_unique
    start, end = pd.Timestamp("2026-12-27 20:00", tz=NY), pd.Timestamp("2026-12-28 04:00", tz=NY)
    night = b[(b["ts"] >= start) & (b["ts"] < end)]
    assert len(night) == 480 and (night["session"] == "overnight").all()
    assert len(allbars.load_allbars("QQQ", tmp_path, start=date(2026, 12, 28))) == 1440
    t = allbars.coverage(tmp_path, ["QQQ", "SPY"])
    assert t.loc["2026-12-28", "QQQ"] == 1440 and t.loc["2026-12-28", "SPY"] == 0


def test_cli_without_opend(tmp_path, capsys, monkeypatch):
    def no_opend(*a, **k):
        raise RuntimeError("OpenD is not running on 127.0.0.1:11111")

    monkeypatch.setattr(allbars, "opend_fetch", no_opend)
    assert cli.main(["allbars", "--root", str(tmp_path)]) == 1
    assert "OpenD is not running" in capsys.readouterr().err


def test_cli_status_shows_allbars(tmp_path, capsys):
    allbars.collect(["QQQ"], tmp_path, days=3, now=NOW, fetch=lambda s, a, b: klines())
    assert cli.main(["status", "--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "All-session bars per New York day" in out and "1440" in out


@pytest.mark.parametrize("hhmm,session", [("20:30", "overnight"), ("02:00", "overnight"), ("05:00", "pre"),
                                          ("12:00", "regular"), ("17:00", "post")])
def test_session_of(hhmm, session):
    s = pd.Series([pd.Timestamp(f"2026-12-28 {hhmm}", tz=NY)])
    assert allbars.session_of(s)[0] == session


def test_progress_is_echoed(tmp_path):
    seen = []
    allbars.collect(["QQQ", "SPY"], tmp_path, days=3, now=NOW, fetch=lambda s, a, b: klines(),
                    echo=seen.append)
    assert seen[0].startswith("[1/2] QQQ: downloading") and any(x.startswith("[2/2] SPY") for x in seen)


def test_a_cut_day_before_the_window_is_not_stored(tmp_path):
    k = klines("2026-12-28 00:00", "2026-12-29 19:59")      # the first K-line is 23:59-00:00 of the 27th
    allbars.collect(["QQQ"], tmp_path, days=1, now=NOW, fetch=lambda s, a, b: k)
    assert not allbars.allbars_path(tmp_path, "QQQ", date(2026, 12, 27)).exists()
    assert allbars.allbars_path(tmp_path, "QQQ", date(2026, 12, 28)).exists()


def test_early_close_ends_the_regular_session_at_13():
    times = ["2026-12-24 12:59", "2026-12-24 13:00", "2026-12-23 13:00"]
    s = pd.Series(pd.to_datetime(times).tz_localize(NY))
    assert list(allbars.session_of(s)) == ["regular", "post", "regular"]
