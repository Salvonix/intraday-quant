import numpy as np
import pandas as pd
import pytest

from intraday import store
from intraday.collect import __main__ as cli
from intraday.collect import chains

OPEN_NOW = pd.Timestamp("2026-12-22 15:00", tz="UTC")   # 10:00 New York, a Tuesday
SPOT = 600.0


def yahoo_side(strikes, prefix, last_trade="2026-12-22 14:59"):
    """One side of a yfinance option_chain, as it comes back."""
    n = len(strikes)
    return pd.DataFrame({
        "contractSymbol": [f"{prefix}{int(k * 1000):08d}" for k in strikes],
        "lastTradeDate": pd.Timestamp(last_trade, tz="UTC"),
        "strike": strikes,
        "lastPrice": np.full(n, 2.01),
        "bid": np.full(n, 2.0),
        "ask": np.full(n, 2.1),
        "volume": np.full(n, 10.0),
        "openInterest": np.full(n, 100.0),
        "impliedVolatility": np.full(n, 0.2),
    })


def raw_chain(now=OPEN_NOW, spot=SPOT, expiries=("2026-12-23", "2026-12-31"), last_trade="2026-12-22 14:59"):
    """Strikes 500-700 for each expiry, calls and puts: 201 strikes x 2 sides x 2 expiries."""
    strikes = np.arange(500.0, 701.0, 1.0)
    frames = []
    for e in expiries:
        for side in ("C", "P"):
            raw = yahoo_side(strikes, f"SPY{e[2:4]}{e[5:7]}{e[8:]}{side}", last_trade)
            frames.append(chains.side_frame(raw, side, e, now, spot))
    return pd.concat(frames, ignore_index=True)


# ---------------------------------------------------------------- when

@pytest.mark.parametrize("utc, is_open", [
    ("2026-12-22 14:25", False),   # 09:25 New York
    ("2026-12-22 14:30", True),    # the open
    ("2026-12-22 21:10", True),    # 16:10: options still trade
    ("2026-12-22 21:20", False),   # 16:20
    ("2026-12-24 18:10", True),    # 13:10 on an early close: within the grace period
    ("2026-12-24 18:20", False),
    ("2026-12-25 16:00", False),   # Christmas
    ("2026-12-26 16:00", False),   # Saturday
])
def test_market_open(utc, is_open):
    assert chains.market_open(pd.Timestamp(utc, tz="UTC")) is is_open


def test_snapshot_is_due_every_25_minutes(tmp_path):
    assert chains.due(tmp_path, "SPY", OPEN_NOW)
    store.write_parquet(pd.DataFrame({"x": [1]}), store.chain_path(tmp_path, "SPY", OPEN_NOW))
    assert not chains.due(tmp_path, "SPY", OPEN_NOW + pd.Timedelta(minutes=24))
    assert chains.due(tmp_path, "SPY", OPEN_NOW + pd.Timedelta(minutes=25))
    assert chains.due(tmp_path, "QQQ", OPEN_NOW)
    # yesterday's snapshots do not count
    assert chains.due(tmp_path, "SPY", pd.Timestamp("2026-12-23 14:35", tz="UTC"))


# ---------------------------------------------------------------- conversion and checks

def test_side_frame_schema_and_time_to_expiry():
    chain = raw_chain()
    assert list(chain.columns) == store.CHAIN_COLUMNS
    first = chain.iloc[0]
    # expiry 2026-12-23 at 16:00 New York = 21:00 UTC; from 15:00 UTC on the 22nd: 30 hours
    assert first["T"] == pytest.approx(30 * 3600 / chains.SECONDS_PER_YEAR)
    assert first["mid"] == pytest.approx(2.05) and first["type"] == "C"


def test_expiries_to_keep():
    listed = ["2026-12-22", "2026-12-23", "2027-01-12", "2027-01-13", "2027-03-19"]
    # the 22nd expires at 16:00 today (still alive at 10:00); 21 days from the 22nd is 2027-01-12
    assert chains.expiries_to_keep(listed, OPEN_NOW) == ["2026-12-22", "2026-12-23", "2027-01-12"]
    after_close = pd.Timestamp("2026-12-22 21:05", tz="UTC")
    assert chains.expiries_to_keep(listed, after_close)[0] == "2026-12-23"


def test_clean_keeps_strikes_near_the_money():
    out = chains.clean(raw_chain())
    assert out["strike"].between(552, 648).all()           # within 8% of 600
    assert len(out) == 97 * 4                                # 552..648 for 2 expiries x 2 sides


