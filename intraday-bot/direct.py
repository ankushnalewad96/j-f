"""Direct statistics. PAPER TRADING ONLY. Nothing here is learned or trained.

At 10:00 it reads 12 classic trend indicators for 33 large stocks. Each one is divided by
its own normal size, so they can be averaged. The stock with the strongest average trend is
bought (or sold short) if at least 80% of the indicators agree and the trend is stronger
than on two out of three normal days. direct_stats.json holds the normal sizes."""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path

from brain import OPEN

log = logging.getLogger("bot")
SLOT = 8                        # the candle that ends at 10:00
AGREE = 0.8


class Direct:
    def __init__(self, path: Path, brain):
        self.m = json.loads(Path(path).read_text())
        self.brain = brain              # only for its price history and indicator code
        self.symbols = brain.symbols
        self.best = (0.0, "")
        self.done = None

    def age_days(self, today: date) -> int:
        return (today - date.fromisoformat(self.m["measured_to"])).days

    def score(self, rows):
        """rows: stock x 12 indicators. Average trend; 0 where too few indicators agree."""
        import numpy as np
        x = np.clip(rows / np.array(self.m["size"]), -4, 4)
        with np.errstate(all="ignore"):
            agree = np.maximum((x > 0).mean(1), (x < 0).mean(1))
            known = np.isfinite(x)
            s = np.where(known, x, 0).sum(1) / np.maximum(known.sum(1), 1)
        return np.where(agree >= AGREE, s, 0.0)

    def strongest(self, data: dict):
        import numpy as np
        f, now, fresh = self.brain.indicators(data, SLOT)
        rows = np.stack([f[n][SLOT] - (0.5 if n == "donch" else 0) for n in self.m["names"]], 1)
        s = np.where(fresh, self.score(rows), 0.0)
        j = int(np.argmax(np.abs(s)))
        return float(s[j]), self.symbols[j], float(now[SLOT, j, 3]) if fresh[j] else 0.0

    def decide(self, data: dict, now: datetime, grace: float):
        end = datetime.combine(now.date(), OPEN) + timedelta(minutes=5 * (SLOT + 1))
        if self.done == now.date() or not timedelta(seconds=grace) <= now - end <= timedelta(seconds=45):
            return None
        self.done = now.date()
        if len(self.brain.days) < 22:
            return None
        s, sym, px = self.strongest(data)
        self.best = (s, sym)
        log.info("Direct statistics: strongest %s %.2f (needs %.2f)", sym, s, self.m["threshold"])
        return (s, sym, px) if px and abs(s) > self.m["threshold"] else None
