"""An append-only record of everything the live runner does: one JSON object per line.

runs/live/<YYYY-MM-DD>/<strategy>.jsonl (New York date). Each line has ``ts`` (UTC, ISO) and ``event``;
the rest depends on the event: start, wishes, order, fill, stop, exit, halt, flatten, error, end.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import pandas as pd


def _plain(v):
    if isinstance(v, pd.Timestamp):
        return v.isoformat()
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if hasattr(v, "item"):
        return v.item()
    return v


class Journal:
    def __init__(self, path: str | Path | None, echo: bool = True):
        self.path = Path(path) if path else None
        self.echo = echo
        self.events: list[dict] = []
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, ts: pd.Timestamp, event: str, **fields) -> dict:
        rec = {"ts": pd.Timestamp(ts).tz_convert("UTC").isoformat(), "event": event}
        rec.update({k: _plain(v) for k, v in fields.items()})
        self.events.append(rec)
        if self.path:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        if self.echo:
            extra = " ".join(f"{k}={v}" for k, v in rec.items() if k not in ("ts", "event"))
            ny = pd.Timestamp(ts).tz_convert("America/New_York")
            print(f"{ny:%H:%M:%S} NY  {event:<8} {extra}", flush=True)
        return rec


def read(path: str | Path) -> pd.DataFrame:
    """A journal file as a DataFrame (one row per event)."""
    with Path(path).open(encoding="utf-8") as f:
        return pd.DataFrame([json.loads(line) for line in f if line.strip()])