def test_clean_drops_broken_quotes():
    chain = raw_chain()
    near = chain.index[(chain["strike"] == 600) & (chain["type"] == "C")]
    chain.loc[near[0], "bid"] = np.nan                     # missing quote
    chain.loc[near[1], ["bid", "ask"]] = [3.0, 2.0]        # crossed
    out = chains.clean(chain)
    assert len(out) == 97 * 4 - 2


@pytest.mark.parametrize("change, message", [
    (lambda c: c.assign(spot=np.nan), "no usable spot"),
    (lambda c: c[c["type"] == "C"], "expected both C and P"),
    (lambda c: c.head(10), "usable quotes"),
    (lambda c: c.assign(last_trade_ts=pd.Timestamp("2026-12-19 20:59", tz="UTC")), "stale chain"),
])
def test_clean_rejects_unusable_chains(change, message):
    with pytest.raises(chains.ChainError, match=message):
        chains.clean(change(raw_chain()))


# ---------------------------------------------------------------- collecting

def fake_fetch(symbol, now, max_days):
    return raw_chain(now=now)


def test_collect_stores_then_waits(tmp_path):
    lines, failed = chains.collect(["SPY", "QQQ"], tmp_path, now=OPEN_NOW, fetch_fn=fake_fetch)
    assert failed == [] and all("388 quotes, 2 expiries" in line for line in lines)
    path = store.chain_snapshots(tmp_path, "SPY")[0]
    assert path.name == "SPY_1000.parquet" and path.parent.name == "2026-12-22"   # New York time

    lines, _ = chains.collect(["SPY"], tmp_path, now=OPEN_NOW + pd.Timedelta(minutes=10), fetch_fn=fake_fetch)
    assert "under 25 minutes old" in lines[0]
    chains.collect(["SPY"], tmp_path, now=OPEN_NOW + pd.Timedelta(minutes=30), fetch_fn=fake_fetch)
    assert len(store.chain_snapshots(tmp_path, "SPY")) == 2


def test_collect_does_nothing_when_closed_unless_forced(tmp_path):
    closed = pd.Timestamp("2026-12-25 16:00", tz="UTC")
    lines, failed = chains.collect(["SPY"], tmp_path, now=closed, fetch_fn=fake_fetch)
    assert lines == ["chains: market closed, nothing to do"] and failed == []
    # forced on Christmas: the download is the last session's, so the stale check refuses it
    lines, failed = chains.collect(["SPY"], tmp_path, now=closed, force=True, fetch_fn=fake_fetch)
    assert failed == ["SPY"] and "stale chain" in lines[0]


def test_collect_reports_failures(tmp_path):
    def broken(symbol, now, max_days):
        raise RuntimeError("rate limited")
    lines, failed = chains.collect(["SPY", "QQQ"], tmp_path, now=OPEN_NOW, fetch_fn=broken)
    assert failed == ["SPY", "QQQ"] and "FAILED: rate limited" in lines[0]


def test_load_chain_and_counts(tmp_path):
    for minutes in (0, 30, 60):
        t = OPEN_NOW + pd.Timedelta(minutes=minutes)
        chains.collect(["SPY"], tmp_path, now=t, fetch_fn=fake_fetch)
    latest = store.load_chain("SPY", tmp_path)
    assert latest["snapshot_ts"].iloc[0] == OPEN_NOW + pd.Timedelta(minutes=60)
    at = store.load_chain("SPY", tmp_path, at=OPEN_NOW + pd.Timedelta(minutes=45))
    assert at["snapshot_ts"].iloc[0] == OPEN_NOW + pd.Timedelta(minutes=30)
    with pytest.raises(FileNotFoundError):
        store.load_chain("SPY", tmp_path, at=OPEN_NOW - pd.Timedelta(minutes=1))
    counts = store.chain_counts(tmp_path, ["SPY", "QQQ"])
    assert counts.loc["2026-12-22", "SPY"] == 3 and counts.loc["2026-12-22", "QQQ"] == 0


def test_cli_chains_and_status(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(chains, "fetch", fake_fetch)
    monkeypatch.setattr(chains.pd.Timestamp, "now", classmethod(lambda cls, tz=None: OPEN_NOW))
    assert cli.main(["chains", "--root", str(tmp_path)]) == 0
    assert "SPY chain: 388 quotes" in capsys.readouterr().out
    assert cli.main(["status", "--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Chain snapshots per session" in out and "2026-12-22" in out


def test_spot_from_quote():
    assert chains.spot_from_quote({"regularMarketPrice": 736.27, "bid": 736.2}) == 736.27
    for bad in (None, {}, {"regularMarketPrice": None}, {"regularMarketPrice": 0}):
        with pytest.raises(chains.ChainError):
            chains.spot_from_quote(bad, "SPY")
