"""Run a strategy live, minute by minute, through moomoo OpenD's paper account (or a dry run).

The same strategy objects, the same risk manager and the same decision function as the backtest
(intraday.backtest.engine.decide) are used, so a live day can be compared with the backtest of that
day. See intraday.live.runner for the loop and python -m intraday.live for the command.
"""
