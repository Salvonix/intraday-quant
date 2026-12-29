from datetime import date

import numpy as np
import pandas as pd
import pytest

from intraday import store
from intraday.collect import __main__ as cli
from intraday.collect import bars

NOW = pd.Timestamp("2026-12-28 12:00", tz="UTC")   # after Christmas week


def session_index(day: str, minutes: int = 390) -> pd.DatetimeIndex:
    """1-minute timestamps from the open, in New York time, as yfinance returns them."""
    return pd.date_range(f"{day} 09:30", periods=minutes, freq="1min", tz="America/New_York")


def fields(n: int, base: float) -> dict[str, np.ndarray]:
    close = base + np.arange(n) * 0.01
    return {"Open": close, "High": close + 0.05, "Low": close - 0.05, "Close": close,
            "Adj Close": close, "Volume": np.full(n, 1000.0)}


def yahoo_download(symbols, days=("2026-12-22", "2026-12-23"), minutes=None, ticker_first=True):
    """A multi-symbol yfinance download: MultiIndex columns, NaN rows for a symbol with no data."""
    minutes = minutes or {}
    idx = pd.DatetimeIndex([])
    for d in days:
        idx = idx.append(session_index(d, minutes.get(d, 390)))
    data = {}
    for k, sym in enumerate(symbols):
        for name, values in fields(len(idx), 100.0 * (k + 1)).items():
            data[(sym, name) if ticker_first else (name, sym)] = values
    raw = pd.DataFrame(data, index=idx)
    raw.columns = pd.MultiIndex.from_tuples(raw.columns)
    return raw


# ---------------------------------------------------------------- conversion

@pytest.mark.parametrize("ticker_first", [True, False])
def test_split_download_handles_both_column_layouts(ticker_first):
    raw = yahoo_download(["SPY", "QQQ"], ticker_first=ticker_first)
    out = bars.split_download(raw, ["SPY", "QQQ"])
    assert set(out) == {"SPY", "QQQ"}
    spy = out["SPY"]
    assert list(spy.columns) == store.BAR_COLUMNS
    assert str(spy["ts"].dt.tz) == "UTC" and spy["ts"].iloc[0] == pd.Timestamp("2026-12-22 14:30", tz="UTC")
    assert spy["close"].iloc[0] == pytest.approx(100.0)
    assert out["QQQ"]["close"].iloc[0] == pytest.approx(200.0)


def test_split_download_single_symbol_and_missing_symbol():
    raw = yahoo_download(["SPY"])
    single = raw["SPY"]                       # plain columns, as a one-symbol download can return
    assert set(bars.split_download(single, ["SPY"])) == {"SPY"}
    assert set(bars.split_download(raw, ["SPY", "AAPL"])) == {"SPY"}


def test_clean_drops_broken_bars():
    df = bars.split_download(yahoo_download(["SPY"]), ["SPY"])["SPY"].head(10)
    df.loc[1, "close"] = np.nan
    df.loc[2, "low"] = -1.0
    df.loc[3, "high"] = df.loc[3, "low"] - 1
    df = pd.concat([df, df.iloc[[5]]], ignore_index=True)    # a repeated timestamp
    checked = bars.clean(df)
    assert checked.dropped == 4 and len(checked.bars) == 7
    assert checked.bars["volume"].dtype == "int64"


# ---------------------------------------------------------------- sessions

def test_only_finished_sessions_are_kept():
    df = bars.split_download(yahoo_download(["SPY"]), ["SPY"])["SPY"]
    during = pd.Timestamp("2026-12-23 20:00", tz="UTC")       # 15:00 New York on the 23rd
    assert list(bars.complete_sessions(df, during)) == [date(2026, 12, 22)]
    assert list(bars.complete_sessions(df, NOW)) == [date(2026, 12, 22), date(2026, 12, 23)]


