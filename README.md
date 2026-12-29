# intraday-quant

[![CI](https://github.com/Salvonix/intraday-quant/actions/workflows/ci.yml/badge.svg)](https://github.com/Salvonix/intraday-quant/actions/workflows/ci.yml)

intraday-quant asks one question: does a simple intraday strategy on US stocks have an edge after costs, and does information from the options market improve it?

It builds signals from 1-minute bars (VWAP, opening range, relative volume, market regime) and from option chains priced with [optlib](https://github.com/Salvonix/optlib-quant): the market's expected move, implied against realized volatility, and dealer gamma. Strategies run through a risk manager (position size from the stop, a daily loss limit, flat by the close) and a backtester that charges spread, fees and slippage, and judges results only on data the rules were never tuned on. The same strategy code then runs on moomoo's paper-trading account. A table of signals tested and rejected, with the reason, is part of the result.

Companion projects: [optlib-quant](https://github.com/Salvonix/optlib-quant) prices options, and [mmsim-quant](https://github.com/Salvonix/mmsim-quant) simulates the market maker on the other side of your trades.

> Status: phase 1 under way: the NYSE calendar, the symbol list and the 1-minute bar collector are done; option chains are next.

## Plan

| Phase | Status | What |
|---|---|---|
| 1. Data | Started | NYSE calendar and symbol list (done); 1-minute bar collector, run on a schedule and stored on a `data` branch (done); option chain collector; data checks |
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

`python -m intraday.collect status --root data` prints the bars stored per session and symbol (390 for a full day, 210 for an early close).

`.github/workflows/collect.yml` runs the collector every 3 hours and commits new sessions to the `data` branch, so `main` stays code-only. Yahoo keeps 7 days of 1-minute history, so the data is safe as long as one run a week succeeds. Each run's summary shows the coverage table. Run it by hand from Actions → Collect bars → Run workflow.

In Python:

```python
from intraday import store
spy = store.load_bars("SPY", root="data")          # every stored session, oldest first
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
  collect/             collectors: python -m intraday.collect bars | status
tests/                 pytest suite
.github/workflows/     CI and the scheduled collector
```

## Limitations

- Yahoo Finance keeps only about 7 days of 1-minute history, so the data set grows from the day collection starts.
- Backtests on today's large caps suffer from survivorship bias: companies that fell out of the index are missing.
