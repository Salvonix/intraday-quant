import json
import re
from datetime import date, time

import numpy as np
import pandas as pd

from intraday import store
from intraday.backtest import RiskManager, run
from intraday.backtest.costs import zero_cost
from intraday.live.journal import Journal
from intraday.report import __main__ as cli
from intraday.report.build import chart_seconds, from_journal, from_result
from intraday.report.template import render
from intraday.strategies import ORB

NY = "America/New_York"
RISK = RiskManager(capital=10_000, max_position=1.0, risk_per_trade=1.0, max_daily_loss=0.5,
                   no_entry_after=time(16, 0))
RALLY = np.r_[np.tile([99.0, 101.0, 100.0], 5), np.linspace(100.5, 110, 375)]


def bars(closes, day):
    closes = np.asarray(closes, float)
    ts = pd.date_range(f"{day} 09:30", periods=len(closes), freq="1min", tz=NY).tz_convert("UTC")
    opens = np.r_[closes[0], closes[:-1]]
    return pd.DataFrame({"ts": ts, "open": opens, "high": np.maximum(opens, closes),
                         "low": np.minimum(opens, closes), "close": closes, "volume": 1000})


def sessions():
    return [(date(2026, 12, d), {"SPY": bars(np.full(390, 100.0), f"2026-12-{d}"),
                                 "X": bars(RALLY, f"2026-12-{d}")}) for d in (21, 22)]


def embedded(page: str) -> dict:
    raw = re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S).group(1)
    return json.loads(raw.replace("<\\/", "</"))


def test_chart_seconds_show_new_york_wall_clock():
    winter, summer = pd.Timestamp("2026-12-22 14:30", tz="UTC"), pd.Timestamp("2026-07-01 13:30", tz="UTC")
    s = chart_seconds([winter, summer])
    assert pd.to_datetime(s, unit="s").strftime("%H:%M").tolist() == ["09:30", "09:30"]    # EST and EDT


def test_report_data_from_a_backtest():
    s = sessions()
    result = run(s, ORB(reward=float("inf")), RISK, zero_cost())
    data = from_result(result, s, "test", 10_000)
    assert len(data["trades"]) == 2 and data["summary"]["round_trips"] == 2
    t = data["trades"][1]
    assert t["key"] == "2026-12-22|X" and t["stop"] == 99.0 and t["reason"] == "close"
    c = data["charts"][t["key"]]
    assert len(c["candles"]) == 390 and c["or_high"] == 101.0 and c["or_low"] == 99.0
    assert c["prev_close"] == 110.0                                  # the 21st's close
    assert [f["reason"] for f in c["fills"]] == ["entry", "close"] and c["fills"][0]["stop"] == 99.0
    assert data["equity"][0][1] == 10_000.0
    times = [e[0] for e in data["equity"]]
    assert times == sorted(times)


def test_render_embeds_the_data_safely():
    data = {"title": "a </script> b", "kind": "backtest", "summary": {}, "equity": [], "trades": [],
            "charts": {}}
    page = render(data)
    assert page.startswith("<!DOCTYPE html>") and "lightweight-charts" in page
    assert embedded(page)["title"] == "a </script> b"
    assert "a </script> b" not in page.split('<script id="data"')[1].split("</script>")[0]


def test_report_from_a_journal(tmp_path):
    path = tmp_path / "j.jsonl"
    j = Journal(path, echo=False)
    t0 = pd.Timestamp("2026-12-22 15:00", tz="UTC")
    j.log(t0, "fill", symbol="X", qty=10, price=100.0, commission=1.0, reason="entry")
    j.log(t0 + pd.Timedelta(hours=2), "fill", symbol="X", qty=-10, price=102.0, commission=1.0,
          reason="close")
    from intraday.live.journal import read
    data = from_journal(read(path), lambda d, s: bars(RALLY, str(d)), "journal", 10_000)
    assert len(data["trades"]) == 1 and data["trades"][0]["pnl"] == 18.0
    assert data["equity"] == [[data["trades"][0]["exit"], 10_018.0]]
    assert "2026-12-22|X" in data["charts"]


def test_command(tmp_path, capsys, monkeypatch):
    for d, b in sessions():
        for s, x in b.items():
            store.write_parquet(x, store.bars_path(tmp_path, s, d))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["--root", str(tmp_path), "--list"]) == 0
    assert "gap-fade-2" in capsys.readouterr().out
    args = ["--root", str(tmp_path), "--strategy", "orb-15m-to-the-close", "--symbols", "SPY", "X"]
    assert cli.main(args) == 0
    page = (tmp_path / "runs" / "report-orb-15m-to-the-close.html").read_text(encoding="utf-8")
    assert embedded(page)["title"] == "ORB 15m, to the close"
    assert cli.main(["--root", str(tmp_path), "--strategy", "nope"]) == 1
    assert cli.main(["--root", str(tmp_path), "--journal", "runs/live/x/none.jsonl"]) == 1
    assert "no journal at" in capsys.readouterr().err
    assert cli.main(["--root", str(tmp_path), "--strategy", "orb-15m-2r", "--start", "2027-01-04"]) == 1
