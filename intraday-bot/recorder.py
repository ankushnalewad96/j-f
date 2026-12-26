"""Saves the live buy and sell queues, which cannot be downloaded later.

One file a day in ./recordings (compressed CSV). A problem here never affects trading."""
from __future__ import annotations

import csv
import gzip
import io
import logging
import shutil
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger("bot")
LEVELS = 5
COLUMNS = (["time", "symbol", "last", "volume", "last_trade", "buy_total", "sell_total"]
           + [f"{side}{i}_{x}" for side in ("buy", "sell") for i in range(1, LEVELS + 1)
              for x in ("price", "qty", "orders")])


class Recorder:
    def __init__(self, folder: Path, ist, flush_every=60, min_free_gb=2.0):
        self.folder, self.ist = Path(folder), ist
        self.every, self.min_free = flush_every, min_free_gb
        self.rows: list = []
        self.last: dict = {}
        self.flushed = time.monotonic()
        self.count, self.gap_sum, self.gap_n = 0, 0.0, 0
        self.off = ""
        self.path: Path | None = None

    @staticmethod
    def _levels(side) -> list:
        out = []
        for i in range(LEVELS):
            x = side[i] if i < len(side or []) else {}
            out += [x.get("price") or 0, x.get("quantity") or 0, x.get("orders") or 0]
        return out

    def add(self, name: str, v: dict):
        """v: one stock's full quote exactly as Upstox sent it."""
        if self.off:
            return
        try:
            now = datetime.now(self.ist)
            depth = v.get("depth") or {}
            buy, sell = self._levels(depth.get("buy")), self._levels(depth.get("sell"))
            body = [v.get("last_price"), v.get("volume") or 0, v.get("last_trade_time") or 0,
                    v.get("total_buy_quantity") or 0, v.get("total_sell_quantity") or 0, *buy, *sell]
            if self.last.get(name) == body:
                return
            self.last[name] = body
            self.rows.append([now.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], name, *body])
            self.count += 1
            if 0 < buy[0] < sell[0]:
                self.gap_sum += (sell[0] - buy[0]) / ((sell[0] + buy[0]) / 2)
                self.gap_n += 1
            if time.monotonic() - self.flushed >= self.every:
                self.flush()
        except Exception as e:
            self._stop(e)

    def _stop(self, why):
        self.off = str(why) or type(why).__name__
        self.rows = []
        log.warning("Recorder stopped: %s. Trading is not affected.", self.off)

    def flush(self):
        """Each flush is a complete compressed block, so a crash loses a minute at most."""
        self.flushed = time.monotonic()
        if not self.rows or self.off:
            return
        try:
            self.folder.mkdir(exist_ok=True)
            if shutil.disk_usage(self.folder).free < self.min_free * 1e9:
                return self._stop(f"less than {self.min_free:g} GB free on the disk")
            self.path = self.folder / f"{self.rows[0][0][:10]}.csv.gz"
            text = io.StringIO()
            w = csv.writer(text, lineterminator="\n")
            if not self.path.exists():
                w.writerow(COLUMNS)
            w.writerows(self.rows)
            with self.path.open("ab") as fh:
                fh.write(gzip.compress(text.getvalue().encode(), 6))
            self.rows = []
        except Exception as e:
            self._stop(e)

    def summary(self) -> str:
        self.flush()
        if self.off:
            return f"Recorder stopped early: {self.off}"
        if not self.path:
            return "Recorder: nothing saved today."
        text = (f"Recorder: {self.count:,} snapshots saved, "
                f"{self.path.stat().st_size / 1e6:.1f} MB.")
        if self.gap_n:      # crossing the gap once to buy and once to sell costs one full gap
            text += (f" Real buy-sell gap: about \u20b9{self.gap_sum / self.gap_n * 40000:.0f} "
                     "on a \u20b940,000 trade.")
        return text