def test_early_close_and_holiday():
    raw = yahoo_download(["SPY"], days=("2026-12-24", "2026-12-25"), minutes={"2026-12-24": 210})
    df = bars.split_download(raw, ["SPY"])["SPY"]
    sessions = bars.complete_sessions(df, NOW)
    assert list(sessions) == [date(2026, 12, 24)]          # Christmas bars are ignored
    assert len(sessions[date(2026, 12, 24)]) == 210


# ---------------------------------------------------------------- storing

def test_store_then_skip_then_improve(tmp_path):
    full = bars.split_download(yahoo_download(["SPY", "QQQ"]), ["SPY", "QQQ"])
    lines = bars.store_sessions(full, tmp_path, NOW)
    assert sum("bars stored" in line for line in lines) == 4 and lines[-1] == "0 session(s) already stored"
    assert len(store.load_bars("SPY", tmp_path)) == 780

    assert bars.store_sessions(full, tmp_path, NOW) == ["4 session(s) already stored"]

    path = store.bars_path(tmp_path, "SPY", date(2026, 12, 22))
    store.write_parquet(pd.read_parquet(path).head(300), path)          # a session stored with gaps
    lines = bars.store_sessions(full, tmp_path, NOW)
    assert lines[0] == "SPY 2026-12-22: 390/390 bars stored (replaced 300)"
    assert store.stored_rows(path) == 390


def test_incomplete_session_is_flagged(tmp_path):
    raw = yahoo_download(["SPY"], days=("2026-12-22",), minutes={"2026-12-22": 300})
    lines = bars.store_sessions(bars.split_download(raw, ["SPY"]), tmp_path, NOW)
    assert "WARNING: incomplete session" in lines[0]


def test_collect_reports_symbols_with_no_data(tmp_path):
    raw = yahoo_download(["SPY", "XLE"])
    raw.loc[:, "XLE"] = np.nan                     # yfinance fills a failed symbol with NaN
    lines, empty = bars.collect(["SPY", "XLE"], tmp_path, now=NOW, fetch=lambda symbols: raw)
    assert empty == ["XLE"]
    assert store.sessions(tmp_path, "SPY") == [date(2026, 12, 22), date(2026, 12, 23)]
    assert store.sessions(tmp_path, "XLE") == []


def test_download_retries_then_fails(monkeypatch):
    calls = []

    class FakeYF:
        @staticmethod
        def download(*args, **kwargs):
            calls.append(1)
            raise ConnectionError("rate limited")

    monkeypatch.setitem(__import__("sys").modules, "yfinance", FakeYF)
    with pytest.raises(RuntimeError, match="after 3 attempts: rate limited"):
        bars.download(["SPY"], sleep=lambda s: None)
    assert len(calls) == 3


# ---------------------------------------------------------------- store helpers and CLI

def test_load_bars_and_coverage(tmp_path):
    full = bars.split_download(yahoo_download(["SPY", "QQQ"]), ["SPY", "QQQ"])
    bars.store_sessions(full, tmp_path, NOW)
    one_day = store.load_bars("QQQ", tmp_path, start=date(2026, 12, 23))
    assert len(one_day) == 390 and one_day["ts"].is_monotonic_increasing
    table = store.coverage(tmp_path, ["SPY", "QQQ", "IWM"])
    assert table.loc["2026-12-22", "SPY"] == 390 and table.loc["2026-12-23", "IWM"] == 0
    assert store.load_bars("IWM", tmp_path).empty


def test_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bars, "download", lambda symbols: yahoo_download(symbols))
    assert cli.main(["bars", "--root", str(tmp_path), "--symbols", "SPY", "QQQ"]) == 0
    assert "SPY 2026-12-22: 390/390 bars stored" in capsys.readouterr().out
    assert cli.main(["status", "--root", str(tmp_path), "--symbols", "SPY", "QQQ"]) == 0
    assert "2026-12-23" in capsys.readouterr().out


def test_cli_fails_when_download_fails(tmp_path, monkeypatch, capsys):
    def boom(symbols):
        raise RuntimeError("no network")
    monkeypatch.setattr(bars, "download", boom)
    assert cli.main(["bars", "--root", str(tmp_path)]) == 1
    assert "FAILED: no network" in capsys.readouterr().err
