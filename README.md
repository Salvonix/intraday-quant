# intraday-quant

[![CI](https://github.com/Salvonix/intraday-quant/actions/workflows/ci.yml/badge.svg)](https://github.com/Salvonix/intraday-quant/actions/workflows/ci.yml)

intraday-quant asks one question: does a simple intraday strategy on US stocks have an edge after costs, and does information from the options market improve it?

It builds signals from 1-minute bars (VWAP, opening range, relative volume, market regime) and from option chains priced with [optlib](https://github.com/Salvonix/optlib-quant): the market's expected move, implied against realized volatility, and dealer gamma. Strategies run through a risk manager (position size from the stop, a daily loss limit, flat by the close) and a backtester that charges spread, fees and slippage, and judges results only on data the rules were never tuned on. The same strategy code then runs on moomoo's paper-trading account. A table of signals tested and rejected, with the reason, is part of the result.

Companion projects: [optlib-quant](https://github.com/Salvonix/optlib-quant) prices options, and [mmsim-quant](https://github.com/Salvonix/mmsim-quant) simulates the market maker on the other side of your trades.

> Status: phase 1 under way: the NYSE calendar, the symbol list and the collectors for 1-minute bars and option chains are done; data checks are next.

## Plan

| Phase | Status | What |
|---|---|---|
| 1. Data | Started | NYSE calendar and symbol list (done); collectors for 1-minute bars and SPY/QQQ option chains, run on a schedule and stored on a `data` branch (done); data checks |
| 2. Signals | | Bar signals (VWAP, opening range, relative volume, ATR, gaps, market regime) and options signals through optlib (implied vol, expected move, implied vs realized vol, dealer gamma) |
| 3. Backtester | | Bar-by-bar event loop, costs and slippage, a separate risk manager, walk-forward evaluation, attribution against SPY |
| 4. Strategies | | Opening range breakout, VWAP mean reversion, a dealer-gamma regime; each with and without its options filter; a table of what was rejected |
| 5. Paper trading | | The same strategies through moomoo OpenD's paper account, with a kill switch; live results compared with the backtest |
| 6. Polish | | Trade journal, design notes, limitations |

## Symbols

Liquid names only, each with an active options market:

- **Index ETFs:** SPY (also the market benchmark), QQQ, IWM
- **Stocks:** AAPL, MSFT, NVDA, AMZN, META, GOOGL, TSLA, AMD, JPM, XOM
- **Sector ETFs** (collected for relative strength): XLK, XLY, XLC, XLF, XLE

## Collecting data

`python -m intraday.collect bars --root data` downloads the last 7 days of 1-minute bars for every symbol (Yahoo Finance, through yfinance) and stores each complete New York session as `data/bars/<YYYY-MM-DD>/<SYMBOL>.parquet`. Sessions already stored are skipped, and a stored session is replaced only if a new download has more bars, so the command is safe to run any number of times. Holidays and early closes come from the NYSE calendar; a session with under 95% of its bars is flagged as incomplete.

`python -m intraday.collect status --root data` prints the bars stored per session and symbol (390 for a full day, 210 for an early close) and the chain snapshots per session.

`python -m intraday.collect chains --root data` takes an option chain snapshot for SPY and QQQ, as `data/chains/<YYYY-MM-DD>/<SYMBOL>_<HHMM>.parquet` (New York date and time). It does nothing outside the session (plus 15 minutes after the close, while these options still trade) or if the last snapshot is under 25 minutes old; `--force` takes one anyway. To keep the data small, it keeps expiries up to 21 days ahead and strikes within 8% of spot (`--max-days`, `--moneyness`), and it refuses a chain with no trade on the snapshot's own day (a holiday or pre-open download). The columns follow optlib's names, so optlib's smile tools accept a snapshot as it is.

`.github/workflows/collect.yml` runs every 10 minutes during the session and every 3 hours otherwise: bars on every run, a chain snapshot when one is due; new files are committed to the `data` branch, so `main` stays code-only. Yahoo keeps 7 days of 1-minute history, so the data is safe as long as one run a week succeeds. Each run's summary shows the coverage table. Run it by hand from Actions → Collect market data → Run workflow.

In Python:

```python
from intraday import store
spy = store.load_bars("SPY", root="data")          # every stored session, oldest first
chain = store.load_chain("SPY", root="data")       # the latest snapshot (or at=<time> for an earlier one)
```

## Install and test

Requires Python 3.11 or newer.

```
pip install -e ".[dev]"                # add ,collector for Yahoo downloads, ,optlib for options signals
pytest -q
ruff check .
```

`.[optlib]` builds optlib from source, so it needs a C++ compiler (Visual Studio 2022 or newer on Windows).

CI (`.github/workflows/ci.yml`) runs ruff and the tests on Linux (Python 3.11 and 3.13) and Windows (3.13) on every push.

## Layout

```
python/intraday/
  market_calendar.py   NYSE trading days, holidays and early closes (no network)
  universe.py          the symbols collected and traded
  store.py             where data lives on disk; load_bars, coverage
  collect/             collectors: python -m intraday.collect bars | chains | status
tests/                 pytest suite
.github/workflows/     CI and the scheduled collector
```

## Limitations

- Yahoo Finance keeps only about 7 days of 1-minute history, so the data set grows from the day collection starts. Option chains cannot be downloaded after the fact at all: a missed snapshot is lost.
- Yahoo's option quotes are snapshots of a delayed feed, good for daily-scale signals (expected move, implied volatility, open interest), not for trading options intraday.
- Backtests on today's large caps suffer from survivorship bias: companies that fell out of the index are missing.
