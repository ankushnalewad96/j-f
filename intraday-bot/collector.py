"""Saves information the price history does not contain: company news, the Nifty options
table and the market's mood (Nifty, Bank Nifty, India VIX). Runs in the background and
only reads. A problem here never affects trading."""
from __future__ import annotations

import csv
import gzip
import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger("bot")
NEWS_COLUMNS = ["first_seen", "published", "symbol", "heading", "summary", "link"]
INDICES = ["NSE_INDEX|Nifty 50", "NSE_INDEX|Nifty Bank", "NSE_INDEX|India VIX"]


class Collector:
    def __init__(self, api, stocks: dict, folder: Path, ist):
        """stocks: Upstox instrument key -> symbol."""
        self.api, self.stocks, self.folder, self.ist = api, dict(stocks), Path(folder), ist
        self.stop_flag = threading.Event()
        self.saved = {"news": 0, "options": 0, "indices": 0}
        self.failed: dict = {}
        self.seen: set = set()
        self.thread: threading.Thread | None = None
        # job, seconds between runs
        self.jobs = [(self.news, 300), (self.options, 300), (self.indices, 60)]
        self.next = {f.__name__: 0.0 for f, _ in self.jobs}

    def _now(self):
        return datetime.now(self.ist)

    # news ----------------------------------------------------------------
    def _news_file(self) -> Path:
        return self.folder / f"news-{self._now():%Y}.csv"

    def load_seen(self):
        for f in self.folder.glob("news-*.csv"):
            with f.open(newline="", encoding="utf-8") as fh:
                self.seen |= {(r["symbol"], r["link"]) for r in csv.DictReader(fh)}

    def news(self):
        """Upstox returns the last 7 days, so news from days the bot was off is caught up.
        `first_seen` is when WE could have known it. Any test must use that time."""
        keys, new = list(self.stocks), []
        for i in range(0, len(keys), 30):
            for page in range(1, 6):
                data = self.api.news(keys[i:i + 30], page)
                items = [(k, a) for k, rows in data.items() for a in rows or []]
                for k, a in items:
                    mark = (self.stocks.get(k, k), a.get("article_link") or a.get("heading") or "")
                    if mark in self.seen:
                        continue
                    self.seen.add(mark)
                    ms = a.get("published_time")
                    when = datetime.fromtimestamp(float(ms) / 1000, self.ist) if ms else None
                    new.append([f"{self._now():%Y-%m-%d %H:%M:%S}",
                                f"{when:%Y-%m-%d %H:%M:%S}" if when else "", mark[0],
                                a.get("heading") or "", a.get("summary") or "", mark[1]])
                if len(items) < 100:
                    break
        if new:
            f = self._news_file()
            fresh = not f.exists()
            with f.open("a", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                if fresh:
                    w.writerow(NEWS_COLUMNS)
                w.writerows(new)
        self.saved["news"] += len(new)

    # market --------------------------------------------------------------
    def _market(self, kind, data):
        line = json.dumps(dict(time=f"{self._now():%Y-%m-%d %H:%M:%S}", kind=kind, data=data))
        with (self.folder / f"market-{self._now():%Y-%m-%d}.jsonl.gz").open("ab") as fh:
            fh.write(gzip.compress((line + "\n").encode(), 6))
        self.saved[kind] += 1

    def options(self):
        data = self.api.option_chain(INDICES[0], "current_week") or \
            self.api.option_chain(INDICES[0], "current_month")
        if data:
            self._market("options", data)

    def indices(self):
        data = self.api.raw_quotes(INDICES)
        if data:
            self._market("indices", {k: {x: v.get(x) for x in (
                "last_price", "ohlc", "net_change", "last_trade_time")} for k, v in data.items()})

    # running -------------------------------------------------------------
    def step(self, now=None):
        now = time.monotonic() if now is None else now
        for job, every in self.jobs:
            name = job.__name__
            if now < self.next[name]:
                continue
            self.next[name] = now + every
            try:
                job()
            except Exception as e:
                self.failed[name] = self.failed.get(name, 0) + 1
                if self.failed[name] == 1:
                    log.warning("Collector: %s unavailable (%s). Trading is not affected.", name, e)

    def _run(self):
        try:
            self.folder.mkdir(exist_ok=True)
            self.load_seen()
        except Exception as e:
            log.warning("Collector could not start: %s. Trading is not affected.", e)
            return
        while not self.stop_flag.is_set():
            self.step()
            self.stop_flag.wait(2)

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def close(self):
        self.stop_flag.set()
        if self.thread:
            self.thread.join(30)

    def summary(self) -> str:
        s = self.saved
        text = (f"Collector: {s['news']} new articles, {s['options']} options tables, "
                f"{s['indices']} market snapshots.")
        if self.failed:
            text += " Failed requests: " + ", ".join(f"{k} {v}" for k, v in self.failed.items()) + "."
        return text
