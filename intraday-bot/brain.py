"""The combined AI. PAPER TRADING ONLY.

Three mathematical models vote: Bayesian regression, ridge regression and logistic
probability. Each reads about 60 indicators (features5.py) for 33 large stocks at eight
times a day. At most one trade a day, and only when the vote is unusually strong.
The numbers in brain_model.json were learned from 4 years of real prices."""
from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

log = logging.getLogger("bot")
CANDLES = 69                    # 9:15 to 15:00 in 5-minute candles
OPEN = dtime(9, 15)
HISTORY_DAYS = 30               # trading days the indicators need


class Brain:
    def __init__(self, path: Path):
        try:
            import numpy as np
            import pandas  # noqa: F401
        except ImportError:
            raise SystemExit("The AI needs two packages. Run: python -m pip install numpy pandas")
        import features5
        self.np, self.f5 = np, features5
        self.m = json.loads(Path(path).read_text())
        self.symbols = self.m["symbols"]
        self.days: list = []            # past days, each candle x stock x (o,h,l,c,v)
        self.done: set = set()
        self.best = (0.0, "")

    def age_days(self, today: date) -> int:
        return (today - date.fromisoformat(self.m["learned_to"])).days

    def score(self, x):
        """Strength of the vote for each row of indicators. + is buy, - is sell."""
        np, m = self.np, self.m
        med, w = np.array(m["median"]), np.array(m["width"])
        x = np.where(np.isfinite(x), x, med)
        a = np.clip((x - med) / w, -3, 3)
        out = 0
        for p in m["parts"]:
            z = a @ np.array(p["coef"]) + p["bias"]
            if p["kind"] == "logistic":
                z = 1 / (1 + np.exp(-z)) - 0.5
            out = out + z / p["scale"]
        return out / len(m["parts"])

    def _slot(self, ts: datetime) -> int:
        return int((ts - datetime.combine(ts.date(), OPEN)).total_seconds() // 300)

    def load_history(self, k, tokens: dict, today: date, ist):
        """tokens: symbol -> broker's instrument id. Fetches about 45 calendar days."""
        np, got = self.np, {}
        for j, s in enumerate(self.symbols):
            if s not in tokens:
                continue
            for a, b in ((48, 25), (24, 1)):
                rows = k.historical_data(tokens[s], datetime.combine(today - timedelta(days=a), OPEN),
                                         datetime.combine(today - timedelta(days=b), dtime(15, 30)),
                                         "5minute")
                for r in rows:
                    ts = r["date"].astimezone(ist).replace(tzinfo=None)
                    i = self._slot(ts)
                    if 0 <= i < CANDLES and ts.date() < today:
                        day = got.setdefault(ts.date(), np.full((CANDLES, len(self.symbols), 5), np.nan))
                        day[i, j] = r["open"], r["high"], r["low"], r["close"], r["volume"]
                time.sleep(0.25)
        full = [d for _, d in sorted(got.items()) if np.isfinite(d[:, :, 3]).any(1).sum() > 60]
        self.days = full[-HISTORY_DAYS:]
        log.info("AI: %d past days loaded", len(self.days))

    def indicators(self, data: dict, slot: int):
        """(indicator tables, today's candles, which stocks have complete prices)"""
        np = self.np
        now = np.full((CANDLES, len(self.symbols), 5), np.nan)
        for j, s in enumerate(self.symbols):
            for c in (data[s].candles if s in data else []):
                i = self._slot(c.start)
                if 0 <= i <= slot:
                    now[i, j] = c.open, c.high, c.low, c.close, c.volume
        x = np.stack(self.days + [now])
        c = x[..., 3]                       # a quiet candle keeps the last price
        for t in range(1, CANDLES):
            c[:, t] = np.where(np.isfinite(c[:, t]), c[:, t], c[:, t - 1])
        for i in range(3):
            x[..., i] = np.where(np.isfinite(x[..., i]), x[..., i], c)
        x[..., 4] = np.nan_to_num(x[..., 4])
        o, h, l, c, ok = self.f5.adjust(*(x[..., i] for i in range(4)))
        with np.errstate(all="ignore"):
            f = self.f5.build(o, h, l, c, x[..., 4], last_only=True)
        return f, now, np.isfinite(now[slot, :, 3]) & np.isfinite(now[0, :, 3]) & ok[-1]

    def strongest(self, data: dict, slot: int):
        """(score, symbol, last close) of the strongest stock after candle number `slot`."""
        np = self.np
        f, now, fresh = self.indicators(data, slot)
        rows = np.stack([f[n][slot] for n in self.m["names"]], 1)
        s = self.score(rows)
        s = np.where(fresh, s, 0.0)
        j = int(np.argmax(np.abs(s)))
        return float(s[j]), self.symbols[j], float(now[slot, j, 3]) if fresh[j] else 0.0

    def decide(self, data: dict, now: datetime, grace: float):
        """Called every moment. Returns (score, symbol, price) when there is a trade."""
        for slot in self.f5.TIMES:
            end = datetime.combine(now.date(), OPEN) + timedelta(minutes=5 * (slot + 1))
            key = (now.date(), slot)
            if key in self.done or not timedelta(seconds=grace) <= now - end <= timedelta(seconds=45):
                continue
            self.done.add(key)
            if len(self.days) < 22:
                log.warning("AI: only %d past days, needs 22", len(self.days))
                continue
            s, sym, px = self.strongest(data, slot)
            if abs(s) > abs(self.best[0]):
                self.best = (s, sym)
            log.info("AI %s: strongest %s %.2f (needs %.2f)", end.time(), sym, s, self.m["threshold"])
            if px and abs(s) > self.m["threshold"]:
                return s, sym, px
        return None
