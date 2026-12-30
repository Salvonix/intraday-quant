# intraday-quant

[![CI](https://github.com/Salvonix/intraday-quant/actions/workflows/ci.yml/badge.svg)](https://github.com/Salvonix/intraday-quant/actions/workflows/ci.yml)

intraday-quant asks one question: does a simple intraday strategy on US stocks have an edge after costs, and does information from the options market improve it?

It builds signals from 1-minute bars (VWAP, opening range, relative volume, market regime) and from option chains priced with [optlib](https://github.com/Salvonix/optlib-quant): the market's expected move, implied against realized volatility, and dealer gamma. Strategies run through a risk manager (position size from the stop, a daily loss limit, flat by the close) and a backtester that charges spread, fees and slippage, and judges results only on data the rules were never tuned on. The same strategy code then runs on moomoo's paper-trading account. A table of signals tested and rejected, with the reason, is part of the result.

Companion projects: [optlib-quant](https://github.com/Salvonix/optlib-quant) prices options, and [mmsim-quant](https://github.com/Salvonix/mmsim-quant) simulates the market maker on the other side of your trades.

> Status: phases 1 (data) and 2 (signals) done; the backtester and three strategies (opening range breakout, VWAP mean reversion, dealer-gamma regime) are in; the live runner for moomoo's paper account is ready for its first session; on 49 sessions no strategy beats its costs, or even breaks even before them (see Results so far).

## Plan

| Phase | Status | What |
|---|---|---|
| 1. Data | Done | NYSE calendar and symbol list; collectors for 1-minute bars and SPY/QQQ option chains, run on a schedule and stored on a `data` branch; data checks |
| 2. Signals | Done | Bar signals (VWAP, opening range, relative volume, ATR, gaps, market regime) and options signals through optlib (implied vol, expected move, implied vs realized vol, dealer gamma); research notebook next |
| 3. Backtester | Done | Bar-by-bar event loop, costs and slippage, a separate risk manager, metrics and attribution against SPY, walk-forward selection |
| 4. Strategies | Started | Opening range breakout, VWAP mean reversion and the dealer-gamma regime (done; the last waits for chain snapshots), VWAP mean reversion, a dealer-gamma regime; each with and without its options filter; a table of what was rejected |
| 5. Paper trading | Started | Live runner with dry-run, paper and replay modes, kill switch and journal (done); the same strategies through moomoo OpenD's paper account, with a kill switch; live results compared with the backtest |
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

### Chain snapshots from your own PC (Windows)

GitHub runs scheduled workflows late or not at all when it is busy (on 2026-12-29 it took 2 of about 13 chain snapshots), and a missed snapshot cannot be downloaded later. `scripts/local_collect.ps1` therefore takes the chain snapshots from a PC, and the workflow stays as a backup. Bars stay with the workflow, whose backfill already copes with skipped runs, so the two never write the same file; each retries its push on top of the other's if they push at the same time.

One-time setup, in the repository, with the `.venv` holding `pip install -e ".[collector]"`:

```
git fetch origin data
git worktree add ..\intraday-quant-data data                                # the data branch, next to the repo
powershell -ExecutionPolicy Bypass -File scripts\local_collect.ps1 -Force    # one snapshot now, to test
powershell -ExecutionPolicy Bypass -File scripts\install_local_collector.ps1 # the scheduled task
```

The task (`intraday-quant chains`) starts the script every 10 minutes; the script exits at once unless the New York session is open (23:30–06:00 Tokyo, 22:30–05:00 in US summer; holidays and early closes from the calendar), then pulls the data branch, takes a snapshot when one is due, commits and pushes it. It starts through the venv's `pythonw.exe` (`scripts/run_hidden.py`), so no window flashes on screen. It runs while you are logged on and wakes the PC from sleep if wake timers are allowed (Power Options → Sleep → Allow wake timers). Log: `runs\local_collect_<year>-<month>.log`. Remove the task with `install_local_collector.ps1 -Remove`.

### Every session, from moomoo OpenD

Since 2026-12 US stocks trade nearly around the clock: a night session (20:00-04:00 New York, 10:00-18:00 Tokyo in winter), the pre-market (04:00-09:30), the regular session and after-hours (16:00-20:00). Yahoo has only the regular session; moomoo OpenD has all of them, about two months back. `python -m intraday.collect allbars --root data --days 60` downloads them for the index ETFs and the 10 stocks and stores each finished New York day as `allbars/<YYYY-MM-DD>/<SYMBOL>.parquet`, with a `session` column (`overnight`, `pre`, `regular`, `post`); a night crosses midnight, so it is the end of one file and the start of the next (`collect.allbars.load_allbars` joins them). Runs are safe to repeat. `scripts/local_collect.ps1 -AllBars` does it and pushes to the data branch; `install_local_collector.ps1` registers it to run daily at 15:07 Tokyo, after midnight in New York, with OpenD running. `scripts/night_check.py` is the read-only look that started it: per hour, volume and 1-minute range, and the spread now.

What the first look found (2026-11-01 to 12-29): the night session trades 100 to 1,500 times less volume a minute than the regular session (NVDA and QQQ about 100x, AAPL about 1,400x), moves 1 to 8 basis points a minute against 5 to 16, and quotes tight spreads (1-2 bp) but only a few shares at the best price. The pre-market is far more active than the night. With about 26 bp of commission per round trip, only moves of hours could pay at night: a research question for this data, not something to trade yet.

`python -m intraday.collect check --root data` lists what is wrong with the stored data, per symbol and session, so a backtest never trades on bad data unknowingly. **Errors** (skip the session): a bar outside the session or off the minute grid, duplicate times, high/low not bounding open/close, over 5% of the session's minutes missing, a stale chain. **Warnings** (usable, with care): a few missing minutes, over 2% zero-volume bars, a one-minute move over 3%, fewer than 3 expiries, over 10% of implied vols outside 1%–300%, a chain spot more than 0.5% from the stock's bar close at that minute. Each run's summary includes the check. The first real finding: on the 2026-12-24 early close, Yahoo has no bars after 12:45 for the NYSE-listed symbols (SPY, IWM, JPM, XOM and the sector ETFs), while the Nasdaq-listed ones are complete.

In Python:

```python
from intraday import store
spy = store.load_bars("SPY", root="data")          # every stored session, oldest first
chain = store.load_chain("SPY", root="data")       # the latest snapshot (or at=<time> for an earlier one)
```

## Signals

`intraday.signals` computes signals from 1-minute bars **without look-ahead**: a bar's timestamp is the start of its minute, and the value in the row of the 10:15 bar uses bars up to and including 10:15, so it is usable from 10:16. A test for every signal changes the bars after a given minute and checks that no earlier value moves.

| Signal | What it measures |
|---|---|
| `vwap`, `vwap_distance` | Volume-weighted average price since the open (typical price), and how far the close is from it |
| `vwap_zscore` | Distance from VWAP in VWAP standard deviations (volume-weighted spread of prices since the open; NaN for the first 30 bars) |
| `opening_range`, `breakout` | High and low of the first 15 minutes (known once complete), and whether the close is above (+1), below (-1) or inside it |
| `relative_volume` | Volume so far today against the average up to the same minute in past sessions (1.0 = normal) |
| `realized_vol` | Annualized volatility of 1-minute returns over the last 30 bars |
| `session_return` | Return since the open |
| `daily_bars`, `gap`, `atr` | One row per session; opening gap against the previous close; average true range over 14 sessions (as a fraction of the close; use the previous row when trading) |
| `regime` | The market's state from SPY: trend (+1 above VWAP and the opening range, -1 below both), return so far, realized vol |

```python
import pandas as pd
from intraday import signals, store
bars = pd.read_parquet(store.bars_path("data", "SPY", store.sessions("data", "SPY")[-1]))
signals.vwap_distance(bars), signals.breakout(bars), signals.regime(bars)
```

### Options signals

`intraday.options_signals` turns a chain snapshot into signals with optlib (v0.2.0: implied vol, Black-Scholes Greeks, realized-vol estimators).

| Signal | What it measures |
|---|---|
| `term_structure` | Per expiry: the put-call-parity forward, and the at-the-money implied vol from the mids (optlib's solver, not Yahoo's IV column), per calendar year and per **trading** year |
| `implied_trading_vol`, `expected_move` | Implied vol over a horizon (total variance interpolated in trading time), and the one-standard-deviation move it implies: spot x vol x sqrt(minutes / (252 x 390)) |
| `realized_trading_vol`, `iv_rv_ratio` | Realized vol from bars (Yang-Zhang on daily bars, Rogers-Satchell on today's 1-minute bars) and implied over realized |
| `gamma_exposure`, `gamma_flip` | Dealer gamma per strike in dollars per 1% move, and the price where its total changes sign |
| `summary`, `signal_table` | Every signal for one snapshot; one row per stored snapshot, each built only from bars completed before it (`inputs_at`) |

Two choices worth knowing:

- **Trading time.** Option prices hold variance up to expiry, but the stock moves only while the market is open (and at the open's gap). Implied vols are therefore restated per trading year (same total variance, trading minutes only), so they compare directly with realized vol from bars and give an expected move for the rest of a session. Overnight and weekend gaps fall into the next session's minutes.
- **Dealer gamma is an estimate.** It assumes dealers are long the calls and short the puts that customers hold, the usual simplification behind public GEX figures. Positive total: dealer hedging tends to damp moves; negative: to amplify them. The sign and the flip level are the signal, not the size.

```python
from intraday import options_signals as osig, store
chain = store.load_chain("SPY", "data", at="2026-12-29 20:30Z")    # latest snapshot at or before then
osig.summary(chain)
osig.signal_table("data", "SPY")
```

## Backtester

`intraday.backtest` replays stored sessions minute by minute. A strategy only says what it wants; the risk manager decides how much; the engine decides when and at what price.

- **Strategy:** `strategy(day, bars, history) -> {symbol: DataFrame}` with a `target` column (+1 long, -1 short, 0 flat) and optionally `stop`, one row per bar. The row of the bar stamped t may use bars up to t, because the engine acts on it **at the next bar's open**; a test changes later prices and checks the fill does not move.
- **Risk manager** (`RiskManager`, configured capital, default 10,000 USD): size from the stop (0.5% of equity at risk), at most 25% of equity per symbol and 100% in total, long only by default (a cash account cannot short), one entry per symbol a day (which also keeps clear of Japan's 差金決済 rule for cash accounts), no entries after 15:30, and a 2% daily loss limit that closes everything and stops for the day.
- **Engine:** fills at the next open with slippage and commission, works stops inside the bar (at the stop, or at the open on a gap through it), closes everything at the last bar's close. Equity carries from day to day.
- **Costs:** moomoo Japan's US-stock fees, basic course by default (0.132% a side, capped at 22 USD; `moomoo_advanced()` for the per-share course), plus 2 basis points of slippage a side. Check the fees before trusting a result; they are in `backtest/costs.py` with the source.
- **Data:** `load_sessions(root, symbols)` leaves out sessions the data checks reject (2026-12-24, for instance) and says why.
- **Metrics:** return, Sharpe, drawdown, win rate, profit factor, commission and turnover (`metrics.summary`); beta, alpha and correlation against SPY's open-to-close return (`metrics.attribution`); rolling train/test windows (`metrics.walk_forward`).

Costs decide most intraday results. Holding SPY from the open to the close on the 6 clean sessions from 2026-12-17 to 12-28 gives beta 0.98 against SPY, as it must, and alpha of -0.32% a day: two commissions of 0.132% plus slippage, every day. A strategy has to beat that before it earns anything.

```python
import pandas as pd
from intraday import signals
from intraday.backtest import RiskManager, metrics, run
from intraday.backtest.data import load_sessions

sessions, skipped = load_sessions("data", ["SPY", "QQQ", "AAPL"])
def above_vwap(day, bars, history):          # long while above VWAP
    return {s: pd.DataFrame({"target": (signals.vwap_distance(b) > 0).astype(int)}) for s, b in bars.items()}
result = run(sessions, above_vwap, RiskManager(capital=10_000))
metrics.summary(result), result.round_trips
```

## Strategies

`intraday.strategies` holds the strategies; each trades stocks and ETFs (options only inform them), long only by default.

**Opening range breakout** (`ORB`): the high and low of the first 15 minutes form the range; the first close above it is a buy (the next minute's open), with the stop at the range low and a take-profit at 2 times the risk; flat by the close either way, one try per symbol a day. Variants: a 30-minute range, holding to the close, the stop at the range's midpoint, and filters at the breakout minute: range width, relative volume, and the market's direction (SPY above its VWAP and its own range). `sides="both"` adds the mirror-image short.

**VWAP mean reversion** (`VWAPRevert`): measures how far the close is from VWAP in VWAP standard deviations (`signals.vwap_zscore`, the "VWAP bands" of trading screens), so one threshold fits a quiet ETF and a jumpy stock. The first close 2 deviations below VWAP (from 10:00, until 15:00) is a buy, with the stop fixed at 3.5 deviations below VWAP; it sells when the close is back at VWAP, at the stop or at the close. Variants: a 2.5-deviation entry, an earlier exit (0.5 deviations short of VWAP), a cap on the stretch (a crash is not a wobble), and the market filter (no buying while SPY trends down).

**Round two** (built on what the first round showed: few trades, large moves): **gap and go / gap fade** (`Gap`) trades only stocks that open 2% or more from yesterday's close, five minutes in, with a pre-market volume filter from the all-session data (heavy volume to follow a gap, light volume to fade it back to yesterday's close); **relative strength** (`RelativeStrength`) buys at 10:30 the stock furthest ahead of SPY and of its sector ETF since yesterday's close, held to the close; **intraday momentum** (`IntradayMomentum`) buys SPY or QQQ for the last half hour when the morning (yesterday's close to 10:00) rose at least 0.5%, after Gao, Han, Li and Zhou (2018); **quiet breakout** (`QuietBreakout`) trades the opening range breakout only after a narrow day (yesterday's range under 0.7 times the 14-day ATR) or, with optlib, when SPY's expected move from the last option snapshot before the open is at least 0.8%. Not built yet: earnings-day drift (needs an earnings calendar) and multi-day rebounds (the engine is flat by every close).

**Dealer-gamma regime** (`GammaRegime`): the first strategy that uses the option chains. Dealers long gamma hedge by selling rallies and buying dips, which damps moves; short gamma, they chase moves and amplify them. So the sign of SPY's total dealer gamma (from the latest chain snapshot taken at or before each minute; nothing before the day's first snapshot) picks the strategy for every symbol: the breakout when gamma is negative, VWAP reversion when it is positive. A position stays with the strategy that opened it. With one side switched off it becomes a filter: `GammaRegime(revert=None)` is the breakout traded only on short-gamma minutes. The regime rests on the dealer-positioning assumption of `options_signals.gamma_exposure`. It trades only on sessions with SPY snapshots, which so far means none with stored bars: the first are 2026-12-29 (positive gamma all afternoon: a mean-reversion day) and the sessions the local collector takes from 2026-12-30.

`python -m intraday.strategies --root data` runs every variant on the index ETFs and the 10 stocks over the sessions the data checks accept, with `hold SPY` (at the same position size) as the benchmark, then a **walk-forward** test: on each window of 20 sessions it chooses the variant with the best return (or to stay flat, if everything lost; a filter that traded on fewer than 5 of the sessions is not eligible) and holds it for the next 5, so every result in that part is out of sample. Regular-session bars come from the OpenD all-session data where stored (late October on) and from Yahoo otherwise (`--source auto|bars|allbars`); the two agree to the cent. Options: `--capital`, `--course basic|advanced`, `--slippage`, `--train`, `--test`, `--no-options` (skip the dealer-gamma variants, which need optlib).

### Results so far

49 sessions, 2026-10-20 to 12-29, 13 symbols, 10,000 USD, moomoo basic course plus 2 bp slippage a side:

| Variant | Round trips | After costs | Before costs | Verdict |
|---|---|---|---|---|
| hold SPY (benchmark, 25% position) | 49 | -4.9% | -1.6% | A falling stretch for the market's intraday moves |
| ORB 15m, 2R | 300 | -19.2% | -5.5% | Rejected: loses before costs |
| ORB 30m, 2R | 225 | -13.0% | -1.9% | Rejected: loses before costs |
| ORB 15m, 2R, with market | 219 | -13.5% | -2.2% | Rejected: loses before costs |
| ORB, relative volume ≥ 1.5 | 49 | -5.3% | -2.9% | Rejected: few trades, still losing |
| VWAP revert 2σ | 284 | -21.8% | -5.6% | Rejected: loses before costs |
| VWAP revert 2σ, with market | 139 | -10.3% | -0.8% | Rejected: about flat before costs, costs sink it |
| Dealer-gamma regime | 5 | -0.3% | 0.0% | Not judged: chain snapshots exist for one session |
| **Round two: few trades, large moves** | | | | |
| Gap and go 2% | 24 | -1.1% | +0.5% | Gross edge too small for the costs |
| Gap fade 2% | 52 | -2.1% | +1.3% | Gross edge too small for the costs |
| Gap fade 2%, quiet pre-market (< 1x usual volume) | 13 | **+0.5%** | +1.5% | The only one positive after costs; 13 trades prove nothing |
| Relative strength at 10:30, top 1 | 46 | -2.2% | +0.6% | Gross edge too small for the costs |
| Intraday momentum, SPY/QQQ, morning ≥ 0.5% | 28 | -2.4% | -0.6% | Rejected: the last half hour did not follow |
| Quiet breakout (yesterday < 0.7 ATR) | 78 | -3.2% | +1.6% | Chosen by walk-forward twice, then lost on the test days |
| Breakout when SPY's expected move ≥ 0.8% (optlib) | 0 | | | Not judged: needs chain snapshots from before the open |

With the first round only, walk-forward chose **to stay flat** in every one of its 5 windows: no variant had made money over the 20 sessions before. With round two added it stayed flat twice, chose the quiet breakout twice (losing 1.0% and 2.8% on the test days) and the quiet gap fade once (flat): -3.8% out of sample against -2.9% for holding SPY. Round two moved the gross results from negative to slightly positive, which is the right direction, but none clears the costs reliably. Before costs, the selection would have lost 0.8% over the 25 test sessions. No variant has an edge in this period even before commission, and commission (0.264% a round trip) multiplies every loss: the plain breakout paid 1,240 USD in commission on 10,000 USD in ten weeks. Two lessons that hold whatever the period: a strategy for this account must trade rarely, and only on moves several times larger than 0.3%. The dealer-gamma regime, the one idea that uses the options market, waits for the chain snapshots the local collector takes each session.

## Paper trading

`intraday.live` runs a strategy through today's session with the backtest's own pieces: the same strategy object, the same risk manager and the same decision function (`backtest.engine.decide`). Every minute, when a bar completes, the strategy's wish at that bar becomes orders, sent at once (the backtest fills them at the next bar's open, which is now). Positions and equity are the runner's own, from its fills, starting from the configured capital (10,000 USD), never from the paper account's 1,000,000 USD.

```
python -m intraday.live --strategy orb-market --root ..\intraday-quant-data            # dry run: OpenD prices, no orders
python -m intraday.live --strategy orb-market --root ..\intraday-quant-data --paper    # moomoo paper account
python -m intraday.live --strategy orb-market --root ..\intraday-quant-data --replay 2026-12-23
```

- **Modes.** The default dry run reads live bars from OpenD and logs the orders it would send. `--paper` sends market orders to the paper account (`TrdEnv.SIMULATE`). `--live` sends real orders, only after you type `LIVE`; the broker refuses the real environment unless asked this way, and the trade password stays in OpenD. `--replay DAY` runs a stored session through the same loop in seconds, without OpenD; a test checks that a replay makes exactly the backtest's trades.
- **Strategies:** `orb`, `orb-market` (with the market filter), `vwap` (2.5σ), `gamma` and `gamma-orb` (they read the chain snapshots the local collector writes to `--root` during the session).
- **Start it before the open**; it waits, trades, closes everything at 15:58 New York (market orders still fill in the session) and stops.
- **Kill switch:** create the file `runs/live/STOP`, press Ctrl+C, reach the 2% daily loss limit, or hit 3 broker errors: every position is closed at market and nothing more is traded that day. A symbol the account already holds when the runner starts is left alone.
- **Stops** are watched by the runner (latest price and every completed bar's low or high) and executed at market when touched; the backtest fills them at the stop price, so live stop losses will be a little worse.
- **Journal:** every wish, order, fill, stop and halt goes to `runs/live/<date>/<strategy>-<mode>.jsonl` (`intraday.live.journal.read` loads it), to compare each live day with the backtest of that day. Replaying 2026-12-23 with `orb-market`: 5 round trips and +15.92 USD (closing at 15:58), against +13.85 USD for the backtest (closing at 16:00), same trades.

## Reports

`python -m intraday.report` writes one HTML file that opens in a browser (no server; the chart library, TradingView's Lightweight Charts, loads from a CDN): the headline numbers, the equity curve, and a list of every trade; click a trade to see its session as 1-minute candles with VWAP, the 15-minute opening range, the previous close, the stop while the trade was open, and every buy and sell labelled with why it happened. Times are New York.

```
python -m intraday.report --root ..\intraday-quant-data --list                          # strategy short names
python -m intraday.report --root ..\intraday-quant-data --strategy gap-fade-2-pre-market-volume-1x
python -m intraday.report --root ..\intraday-quant-data --journal runs\live\2026-12-30\orb-market-dry.jsonl
```

The first form backtests the strategy (same costs and risk manager as `python -m intraday.strategies`; `--start`, `--end`, `--course`, `--capital`) and writes `runs/report-<name>.html`; `--journal` draws a live, paper, dry-run or replay day instead, to see what the runner did.

## Research

`intraday.research.sessions` cuts each trading day of the all-session bars at five checkpoints (the end of the previous evening, 23:00, the end of the night, of the pre-market, of the regular session, New York time) and asks how far each session moves and whether one predicts the next; `python -m intraday.research.sessions --root ..\intraday-quant-data` prints the tables (`--window 15` measures checkpoints as a 15-minute VWAP, which removes the bid-ask bounce of thin nights). `notebooks/01-sessions.ipynb` is the same study with charts; it reads the data folder from `INTRADAY_DATA` (default `../../intraday-quant-data`).

First look, 36 trading days to 2026-12-28: a typical night moves 20 to 170 bp, more than the ~26 bp round trip for most symbols, so size is not the obstacle. Direction is: following the night into the pre-market, or night and pre-market into the regular session, does not beat the costs and is not distinguishable from luck. For several quieter names (AAPL, META, AMZN, SPY) the second half of the night tends to reverse the first, even with VWAP checkpoints, but it is worth a few basis points pooled and rests on a few weeks: to re-run monthly as the data grows.

## Install and test

Requires Python 3.11 or newer.

```
pip install -e ".[dev,optlib]"         # add ,collector for Yahoo downloads; without optlib its tests are skipped
pytest -q
ruff check .
```

`.[broker]` installs moomoo's SDK. With moomoo OpenD running and logged in, `python scripts/opend_check.py` checks, read-only, what it gives the project: login state, the trading accounts (real and paper), a US quote and its update time (to confirm real-time data), and the at-the-money SPY options.

`.[optlib]` builds optlib from source, so it needs a C++ compiler (Visual Studio 2022 or newer on Windows).

CI (`.github/workflows/ci.yml`) runs ruff and the tests on Linux (Python 3.11 and 3.13) and Windows (3.13) on every push.

## Layout

```
python/intraday/
  market_calendar.py   NYSE trading days, holidays and early closes (no network)
  universe.py          the symbols collected and traded
  store.py             where data lives on disk; load_bars, load_chain, coverage
  checks.py            data checks (errors and warnings per symbol and session)
  signals.py           bar signals without look-ahead
  options_signals.py   implied vol, expected move, implied vs realized, dealer gamma (optlib)
  backtest/            engine (event loop), risk (sizing and limits), costs (moomoo fees), metrics, data
  strategies/          ORB, VWAPRevert, GammaRegime, Gap, RelativeStrength, IntradayMomentum, QuietBreakout,
                       the hold benchmark, compare() and walk_forward(); python -m intraday.strategies
  live/                runner (the live loop), broker (dry run, moomoo), feed (OpenD bars, replay), journal
  report/              HTML reports of backtests and live journals: charts with every trade
  research/            sessions: how far each US session moves, and whether one predicts the next
notebooks/             01-sessions: the sessions study with charts
  collect/             collectors: python -m intraday.collect bars | chains | allbars | status | check
scripts/
  local_collect.ps1            chain snapshots (or, with -AllBars, every session's bars) from a Windows PC
  install_local_collector.ps1  the scheduled tasks: chains every 10 minutes, all-session bars daily
  run_hidden.py                starts them through pythonw.exe, so no window pops up
  night_check.py               read-only look at the night session: volume, 1-minute range, spread
  opend_check.py               read-only check of moomoo OpenD
tests/                 pytest suite
.github/workflows/     CI and the scheduled collector
```

## Limitations

- Yahoo Finance keeps only about 7 days of 1-minute history, so the data set grows from the day collection starts. Option chains cannot be downloaded after the fact at all: a missed snapshot is lost.
- GitHub runs scheduled workflows late or not at all when it is busy: on 2026-12-29 only 2 of about 13 chain snapshots were taken. Bars are backfilled; missed chain snapshots are not, hence the local collector, which in turn depends on the PC being on.
- Yahoo's option quotes are snapshots of a delayed feed, good for daily-scale signals (expected move, implied volatility, open interest), not for trading options intraday.
- Backtests on today's large caps suffer from survivorship bias: companies that fell out of the index are missing.
