#!/usr/bin/env python3
"""
Trading bot for NSE (Upstox or Zerodha).

  python intraday_bot.py invest               Nifty + gold strategy: check it now
  python intraday_bot.py serve                run every day, controlled by Telegram
                                              (BOT_STRATEGY=intraday or invest)

The intraday strategy below LOST money on real data (see README.md):


  python intraday_bot.py demo                 simulated market, no account needed
  python intraday_bot.py login                daily broker login
  python intraday_bot.py fetch --days 60      download 1-minute candles to ./data
  python intraday_bot.py backtest             run the strategy on ./data/*.csv
  python intraday_bot.py learn                download history and train the AI
  python intraday_bot.py paper                real live prices, simulated orders
  python intraday_bot.py live                 REAL orders, REAL money
  python intraday_bot.py check                test the broker connection, no orders

Strategy : "ai" is the combined AI (paper only). "vwap" follows stocks far from their average price at 11:30,
           with a stop at the exchange, until 15:00. "breakout" trades the morning
           range with targets and a trailing stop.
Emergency: create a file called STOP next to this script, or press Ctrl+C.
           Both square off everything and end the session.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import math
import os
import queue
import random
import statistics
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import date, datetime, time as dtime, timedelta, timezone
from pathlib import Path

import invest
import learner

HERE = Path(__file__).resolve().parent
IST = timezone(timedelta(hours=5, minutes=30))   # fixed: India has no clock changes
OPEN, CLOSE = dtime(9, 15), dtime(15, 30)
log = logging.getLogger("bot")


def now_ist() -> datetime:
    return datetime.now(IST).replace(tzinfo=None)


def hhmm(s: str) -> dtime:
    h, m = s.split(":")
    return dtime(int(h), int(m))


# ───────────────────────────── configuration ─────────────────────────────
LARGE = ("RELIANCE", "HDFCBANK", "ICICIBANK", "INFY", "SBIN", "TCS", "AXISBANK", "KOTAKBANK",
         "LT", "ITC", "BHARTIARTL", "HINDUNILVR", "BAJFINANCE", "MARUTI", "SUNPHARMA", "TITAN",
         "ULTRACEMCO", "NTPC", "POWERGRID", "TATASTEEL", "JSWSTEEL", "HINDALCO", "ONGC",
         "COALINDIA", "ADANIPORTS", "WIPRO", "TECHM", "HCLTECH", "DRREDDY", "CIPLA")


@dataclass
class Config:
    symbols: list = field(default_factory=lambda: list(LARGE))
    # "vwap": at 11:30 follow stocks far from their average price, hold to square-off
    # "breakout": the 9:15-9:30 range breakout
    # "ai": the combined AI in brain.py, paper only
    strategy: str = "vwap"
    vwap_time: str = "11:30"
    vwap_distance_pct: float = 0.8
    vwap_stop_pct: float = 2.0
    ai_order_value: float = 40000     # rupees per AI trade
    ai_stop_pct: float = 3.0
    ai_target_pct: float = 15.0       # take the profit at once; 0 = no target
    ai_max_fall: float = 7000         # rupees lost from the best point: the AI stops trading
    record: bool = True           # save live queues, news and options data in ./recordings
    # monthly strong-stocks strategy, paper only, runs beside the intraday one
    direct: bool = True               # fixed statistics beside the AI, paper only, see direct.py
    direct_stop_pct: float = 1.5
    direct_target_pct: float = 10.0
    options_ai: bool = True           # Nifty CE/PE on paper, see options_ai.py
    options_stop_points: float = 20
    options_max_fall: float = 20000
    options_brokerage: float = 0      # rupees an order: Kotak Neo API 0, Upstox 20
    momentum: bool = True
    momentum_budget: float = 100000
    momentum_small: bool = True
    # Nifty + gold strategy
    invest_budget: float = 100000
    invest_weights: dict = field(default_factory=lambda: {"NIFTYBEES": 0.5, "GOLDBEES": 0.5})
    invest_band: float = 0.05     # rebalance when this far off target
    # AI: "auto" = use it once it has passed its test on unseen days
    #     "off"  = plain rules only
    ai: str = "auto"
    learn_days: int = 365
    learn_symbols: list = field(default_factory=lambda: list(LARGE))
    broker: str = "upstox"        # upstox or zerodha
    capital: float = 100000        # rupees the bot may use
    # risk
    risk_per_trade_pct: float = 0.5   # % of capital lost if a stop is hit
    max_position_pct: float = 25      # max position value, % of capital
    max_open_positions: int = 3
    max_trades_per_day: int = 5
    max_daily_loss_pct: float = 1.5   # square off and stop for the day
    allow_short: bool = True
    # strategy
    candle_minutes: int = 5
    opening_range_minutes: int = 15
    max_opening_range_pct: float = 2.5
    volume_multiple: float = 1.0      # breakout candle vs today's median
    min_stop_pct: float = 0.4
    max_stop_pct: float = 1.5
    max_chase_pct: float = 0.3        # skip if price already ran away
    # exits, in multiples of initial risk (R)
    target1_r: float = 1.5
    book_fraction: float = 0.5
    target2_r: float = 3.0
    trail_r: float = 1.0
    trail_step_r: float = 0.25
    # clock (IST)
    last_entry: str = "14:00"
    square_off: str = "15:00"     # before every Upstox cut-off (15:05 was the earliest)
    # execution
    limit_buffer_pct: float = 0.15    # marketable-limit offset
    sl_limit_buffer_pct: float = 0.5  # gap between SL trigger and limit
    entry_timeout_s: float = 8
    stale_data_s: float = 15
    slippage_pct: float = 0.03        # simulated modes only
    # NSE intraday. brokerage_pct: Upstox 0.1, Zerodha 0.03, a zero-brokerage API 0.
    brokerage_pct: float = 0.1
    brokerage_cap: float = 20
    stt_sell_pct: float = 0.025
    exchange_pct: float = 0.00307
    sebi_pct: float = 0.0001
    stamp_buy_pct: float = 0.003
    gst_pct: float = 18

    @classmethod
    def load(cls, path: Path) -> "Config":
        raw = json.loads(path.read_text()) if path.exists() else {}
        unknown = set(raw) - {f.name for f in fields(cls)}
        if unknown:
            raise SystemExit(f"Unknown setting in {path.name}: {', '.join(sorted(unknown))}")
        cfg = cls(**raw)
        cfg.validate()
        return cfg

    def validate(self):
        checks = {
            "broker must be upstox or zerodha": self.broker in ("upstox", "zerodha"),
            "momentum_budget must be at least 40000": self.momentum_budget >= 40000,
            "invest_budget must be positive": self.invest_budget > 0,
            "invest_weights must be positive and add up to 1":
                bool(self.invest_weights) and min(self.invest_weights.values()) > 0
                and abs(sum(self.invest_weights.values()) - 1) < 1e-6,
            "invest_band must be between 0.01 and 0.5": 0.01 <= self.invest_band <= 0.5,
            "brokerage_pct and brokerage_cap must not be negative":
                self.brokerage_pct >= 0 and self.brokerage_cap >= 0,
            "ai must be auto or off": self.ai in ("auto", "off"),
            "strategy must be ai, vwap or breakout": self.strategy in ("ai", "vwap", "breakout"),
            "direct_stop_pct must be between 0 and 5": 0 < self.direct_stop_pct <= 5,
            "direct_target_pct must be 0 (off) or at least 1":
                self.direct_target_pct == 0 or self.direct_target_pct >= 1,
            "options_brokerage must not be negative": self.options_brokerage >= 0,
            "options_stop_points and options_max_fall must be positive":
                self.options_stop_points > 0 and self.options_max_fall > 0,
            "ai_max_fall must be positive": self.ai_max_fall > 0,
            "ai_target_pct must be 0 (off) or at least 1":
                self.ai_target_pct == 0 or self.ai_target_pct >= 1,
            "ai_order_value must be positive and ai_stop_pct between 0 and 5":
                self.ai_order_value > 0 and 0 < self.ai_stop_pct <= 5,
            "vwap_time must be a candle end between 9:30 and last_entry":
                dtime(9, 30) <= hhmm(self.vwap_time) <= hhmm(self.last_entry)
                and (hhmm(self.vwap_time).hour * 60 + hhmm(self.vwap_time).minute - 555)
                % max(self.candle_minutes, 1) == 0,
            "vwap_distance_pct and vwap_stop_pct must be positive":
                self.vwap_distance_pct > 0 and 0 < self.vwap_stop_pct <= 5,
            "symbols must not be empty": bool(self.symbols),
            "symbols must be unique": len(set(self.symbols)) == len(self.symbols),
            "capital must be positive": self.capital > 0,
            "risk_per_trade_pct must be between 0 and 2": 0 < self.risk_per_trade_pct <= 2,
            "max_daily_loss_pct must be between 0 and 10": 0 < self.max_daily_loss_pct <= 10,
            "max_position_pct must be between 0 and 100": 0 < self.max_position_pct <= 100,
            "book_fraction must be between 0 and 1": 0 < self.book_fraction <= 1,
            "target2_r must be above target1_r": self.target2_r > self.target1_r > 0,
            "trail_r and trail_step_r must be positive": self.trail_r > 0 and self.trail_step_r > 0,
            "min_stop_pct must not exceed max_stop_pct": 0 < self.min_stop_pct <= self.max_stop_pct,
            "opening range must be a multiple of the candle length":
                self.candle_minutes > 0 and self.opening_range_minutes > 0
                and self.opening_range_minutes % self.candle_minutes == 0,
            "times must satisfy last_entry < square_off <= 15:05":
                hhmm(self.last_entry) < hhmm(self.square_off) <= dtime(15, 5),
        }
        bad = [msg for msg, ok in checks.items() if not ok]
        if bad:
            raise SystemExit("Config problem: " + "; ".join(bad))


def charges(cfg: Config, side: str, qty: int, price: float) -> float:
    """Charges for one executed order."""
    v = qty * price
    brokerage = min(cfg.brokerage_cap, v * cfg.brokerage_pct / 100)
    exch, sebi = v * cfg.exchange_pct / 100, v * cfg.sebi_pct / 100
    tax = v * (cfg.stt_sell_pct if side == "SELL" else cfg.stamp_buy_pct) / 100
    return brokerage + exch + sebi + tax + (brokerage + exch + sebi) * cfg.gst_pct / 100


# ───────────────────────────── notifications ─────────────────────────────
def notify(msg: str, level=logging.INFO, quiet=False):
    """Log, and send to Telegram when TELEGRAM_TOKEN / TELEGRAM_CHAT_ID are set."""
    log.log(logging.DEBUG if quiet else level, msg)
    token, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if quiet or not token or not chat:
        return

    def send():
        try:
            data = urllib.parse.urlencode({"chat_id": chat, "text": msg}).encode()
            urllib.request.urlopen(
                f"https://api.telegram.org/bot{token}/sendMessage", data, timeout=10).close()
        except Exception as e:  # never log the URL: it holds the token
            log.warning("Telegram message failed (%s)", type(e).__name__)
    threading.Thread(target=send).start()


# ───────────────────────────── strategy ─────────────────────────────
@dataclass
class Candle:
    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0
    partial: bool = False   # bot started midway through this candle


@dataclass
class Signal:
    symbol: str
    side: str
    price: float
    stop_distance: float
    strength: float = 0.0   # the strongest signals are taken first
    hold: bool = False      # no targets: keep until the stop or square-off
    value: float = 0.0      # fixed rupees to trade, instead of sizing by risk


class SymbolData:
    """Builds today's candles for one symbol."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.candles: list[Candle] = []
        self.current: Candle | None = None
        self.last_price = 0.0
        self.last_time: datetime | None = None

    def bucket(self, ts: datetime) -> datetime:
        base = datetime.combine(ts.date(), OPEN)
        n = int((ts - base).total_seconds() // (self.cfg.candle_minutes * 60))
        return base + timedelta(minutes=n * self.cfg.candle_minutes)

    def add(self, ts: datetime, price: float, volume: float = 0):
        self.last_price, self.last_time = price, ts
        b = self.bucket(ts)
        c = self.current
        if c is None and self.candles and b <= self.candles[-1].start:
            self.candles[-1].volume += volume   # tick arrived after its candle closed
            return
        if c is None or b > c.start:
            if c:
                self.candles.append(c)
            first = c is None and not self.candles
            late = first and (ts - b).total_seconds() > 20
            resumed = c is None and self.candles and b > self.candles[-1].start \
                and (ts - b).total_seconds() > 20
            self.current = Candle(b, price, price, price, price, volume, bool(late or resumed))
        else:   # a slightly late tick is folded into the current candle
            c.high, c.low = max(c.high, price), min(c.low, price)
            c.close, c.volume = price, c.volume + volume

    def close_due(self, now: datetime, grace: float = 0):
        now -= timedelta(seconds=grace)
        if self.current and now >= self.current.start + timedelta(minutes=self.cfg.candle_minutes):
            self.candles.append(self.current)
            self.current = None


def vwap_signal(cfg: Config, symbol: str, cs: list[Candle]) -> Signal | None:
    """Once a day, on the candle that ends at vwap_time."""
    if not cs or cs[-1].partial:
        return None
    if (cs[-1].start + timedelta(minutes=cfg.candle_minutes)).time() != hhmm(cfg.vwap_time):
        return None
    vol = sum(c.volume for c in cs)
    expected = (cs[-1].start - datetime.combine(cs[-1].start.date(), OPEN)).seconds \
        // (cfg.candle_minutes * 60) + 1
    if vol <= 0 or len(cs) != expected or any(c.partial for c in cs):
        return None         # part of the morning is missing, so the average is unknown
    vwap = sum((c.high + c.low + c.close) / 3 * c.volume for c in cs) / vol
    px = cs[-1].close
    far = (px / vwap - 1) * 100
    if abs(far) < cfg.vwap_distance_pct or (far < 0 and not cfg.allow_short):
        return None
    return Signal(symbol, "BUY" if far > 0 else "SELL", px, px * cfg.vwap_stop_pct / 100,
                  abs(far), True)


def find_signal(cfg, symbol, cs):
    return (vwap_signal if cfg.strategy == "vwap" else breakout_signal)(cfg, symbol, cs)


def breakout_signal(cfg: Config, symbol: str, cs: list[Candle]) -> Signal | None:
    """Evaluated once, on each completed candle. Uses only completed candles."""
    n = cfg.opening_range_minutes // cfg.candle_minutes
    if len(cs) <= n or cs[-1].partial:
        return None
    rng = cs[:n]
    base = datetime.combine(cs[-1].start.date(), OPEN)
    if any(c.partial or c.start != base + timedelta(minutes=i * cfg.candle_minutes)
           for i, c in enumerate(rng)):
        return None   # opening range is incomplete, so today's levels are unknown
    hi, lo = max(c.high for c in rng), min(c.low for c in rng)
    last, prev = cs[-1], cs[-2]
    px = last.close
    if (hi - lo) / px * 100 > cfg.max_opening_range_pct:
        return None
    vol = sum(c.volume for c in cs)
    if vol <= 0:
        return None
    vwap = sum((c.high + c.low + c.close) / 3 * c.volume for c in cs) / vol
    if last.volume < cfg.volume_multiple * statistics.median(c.volume for c in cs[:-1]):
        return None
    if prev.close <= hi < px and px > vwap:
        side = "BUY"
    elif cfg.allow_short and prev.close >= lo > px and px < vwap:
        side = "SELL"
    else:
        return None
    atr = statistics.fmean(c.high - c.low for c in cs[-14:])
    dist = max(abs(px - (hi + lo) / 2), atr)
    dist = min(max(dist, px * cfg.min_stop_pct / 100), px * cfg.max_stop_pct / 100)
    return Signal(symbol, side, px, dist)


# ───────────────────────────── brokers ─────────────────────────────
class OrderFailed(Exception):
    """The order definitely did not go through."""


class OrderUncertain(Exception):
    """We cannot tell what happened. Never send another order on this."""


@dataclass
class Fill:
    qty: int = 0
    avg: float = 0.0
    done: bool = True      # order can no longer fill


def opposite(side):
    return "SELL" if side == "BUY" else "BUY"


def round_tick(price: float, tick: float, up: bool) -> float:
    n = price / tick
    n = math.ceil(n - 1e-9) if up else math.floor(n + 1e-9)
    return round(n * tick, 2)


class PaperBroker:
    simulated = True

    def __init__(self, cfg: Config):
        self.cfg, self.sl, self.intrabar = cfg, {}, False

    def _slip(self, side, price):
        s = price * self.cfg.slippage_pct / 100
        return price + s if side == "BUY" else price - s

    def execute(self, symbol, side, qty, price, urgent=0) -> Fill:
        return Fill(qty, self._slip(side, price))

    def place_stop(self, symbol, side, qty, trigger) -> str:
        oid = uuid.uuid4().hex[:10]
        self.sl[oid] = dict(symbol=symbol, side=side, qty=qty, trigger=trigger, fill=None)
        return oid

    def modify_stop(self, oid, qty, trigger):
        self.sl[oid].update(qty=qty, trigger=trigger)

    def cancel_stop(self, oid) -> Fill:
        o = self.sl.pop(oid, None)
        return (o and o["fill"]) or Fill()

    def on_price(self, symbol, price):
        for o in self.sl.values():
            if o["symbol"] != symbol or o["fill"]:
                continue
            hit = price <= o["trigger"] if o["side"] == "SELL" else price >= o["trigger"]
            if hit:     # inside a backtest bar the stop level traded; on a gap it did not
                base = o["trigger"] if self.intrabar else price
                o["fill"] = Fill(o["qty"], self._slip(o["side"], base))

    def stop_status(self, oid) -> Fill:
        return self.sl[oid]["fill"] or Fill(done=False)

    def restore_stop(self, pos):
        self.sl[pos.sl_id] = dict(symbol=pos.symbol, side=opposite(pos.side),
                                  qty=pos.qty, trigger=pos.stop, fill=None)


class LiveBroker:
    """Upstox or Zerodha. Uses only LIMIT and SL (stop-limit) orders, intraday product."""
    simulated = False
    product = "MIS"         # CNC for delivery
    FINAL = ("COMPLETE", "REJECTED", "CANCELLED")

    def __init__(self, kite, cfg: Config, ticks: dict, sleep=time.sleep):
        self.k, self.cfg, self.ticks, self.sleep = kite, cfg, ticks, sleep
        self.sent = deque(maxlen=5)

    def _throttle(self):    # at most 5 order requests a second; the legal cap is 10
        if len(self.sent) == 5:
            wait = 1.05 - (time.monotonic() - self.sent[0])
            if wait > 0:
                time.sleep(wait)
        self.sent.append(time.monotonic())

    def _place(self, **kw) -> str:
        tag = "ib" + uuid.uuid4().hex[:16]
        self._throttle()
        try:
            return self.k.place_order(variety="regular", exchange="NSE", product=self.product,
                                      validity="DAY", tag=tag, **kw)
        except Exception as e:
            if type(e).__name__ in ("InputException", "TokenException",
                                    "PermissionException", "MarginException"):
                raise OrderFailed(str(e)) from e
            # A timeout can hide a successful order, so look for our tag first.
            clean = 0
            for _ in range(8):
                self.sleep(1)
                try:
                    for o in self.k.orders() or []:
                        if o.get("tag") == tag:
                            return o["order_id"]
                    clean += 1
                except Exception:
                    continue
                if clean >= 3:
                    raise OrderFailed(str(e)) from e
            raise OrderUncertain(f"order {tag}: {e}") from e

    def _state(self, oid) -> dict:
        return self.k.order_history(oid)[-1]

    @staticmethod
    def _fill(o) -> Fill:
        return Fill(int(o.get("filled_quantity") or 0), float(o.get("average_price") or 0),
                    o["status"] in LiveBroker.FINAL)

    def _wait(self, oid, seconds) -> dict | None:
        """Poll until the order is final. None means still working or unreachable."""
        end = time.monotonic() + seconds
        while True:
            try:
                o = self._state(oid)
                if o["status"] in self.FINAL:
                    return o
            except Exception as e:
                log.warning("order status check failed: %s", e)
            if time.monotonic() >= end:
                return None
            self.sleep(0.4)

    def _cancel(self, oid) -> dict:
        for _ in range(5):
            self._throttle()
            try:
                self.k.cancel_order(variety="regular", order_id=oid)
            except Exception as e:      # often: it has just filled
                log.info("cancel %s: %s", oid, e)
            o = self._wait(oid, 4)
            if o:
                return o
        raise OrderUncertain(f"order {oid} could not be cancelled or confirmed")

    def execute(self, symbol, side, qty, price, urgent=0) -> Fill:
        """Marketable limit order. Returns what actually filled."""
        off = price * self.cfg.limit_buffer_pct * (1 + urgent) / 100
        buy = side == "BUY"
        limit = round_tick(price + off if buy else price - off, self.ticks[symbol], buy)
        oid = self._place(tradingsymbol=symbol, transaction_type=side, quantity=qty,
                          order_type="LIMIT", price=limit)
        o = self._wait(oid, self.cfg.entry_timeout_s) or self._cancel(oid)
        f = self._fill(o)
        if o["status"] == "REJECTED" and not f.qty:
            raise OrderFailed(o.get("status_message") or "rejected")
        return f

    def _sl_prices(self, symbol, side, trigger):
        t = self.ticks[symbol]
        buy = side == "BUY"
        trig = round_tick(trigger, t, buy)
        off = trig * self.cfg.sl_limit_buffer_pct / 100
        return trig, round_tick(trig + off if buy else trig - off, t, buy)

    def place_stop(self, symbol, side, qty, trigger) -> str:
        trig, limit = self._sl_prices(symbol, side, trigger)
        oid = self._place(tradingsymbol=symbol, transaction_type=side, quantity=qty,
                          order_type="SL", price=limit, trigger_price=trig)
        for _ in range(15):     # accepted by the exchange, or refused?
            try:
                o = self._state(oid)
                if o["status"] in ("TRIGGER PENDING", "OPEN", "COMPLETE"):
                    return oid
                if o["status"] in ("REJECTED", "CANCELLED"):
                    raise OrderFailed(o.get("status_message") or o["status"])
            except OrderFailed:
                raise
            except Exception as e:
                log.warning("stop status check failed: %s", e)
            self.sleep(0.4)
        self._cancel(oid)       # raises OrderUncertain if even that is unclear
        raise OrderFailed("stop order was not confirmed in time")

    def modify_stop(self, oid, qty, trigger):
        o = self._state(oid)
        if o["status"] != "TRIGGER PENDING":
            raise OrderFailed(f"stop is {o['status']}")
        trig, limit = self._sl_prices(o["tradingsymbol"], o["transaction_type"], trigger)
        self._throttle()
        try:
            self.k.modify_order(variety="regular", order_id=oid, quantity=qty,
                                order_type="SL", price=limit, trigger_price=trig)
        except Exception as e:
            log.warning("modify stop %s: %s", oid, e)
        for _ in range(10):
            try:
                o = self._state(oid)
                if o["status"] in self.FINAL + ("OPEN",):
                    raise OrderFailed(f"stop is {o['status']}")
                if (o["status"] == "TRIGGER PENDING" and int(o["quantity"]) == qty
                        and abs(float(o["trigger_price"]) - trig) < 1e-6):
                    return
            except OrderFailed:
                raise
            except Exception as e:
                log.warning("stop status check failed: %s", e)
            self.sleep(0.3)
        raise OrderFailed("stop change was not confirmed")

    def cancel_stop(self, oid) -> Fill:
        o = self._state(oid)
        return self._fill(o if o["status"] in self.FINAL else self._cancel(oid))

    def stop_status(self, oid) -> Fill:
        return self._fill(self._state(oid))

    def on_price(self, symbol, price):
        pass

    def restore_stop(self, pos):
        pass

    def cancel_strays(self, known: set):
        """Cancel leftover working orders that this bot placed and lost track of."""
        for o in self.k.orders() or []:
            if (str(o.get("tag") or "").startswith("ib") and o["status"] not in self.FINAL
                    and o["order_id"] not in known):
                self._cancel(o["order_id"])

    def net_positions(self) -> dict:
        return {p["tradingsymbol"]: int(p["quantity"]) for p in self.k.positions()["net"]
                if p["product"] == "MIS" and p["exchange"] == "NSE" and int(p["quantity"])}


# ───────────────────────────── engine ─────────────────────────────
@dataclass
class Position:
    symbol: str
    side: str
    qty: int                # still open
    entry: float
    risk: float             # initial stop distance per share (1R)
    stop: float
    best: float
    opened: str
    sl_id: str | None = None
    booked: bool = False
    exiting: str = ""       # reason, once an exit has begun
    frozen: bool = False    # order state unknown: hands off, human needed
    pnl: float = 0.0        # net, for the parts already closed
    hold: bool = False
    size: int = 0           # shares originally filled

    def __post_init__(self):
        self.size = self.size or self.qty

    @property
    def sign(self):
        return 1 if self.side == "BUY" else -1


def trades_file(folder: Path, mode: str, cfg) -> Path:
    return folder / f"trades_{mode}{'_ai' if cfg.strategy == 'ai' else ''}.csv"


class Engine:
    def __init__(self, cfg: Config, broker, folder: Path | None, mode: str, quiet=False):
        self.cfg, self.broker, self.mode, self.quiet = cfg, broker, mode, quiet
        self.folder = folder            # None: keep nothing on disk
        self.data = {s: SymbolData(cfg) for s in cfg.symbols}
        self.seen = {s: 0 for s in cfg.symbols}
        self.pos: dict[str, Position] = {}
        self.realised = 0.0
        self.trades: list[dict] = []
        self.attempted: list[str] = []
        self.entries = 0
        self.brain = None       # the combined AI, see brain.py
        self.judge = None       # AI: (signal, candles) -> (take it?, note)
        self.halted = ""
        self.day: date | None = None
        self.sl_checked: dict[str, float] = {}
        self.stopped: dict = {}     # stops that filled and still need a check

    # persistence ---------------------------------------------------------
    @property
    def state_file(self):
        return self.folder / f"state_{self.mode}.json"

    def save(self):
        if not self.folder:
            return
        s = dict(day=str(self.day), realised=self.realised, entries=self.entries,
                 attempted=self.attempted, halted=self.halted, trades=self.trades,
                 stopped=self.stopped, positions=[asdict(p) for p in self.pos.values()])
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(s, indent=1))
        os.replace(tmp, self.state_file)

    def restore(self, today: date):
        """Pick up today's session after a restart, and check it against the broker."""
        self.day = today
        if self.folder and self.state_file.exists():
            s = json.loads(self.state_file.read_text())
            if s["day"] == str(today):
                self.realised, self.entries = s["realised"], s["entries"]
                self.attempted, self.halted = s["attempted"], s["halted"]
                self.trades = s["trades"]
                self.stopped = {k: tuple(v) for k, v in s.get("stopped", {}).items()}
                if self.halted in ("Ctrl+C", "STOP file"):
                    self.halted = ""
                for p in s["positions"]:
                    pos = Position(**p)
                    if pos.symbol not in self.data:
                        raise SystemExit(f"{pos.symbol} is open but missing from config symbols.")
                    self.pos[pos.symbol] = pos
                    if pos.sl_id:
                        self.broker.restore_stop(pos)
                notify(f"Restarted: {len(self.pos)} open, day P&L ₹{self.realised:.0f}",
                       quiet=self.quiet)
            elif s["positions"] and self.mode == "live":
                raise SystemExit("The saved state shows open positions from an earlier day. "
                                 "Check them in your broker app, then delete " + self.state_file.name)
        if self.broker.simulated:
            return
        for p in list(self.pos.values()):       # stops that filled while we were away
            if p.sl_id and not p.frozen:
                self._check_stop(p, force=True, strict=True)
        self.broker.cancel_strays({p.sl_id for p in self.pos.values()})
        held = self.broker.net_positions()
        for p in list(self.pos.values()):       # adopt what an unclear order really did
            if p.frozen:
                n = held.get(p.symbol, 0) * p.sign
                if n > 0:
                    p.qty = p.size = n
                elif n == 0:
                    self.pos.pop(p.symbol)
        ours = {p.symbol: p.sign * p.qty for p in self.pos.values()}
        diff = [f"{s}: broker {held.get(s, 0)}, bot {ours.get(s, 0)}"
                for s in self.cfg.symbols if held.get(s, 0) != ours.get(s, 0)
                and s not in self.stopped]
        if diff:
            raise SystemExit("Positions do not match your broker, so the bot will not start. "
                             "These may have NO stop-loss. Fix them in your broker app first:\n  "
                             + "\n  ".join(diff))
        for p in self.pos.values():
            p.frozen = False
            if not p.sl_id:
                p.exiting = p.exiting or "restart without stop"

    # accounting ----------------------------------------------------------
    def _book(self, p: Position, qty: int, price: float, reason: str):
        if qty <= 0:
            return
        gross = p.sign * (price - p.entry) * qty
        cost = (charges(self.cfg, opposite(p.side), qty, price)
                + charges(self.cfg, p.side, p.size, p.entry) * qty / p.size)
        net = gross - cost
        p.qty -= qty
        p.pnl += net
        self.realised += net
        t = dict(date=str(self.day), time=self.clock.strftime("%H:%M:%S"), symbol=p.symbol,
                 side=p.side, qty=qty, entry=round(p.entry, 2), exit=round(price, 2),
                 charges=round(cost, 2), net=round(net, 2), reason=reason)
        self.trades.append(t)
        if self.folder:
            f = trades_file(self.folder, self.mode, self.cfg)
            new = not f.exists()
            with f.open("a", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=list(t))
                if new:
                    w.writeheader()
                w.writerow(t)
        notify(f"[{self.mode}] {p.symbol} closed {qty} @ {price:.2f} ({reason}) "
               f"net ₹{net:+.0f} | day ₹{self.realised:+.0f}", quiet=self.quiet)
        if p.qty <= 0:
            self.pos.pop(p.symbol, None)
        self.save()

    def day_pnl(self) -> float:
        u = 0.0
        for p in self.pos.values():
            px = self.data[p.symbol].last_price or p.entry
            u += p.sign * (px - p.entry) * p.qty
        return self.realised + u

    def halt(self, why: str):
        if not self.halted:
            self.halted = why
            notify(f"[{self.mode}] No more entries today: {why}", logging.WARNING, self.quiet)
            self.save()

    def _freeze(self, p: Position, e: Exception):
        p.frozen = True
        self.halt("order state unknown")
        notify(f"URGENT {p.symbol}: order state unknown ({e}). The bot will not touch it. "
               f"Open your broker app and check the position and its orders now.", logging.CRITICAL,
               self.quiet)
        self.save()

    # exits ---------------------------------------------------------------
    def exit(self, p: Position, price: float, reason: str):
        """Cancel the stop, confirm it is dead, then close whatever is left."""
        if p.frozen:
            return
        p.exiting = p.exiting or reason
        self.save()
        try:
            if p.sl_id:
                try:
                    f = self.broker.cancel_stop(p.sl_id)
                except OrderUncertain as e:     # cancelling again later is safe
                    raise RuntimeError(e) from e
                p.sl_id = None
                if f.qty:
                    self.stopped[p.symbol] = (p.sign, f.qty)
                self._book(p, min(f.qty, p.qty), f.avg, "stop-loss")
            for attempt in range(4):
                if p.qty > 0:
                    self._sync(p, price)
                if p.qty <= 0:
                    return
                f = self.broker.execute(p.symbol, opposite(p.side), p.qty, price, urgent=attempt)
                self._book(p, f.qty, f.avg, p.exiting)
        except OrderUncertain as e:
            return self._freeze(p, e)
        except OrderFailed as e:
            notify(f"{p.symbol}: exit order refused ({e}); retrying", logging.ERROR, self.quiet)
        except Exception as e:
            notify(f"{p.symbol}: exit interrupted ({e}); retrying", logging.ERROR, self.quiet)
        if p.qty > 0:
            self.save()

    def _sync(self, p: Position, price: float, only_check=False) -> bool:
        """Never sell what we no longer hold: the broker's own square-off, or you in the
        app, may have closed it. True if the broker holds less than we think."""
        if self.broker.simulated:
            return False
        for wait in (1, 1, 1, 0):       # the position list can lag behind a fill
            net = self.broker.net_positions().get(p.symbol, 0) * p.sign
            held = max(0, net)
            if held >= p.qty:
                return False
            if wait:
                self.broker.sleep(wait)
        if not only_check:
            if net < 0:         # we are the wrong way round, see _undo_reversal
                self.stopped[p.symbol] = (p.sign, min(-net, p.size))
            notify(f"{p.symbol}: {p.qty - held} shares were closed outside the bot. "
                   "The price in the log is an estimate.", logging.WARNING, self.quiet)
            self._book(p, p.qty - held, price, "closed outside the bot")
        return True

    def _undo_reversal(self):
        """If a position was closed elsewhere and our stop then filled too, we are now
        the wrong way round. Close that, once, and never more than the stop traded."""
        if self.broker.simulated:
            return
        for sym, (sign, qty) in list(self.stopped.items()):
            if sym in self.pos:
                continue
            try:
                for wait in (2, 0):     # look twice, the list can lag
                    wrong = -sign * self.broker.net_positions().get(sym, 0)
                    if wait and wrong > 0:
                        self.broker.sleep(wait)
                if wrong <= 0:
                    del self.stopped[sym]
                    continue
                wrong = min(wrong, qty)
                side = "BUY" if sign > 0 else "SELL"
                notify(f"{sym}: the stop filled after the position was closed elsewhere. "
                       f"Closing the extra {wrong} shares.", logging.WARNING, self.quiet)
                f = self.broker.execute(sym, side, wrong, self.data[sym].last_price, urgent=1)
                if f.qty >= wrong:
                    del self.stopped[sym]
                else:
                    self.stopped[sym] = (sign, wrong - f.qty)
            except OrderUncertain as e:
                del self.stopped[sym]
                self.halt("order state unknown")
                notify(f"URGENT {sym}: order state unknown ({e}). Check your broker app now.",
                       logging.CRITICAL, self.quiet)
            except Exception as e:
                log.warning("%s: check after stop failed (%s)", sym, e)

    def _watch_positions(self):
        """Every 30 seconds: a position closed elsewhere must not leave its stop behind."""
        if self.broker.simulated or not self.pos or time.monotonic() - self.synced < 30:
            return
        self.synced = time.monotonic()
        for p in list(self.pos.values()):
            if p.frozen or p.exiting or not p.sl_id:
                continue
            px = self.data[p.symbol].last_price or p.entry
            try:
                if self._sync(p, px, only_check=True) and not self._check_stop(p, force=True):
                    self.exit(p, px, "closed outside the bot")
            except Exception as e:
                log.warning("%s: position check failed (%s)", p.symbol, e)
                self.synced -= 25       # try again in 5 seconds

    def exit_all(self, reason: str):
        for p in list(self.pos.values()):
            self.exit(p, self.data[p.symbol].last_price or p.entry, reason)

    def _check_stop(self, p: Position, force=False, strict=False) -> bool:
        """True if the position was closed, or is being closed, by its stop."""
        if not self.broker.simulated and not force:
            if time.monotonic() - self.sl_checked.get(p.symbol, 0) < 1:
                return False
        self.sl_checked[p.symbol] = time.monotonic()
        try:
            f = self.broker.stop_status(p.sl_id)
        except Exception as e:      # keep managing by price; the stop is still at the exchange
            if strict:
                raise
            log.warning("%s: stop status unavailable (%s)", p.symbol, e)
            return False
        if f.done:
            p.sl_id = None
            reason = "trailing stop" if p.booked else "stop-loss"
            if f.qty:
                self.stopped[p.symbol] = (p.sign, f.qty)
                self._book(p, min(f.qty, p.qty), f.avg, reason)
            if p.qty > 0:       # stop was cancelled or rejected outside the bot
                p.exiting = "stop order missing"
                return False
            return True
        return False

    def manage(self, symbol: str, price: float):
        """Called with every new price of a symbol that has a position."""
        self.broker.on_price(symbol, price)
        p = self.pos.get(symbol)
        if not p or p.frozen:
            return
        if p.exiting:
            return self.exit(p, price, p.exiting)
        if self._check_stop(p):
            return
        if p.exiting:
            return self.exit(p, price, p.exiting)
        cfg, sg = self.cfg, p.sign
        # The exchange stop is a stop-LIMIT: in a fast move it can trigger, not fill.
        if sg * (p.stop - price) > p.stop * cfg.sl_limit_buffer_pct / 200:
            if not self.broker.simulated and not self._check_stop(p, force=True):
                return self.exit(p, price, "stop-loss (chased)")
            return
        p.best = max(p.best, price) if sg > 0 else min(p.best, price)
        def at(level):      # a backtest bar jumps past the level; fill at the level
            return level if self.broker.simulated and self.broker.intrabar else price

        if p.hold:
            goal = p.entry * (1 + sg * cfg.ai_target_pct / 100)
            if cfg.strategy == "ai" and cfg.ai_target_pct and sg * (price - goal) >= 0:
                return self.exit(p, at(goal), "target")
            return
        t1, t2 = p.entry + sg * cfg.target1_r * p.risk, p.entry + sg * cfg.target2_r * p.risk

        if not p.booked and sg * (price - t1) >= 0:
            part = int(p.qty * cfg.book_fraction)
            if part < 1 or part >= p.qty:
                return self.exit(p, at(t1), "target 1")
            self._book_part(p, part, at(t1))
            if symbol not in self.pos or p.exiting or p.frozen:
                return
        if p.booked and sg * (price - t2) >= 0:
            return self.exit(p, at(t2), "target 2")
        if p.booked:
            trail = p.best - sg * cfg.trail_r * p.risk
            if sg * (trail - p.stop) >= cfg.trail_step_r * p.risk:
                self._move_stop(p, p.qty, trail)

    def _move_stop(self, p, qty, trigger) -> bool:
        try:
            self.broker.modify_stop(p.sl_id, qty, trigger)
            p.stop = trigger
            self.save()
            return True
        except Exception as e:
            log.warning("%s: stop not moved (%s)", p.symbol, e)
            return False

    def _book_part(self, p: Position, part: int, price: float):
        # Shrink the stop BEFORE selling, so both can never fill for more than we hold.
        try:
            if self._sync(p, price, only_check=True):
                return self.exit(p, price, "closed outside the bot")
        except Exception as e:      # cannot confirm what we hold: try on the next price
            return log.warning("%s: booking delayed (%s)", p.symbol, e)
        p.booked = True
        keep = p.qty - part
        if not self._move_stop(p, keep, p.entry):
            return self.exit(p, price, "target 1")
        try:
            f = self.broker.execute(p.symbol, opposite(p.side), part, price)
        except OrderUncertain as e:
            return self._freeze(p, e)
        except Exception as e:
            log.warning("%s: partial booking failed (%s)", p.symbol, e)
            f = Fill()
        self._book(p, f.qty, f.avg, "target 1")
        if p.qty > keep and not self._move_stop(p, p.qty, p.stop):
            self.exit(p, price, "target 1")

    # entries -------------------------------------------------------------
    def enter(self, s: Signal):
        cfg = self.cfg
        t = self.clock.time()
        if (self.halted or s.symbol in self.attempted or t > hhmm(cfg.last_entry)
                or len(self.pos) >= cfg.max_open_positions
                or self.entries >= cfg.max_trades_per_day):
            return
        price = self.data[s.symbol].last_price
        if abs(price - s.price) / s.price * 100 > cfg.max_chase_pct:
            return log.info("%s: price moved too far from the signal, skipped", s.symbol)
        used = sum(p.qty * p.entry for p in self.pos.values())
        size = s.value / price if s.value else min(
            cfg.capital * cfg.risk_per_trade_pct / 100 / s.stop_distance,
            cfg.capital * cfg.max_position_pct / 100 / price)
        qty = int(min(size, (cfg.capital - used) / price))
        if qty < 1:
            return log.info("%s: too expensive for the risk limits, skipped", s.symbol)
        self.attempted.append(s.symbol)     # one try per symbol per day
        self.save()
        sign = 1 if s.side == "BUY" else -1
        try:
            f = self.broker.execute(s.symbol, s.side, qty, price)
        except OrderUncertain as e:
            p = Position(s.symbol, s.side, qty, price, s.stop_distance,
                         price - sign * s.stop_distance, price, str(self.clock), hold=s.hold)
            self.pos[s.symbol] = p
            return self._freeze(p, e)
        except OrderFailed as e:
            return notify(f"{s.symbol}: entry refused ({e})", logging.WARNING, self.quiet)
        if not f.qty:
            return log.info("%s: entry did not fill, cancelled", s.symbol)
        p = Position(s.symbol, s.side, f.qty, f.avg, s.stop_distance,
                     f.avg - sign * s.stop_distance, f.avg, str(self.clock), hold=s.hold)
        self.pos[s.symbol] = p
        self.entries += 1
        self.save()
        try:
            p.sl_id = self.broker.place_stop(s.symbol, opposite(s.side), p.qty, p.stop)
        except OrderUncertain as e:
            return self._freeze(p, e)
        except Exception as e:
            notify(f"{s.symbol}: stop-loss refused ({e}), closing now", logging.ERROR, self.quiet)
            return self.exit(p, price, "no stop-loss")
        self.save()
        notify(f"[{self.mode}] {s.side} {p.qty} {s.symbol} @ {p.entry:.2f} | stop {p.stop:.2f} | "
               + ((f"take profit at {p.entry * (1 + sign * cfg.ai_target_pct / 100):.2f}, or close at square-off"
                   if cfg.strategy == "ai" and cfg.ai_target_pct else "hold to square-off") if p.hold else
                  f"target {p.entry + sign * cfg.target1_r * p.risk:.2f}"), quiet=self.quiet)

    # clock ---------------------------------------------------------------
    def step(self, now: datetime):
        """Close due candles, act on signals, enforce the day's limits."""
        self.clock = now
        self._undo_reversal()
        self._watch_positions()
        if now.time() >= hhmm(self.cfg.square_off):
            self.halt("square-off time")
            self.exit_all("square-off")
            return
        if self.day_pnl() <= -self.cfg.capital * self.cfg.max_daily_loss_pct / 100:
            self.halt("daily loss limit")
            self.exit_all("daily loss limit")
        found = []
        for sym, d in self.data.items():
            d.close_due(now, self.grace)
            if len(d.candles) > self.seen[sym]:
                self.seen[sym] = len(d.candles)
                age = now - d.candles[-1].start - timedelta(minutes=self.cfg.candle_minutes)
                if age <= timedelta(seconds=30) and not self.brain:
                    s = find_signal(self.cfg, sym, d.candles)
                    if s and sym not in self.attempted:
                        found.append(s)
        if self.brain and not self.entries and not self.attempted and not self.halted:
            hit = self.brain.decide(self.data, now, self.grace)
            if hit and (hit[0] > 0 or self.cfg.allow_short):
                score, sym, px = hit
                notify(f"[{self.mode}] {'Direct statistics' if self.mode == DIRECT else 'AI'}: {'BUY' if score > 0 else 'SELL'} {sym}, strength "
                       f"{abs(score):.1f} (needs {self.brain.m['threshold']:.1f})", quiet=self.quiet)
                found.append(Signal(sym, "BUY" if score > 0 else "SELL", px,
                                    px * self.cfg.ai_stop_pct / 100, abs(score), True,
                                    self.cfg.ai_order_value))
        for s in sorted(found, key=lambda s: -s.strength):
            if self.judge:
                take, note = self.judge(s, self.data[s.symbol].candles)
                if not self.halted:
                    notify(f"[{self.mode}] {s.symbol} {s.side} signal: {note}", quiet=self.quiet)
                if not take:    # the AI learned on the first signal of a day only
                    self.attempted.append(s.symbol)
                    self.save()
                    continue
            self.enter(s)

    clock = datetime.min
    synced = float("-inf")
    grace = 0.0     # seconds to wait for late ticks before closing a candle


# ───────────────────────────── backtest and demo ─────────────────────────────
TREND = 0.00012


def synthetic_day(day: date, seed: int, price: float) -> list[Candle]:
    """Random walk with hourly trends built in, which flatters a breakout strategy.
    NOT real market data."""
    r = random.Random(seed)
    out, drift = [], 0.0
    t0 = datetime.combine(day, OPEN)
    for i in range(375):
        if i % 60 == 0:
            drift = r.gauss(0, TREND)
        path = [price]
        for _ in range(6):
            path.append(path[-1] * (1 + drift / 6 + r.gauss(0, 0.00025)))
        price = path[-1]
        vol = r.uniform(0.6, 1.4) * 10000 * (1 + 8 * abs(path[-1] / path[0] - 1) * 100)
        out.append(Candle(t0 + timedelta(minutes=i), path[0], max(path), min(path), price, vol))
    return out


def run_day(cfg, bars: dict, broker=None, folder=None, mode="backtest", quiet=True, delay=0.0,
            judge=None):
    """Replay one day of 1-minute bars through the same engine used live."""
    eng = Engine(cfg, broker or PaperBroker(cfg), folder, mode, quiet)
    eng.judge = judge
    times = sorted({c.start for cs in bars.values() for c in cs})
    index = {s: {c.start: c for c in cs} for s, cs in bars.items()}
    eng.day, eng.clock = times[0].date(), times[0]
    for ts in times:
        eng.clock = ts
        for sym, idx in index.items():
            c = idx.get(ts)
            if not c:
                continue
            p = eng.pos.get(sym)
            # Order inside a minute is unknown: assume the bad extreme comes first.
            mid = (c.high, c.low) if p and p.side == "SELL" else (c.low, c.high)
            for i, px in enumerate((c.open, *mid, c.close)):
                eng.broker.intrabar = i > 0
                eng.data[sym].add(ts, px, c.volume if i == 3 else 0)
                if sym in eng.pos:
                    eng.manage(sym, px)
        eng.broker.intrabar = False
        eng.step(ts + timedelta(minutes=1))
        if delay:
            time.sleep(delay)
    if eng.pos:     # data ended early
        eng.exit_all("end of data")
    return eng


def load_csvs(folder: Path, symbols) -> dict:
    """{day: {symbol: [Candle]}} from data/SYMBOL.csv with date,open,high,low,close,volume."""
    days: dict = {}
    for s in symbols:
        f = folder / f"{s}.csv"
        if not f.exists():
            log.warning("no data for %s", s)
            continue
        with f.open() as fh:
            for r in csv.DictReader(fh):
                ts = datetime.fromisoformat(r["date"])
                if ts.tzinfo:
                    ts = ts.astimezone(IST).replace(tzinfo=None)
                if OPEN <= ts.time() < CLOSE:
                    c = Candle(ts, *(float(r[k]) for k in ("open", "high", "low", "close", "volume")))
                    days.setdefault(ts.date(), {}).setdefault(s, []).append(c)
    return dict(sorted(days.items()))


def report(trades: list, day_pnls: list, capital: float):
    trips: dict = {}
    for t in trades:
        k = (t["date"], t["symbol"])
        trips[k] = trips.get(k, 0) + t["net"]
    nets = list(trips.values())
    wins, losses = [n for n in nets if n > 0], [n for n in nets if n <= 0]
    eq = peak = dd = 0.0
    for d in day_pnls:
        eq += d
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    pf = f"{sum(wins) / -sum(losses):.2f}" if losses and sum(losses) else "n/a"
    print(f"\nDays {len(day_pnls)} | trades {len(nets)} | "
          f"wins {len(wins) / len(nets) * 100 if nets else 0:.0f}% | profit factor {pf}")
    print(f"Net P&L ₹{sum(nets):,.0f} ({sum(nets) / capital * 100:+.2f}% of capital) after "
          f"₹{sum(t['charges'] for t in trades):,.0f} charges | max drawdown ₹{dd:,.0f}")


def cmd_demo(cfg, args):
    print("DEMO: made-up prices with trends built in, so it often shows a profit.\n"
          "The result says nothing about real returns.\n")
    seed = args.seed if args.seed is not None else random.randrange(10**6)
    day = now_ist().date()
    bars = {s: synthetic_day(day, seed * 100 + i, 400 + 350 * i)
            for i, s in enumerate(cfg.symbols)}
    eng = run_day(cfg, bars, mode="demo", quiet=False, delay=args.delay)
    report(eng.trades, [eng.realised], cfg.capital)


def cmd_backtest(cfg, args):
    days = load_csvs(HERE / "data", cfg.symbols)
    if not days:
        raise SystemExit("No CSV files in ./data. Run: python intraday_bot.py fetch --days 60")
    log.setLevel(logging.ERROR)
    trades, pnls = [], []
    for bars in days.values():
        e = run_day(cfg, bars)
        trades += e.trades
        pnls.append(e.realised)
    report(trades, pnls, cfg.capital)
    if trades:
        with (HERE / "backtest_trades.csv").open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(trades[0]))
            w.writeheader()
            w.writerows(trades)
        print("Every trade is in backtest_trades.csv")
    print("This is the plain rules without AI. For the AI's test on unseen days, run: learn")


# ───────────────────────────── broker session ─────────────────────────────
TOKEN_FILE = HERE / ".broker_token.json"
STOP_FILE = HERE / "STOP"


def session_day() -> str:
    return str((now_ist() - timedelta(hours=3.5)).date())   # Upstox logins end at 3:30 AM


def env(name: str) -> str:
    v = os.getenv(name, "").strip()
    if not v:
        raise SystemExit(f"Set {name} first. See README.md.")
    return v


def logged_in(cfg) -> bool:
    try:
        t = json.loads(TOKEN_FILE.read_text())
        return t["day"] == session_day() and t["broker"] == cfg.broker
    except (OSError, ValueError, KeyError):
        return False


def broker_client(cfg, trading=True):
    """trading=False needs prices only, so Upstox's one-year read-only token is enough."""
    readonly = os.getenv("UPSTOX_ANALYTICS_TOKEN", "").strip()
    if cfg.broker == "upstox" and not trading and readonly:
        from upstox_api import Upstox
        return Upstox(readonly)
    if not logged_in(cfg):
        raise SystemExit("Not logged in today. Run: python intraday_bot.py login")
    token = json.loads(TOKEN_FILE.read_text())["token"]
    if cfg.broker == "upstox":
        from upstox_api import Upstox
        return Upstox(token, os.getenv("UPSTOX_ALGO_NAME", "").strip())
    k = kite_app()
    k.set_access_token(token)
    return k


def kite_app():
    try:
        from kiteconnect import KiteConnect
    except ImportError:
        raise SystemExit("Run first: pip install kiteconnect")
    return KiteConnect(api_key=env("KITE_API_KEY"), timeout=10)


def login_link(cfg) -> str:
    if cfg.broker == "upstox":
        from upstox_api import login_url
        return login_url(env("UPSTOX_API_KEY"), env("UPSTOX_REDIRECT_URL"))
    return kite_app().login_url()


def finish_login(cfg, pasted: str):
    """Takes the address the broker redirected to, and saves today's session."""
    q = urllib.parse.parse_qs(urllib.parse.urlparse(pasted.strip()).query)
    if cfg.broker == "upstox":
        from upstox_api import exchange_code
        token = exchange_code(q.get("code", [pasted.strip()])[0], env("UPSTOX_API_KEY"),
                              env("UPSTOX_API_SECRET"), env("UPSTOX_REDIRECT_URL"))
    else:
        token = kite_app().generate_session(q.get("request_token", [pasted.strip()])[0],
                                            api_secret=env("KITE_API_SECRET"))["access_token"]
    TOKEN_FILE.unlink(missing_ok=True)
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"day": session_day(), "broker": cfg.broker, "token": token}, fh)


def cmd_login(cfg, args):
    print("1. Open this link and log in:\n  ", login_link(cfg))
    finish_login(cfg, input("2. Paste the full address you were sent to: "))
    print("Logged in for today.")


def cmd_check(cfg, args):
    trading = logged_in(cfg)
    k = broker_client(cfg, trading)
    want = list(dict.fromkeys(list(cfg.invest_weights) + cfg.symbols))
    ins = instruments(k, want)
    print("Stocks found:", ", ".join(f"{s} (tick {float(i['tick_size'])})" for s, i in ins.items()))
    for name, q in k.ltp([f"NSE:{s}" for s in want]).items():
        print(f"  {name}: {q['last_price']}")
    if trading:
        print(f"Orders today: {len(k.orders() or [])} | "
              f"open positions: {sum(1 for p in k.positions()['net'] if p['quantity'])}")
        print("Login works. Your static IP is only tested when the first real order is sent.")
    else:
        print("Prices work with the read-only token. Log in as well to test account access.")


def instruments(k, symbols) -> dict:
    found = {i["tradingsymbol"]: i for i in k.instruments("NSE") if i["tradingsymbol"] in symbols}
    missing = set(symbols) - set(found)
    if missing:
        raise SystemExit("Not found on NSE: " + ", ".join(sorted(missing)))
    return found


def fetch(cfg, days: int):
    """Download 1-minute history, adding only what is missing."""
    k = broker_client(cfg, trading=False)
    folder = HERE / "data"
    folder.mkdir(exist_ok=True)
    want = list(dict.fromkeys(cfg.symbols + cfg.learn_symbols))
    ins = {i["tradingsymbol"]: i for i in k.instruments("NSE") if i["tradingsymbol"] in want}
    end = datetime.combine(now_ist().date(), dtime(0)) - timedelta(minutes=1)   # full days only
    for s in want:
        if s not in ins:
            log.warning("%s is not on NSE any more, skipped", s)
            continue
        f, old = folder / f"{s}.csv", []
        start = end - timedelta(days=days)
        if f.exists():
            with f.open() as fh:
                old = list(csv.reader(fh))[1:]
            if old and datetime.fromisoformat(old[0][0]).replace(tzinfo=None) <= start + timedelta(days=10):
                start = datetime.fromisoformat(old[-1][0]).replace(tzinfo=None)
        seen = {r[0]: r for r in old}
        try:
            while start < end:
                stop = min(start + timedelta(days=27), end)
                for r in k.historical_data(ins[s]["instrument_token"], start, stop, "minute"):
                    d = r["date"].isoformat()
                    seen[d] = [d, r["open"], r["high"], r["low"], r["close"], r["volume"]]
                start = stop + timedelta(minutes=1)
                time.sleep(0.4)
        except Exception as e:
            log.warning("%s: download failed (%s), skipped", s, e)
            continue
        tmp = f.with_suffix(".tmp")
        with tmp.open("w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["date", "open", "high", "low", "close", "volume"])
            w.writerows(seen[d] for d in sorted(seen))
        os.replace(tmp, f)
        print(f"{s}: {len(seen)} candles")


def cmd_fetch(cfg, args):
    fetch(cfg, args.days)


# ───────────────────────────── AI ─────────────────────────────
MODEL_FILE = HERE / "ai_model.json"


def collect_lessons(cfg, days: dict) -> list:
    """Replay every past breakout through the real engine and note how it ended."""
    lessons = []
    for day, bars in days.items():
        for sym, cs in bars.items():
            found = []

            def judge(sig, candles):
                risk = min(cfg.capital * cfg.risk_per_trade_pct / 100 / sig.stop_distance,
                           cfg.capital * cfg.max_position_pct / 100 / sig.price)
                found.append((learner.features(candles, sig.side), int(risk) * sig.stop_distance))
                return True, ""
            eng = run_day(replace(cfg, symbols=[sym]), {sym: cs}, judge=judge)
            if found and eng.entries and found[-1][1] > 0:
                lessons.append(dict(day=str(day), symbol=sym, x=found[-1][0],
                                    r=eng.realised / found[-1][1]))
    return lessons


def cmd_learn(cfg, args=None, download=True):
    if download:
        fetch(cfg, cfg.learn_days)
    level = log.level
    log.setLevel(logging.ERROR)
    try:
        print("Studying past breakouts. This can take several minutes.")
        days = load_csvs(HERE / "data", list(dict.fromkeys(cfg.symbols + cfg.learn_symbols)))
        since = now_ist().date() - timedelta(days=cfg.learn_days)
        res = learner.learn(collect_lessons(cfg, {d: b for d, b in days.items() if d >= since}))
    finally:
        log.setLevel(level)
    res["trained"] = str(now_ist().date())
    res["rules_used"] = rules_id(cfg)
    tmp = MODEL_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(res))
    os.replace(tmp, MODEL_FILE)
    notify(learner.summary(res))


def rules_id(cfg) -> str:
    """The model only fits the trading rules it was trained with."""
    skip = {"symbols", "learn_symbols", "learn_days", "ai", "max_open_positions",
            "max_trades_per_day", "max_daily_loss_pct", "invest_budget", "invest_weights",
            "momentum", "momentum_budget", "momentum_small", "ai_target_pct", "ai_max_fall", "direct", "direct_stop_pct", "direct_target_pct", "options_ai", "options_stop_points", "options_max_fall", "options_brokerage", "invest_band", "entry_timeout_s", "stale_data_s", "broker"}
    return json.dumps({k: v for k, v in asdict(cfg).items() if k not in skip}, sort_keys=True)


def load_ai(cfg):
    """(model or None, passed its test?, one-line explanation)"""
    if cfg.ai == "off":
        return None, False, "AI is off"
    try:
        res = json.loads(MODEL_FILE.read_text())
        age = (now_ist().date() - date.fromisoformat(res["trained"])).days
    except (OSError, ValueError, KeyError):
        return None, False, "AI has not been trained yet (run: learn)"
    if "model" not in res:
        return None, False, "AI not ready: " + res["why"]
    if res["rules_used"] != rules_id(cfg):
        return None, False, "settings changed since the AI was trained (run: learn)"
    if age > 30:
        return res["model"], False, f"AI training is {age} days old (run: learn)"
    if not res["approved"]:
        return res["model"], False, f"AI did not pass its test: {res['why']}"
    return res["model"], True, "AI passed its test and is choosing the trades"


def model_age(cfg) -> int:
    try:
        res = json.loads(MODEL_FILE.read_text())
        if res["rules_used"] == rules_id(cfg):
            return (now_ist().date() - date.fromisoformat(res["trained"])).days
    except (OSError, ValueError, KeyError):
        pass
    return 999


def ai_judge(model, passed: bool):
    def judge(sig, candles):
        r = learner.score(model, learner.features(candles, sig.side))
        if not passed:
            return True, f"AI expects {r:+.2f}R (watching only)"
        return r > 0, f"AI expects {r:+.2f}R, " + ("taking it" if r > 0 else "skipped")
    return judge


# ───────────────────────────── realtime ─────────────────────────────
def backfill(k, ins, eng, now):
    """If started after 09:15, load today's finished candles."""
    if now.time() <= OPEN:
        return
    for s, i in ins.items():
        d = eng.data[s]
        rows = k.historical_data(i["instrument_token"], datetime.combine(now.date(), OPEN), now,
                                 f"{eng.cfg.candle_minutes}minute")
        for r in rows:
            ts = r["date"].astimezone(IST).replace(tzinfo=None)
            if ts + timedelta(minutes=eng.cfg.candle_minutes) <= now:
                d.candles.append(Candle(ts, r["open"], r["high"], r["low"], r["close"], r["volume"]))
                d.last_price = r["close"]
        eng.seen[s] = len(d.candles)    # never act on old signals
        time.sleep(0.4)


def start_feed(cfg, k, tokens, on_ticks):
    if cfg.broker == "upstox":
        from upstox_api import PollFeed
        feed = PollFeed(k, tokens, on_ticks)
        feed.start()
        return feed
    from kiteconnect import KiteTicker
    ws = KiteTicker(k.api_key, k.access_token)

    def on_connect(w, _):
        w.subscribe(list(tokens))
        w.set_mode(w.MODE_FULL, list(tokens))
        log.info("Live prices connected")

    ws.on_connect = on_connect
    ws.on_ticks = lambda w, ticks: on_ticks(ticks)
    ws.on_error = lambda w, code, why: log.warning("Price feed: %s %s", code, why)
    ws.connect(threaded=True)
    return ws


def has_open_state() -> bool:
    try:
        return bool(json.loads((HERE / "state_live.json").read_text())["positions"])
    except (OSError, ValueError, KeyError):
        return False


CURRENT: dict = {}      # the running engine, for /status


def cmd_realtime(cfg, args, live: bool, confirmed=False):
    k = broker_client(cfg, trading=live)
    stop_file = STOP_FILE
    if stop_file.exists():
        raise SystemExit("A STOP file is present. Delete it to trade.")
    lock = HERE / f".running_{'live' if live else 'paper'}"
    lock_fh = lock.open("w")
    try:        # two copies on one account would double every order
        import fcntl
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except ImportError:     # Windows
        import msvcrt
        try:
            msvcrt.locking(lock_fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise SystemExit("The bot is already running.")
    except OSError:
        raise SystemExit("The bot is already running.")
    now = now_ist()
    if now.time() >= hhmm(cfg.square_off):
        raise SystemExit("Too late: past today's square-off time.")
    brain = second = None
    if cfg.strategy == "ai":
        if live:
            raise SystemExit("The combined AI is for paper trading only. It has not proved itself "
                             "on enough new trades. Set BOT_MODE=paper.")
        from brain import Brain
        brain = Brain(HERE / "brain_model.json")
        found = {i["tradingsymbol"] for i in k.instruments("NSE")}
        cfg = replace(cfg, symbols=[s for s in brain.symbols if s in found])
    ins = instruments(k, cfg.symbols)
    model, passed, about = load_ai(cfg) if not brain else (None, False, "Combined AI, paper only")
    if live and cfg.ai == "auto" and not passed and not has_open_state():
        raise SystemExit(f"{about}. Live trading waits until the AI passes. "
                         'To trade the plain rules anyway, set "ai": "off" in config.json.')
    if live:
        worst = cfg.capital * cfg.max_daily_loss_pct / 100
        print(f"\nLIVE: real orders on {', '.join(cfg.symbols)}\n"
              f"Capital ₹{cfg.capital:,.0f}. New trades stop and positions close near a "
              f"₹{worst:,.0f} loss.\nA gap or a halted stock can lose more than that.")
        if not confirmed and input("Type LIVE to start: ").strip() != "LIVE":
            raise SystemExit("Cancelled.")
        broker = LiveBroker(k, cfg, {s: float(i["tick_size"]) or 0.05 for s, i in ins.items()})
    else:
        broker = PaperBroker(cfg)
    eng = Engine(cfg, broker, HERE, "live" if live else "paper")
    eng.clock, eng.grace = now, 2
    if model:
        eng.judge = ai_judge(model, passed)
    if brain:
        brain.load_history(k, {s: i["instrument_token"] for s, i in ins.items()}, now.date(), IST)
        if len(brain.days) < 22:
            raise RuntimeError(f"only {len(brain.days)} past days of prices could be loaded")
        if brain.age_days(now.date()) > 365:
            notify("The AI learned more than a year ago. It should be trained again.", logging.WARNING)
        eng.brain = brain
        protect_capital(eng)
        second = direct_engine(cfg, eng) if cfg.direct else None
        now = eng.clock = now_ist()     # loading takes about half a minute
    eng.restore(now.date())
    if second:
        second.restore(now.date())
    if live and cfg.ai == "auto" and not passed:    # still look after open positions
        eng.halt(about)
    backfill(k, ins, eng, now)

    q: queue.Queue = queue.Queue()
    tokens = {i["instrument_token"]: s for s, i in ins.items()}
    rec = None
    if cfg.record and cfg.broker == "upstox":
        from recorder import Recorder
        rec = k.recorder = Recorder(HERE / "recordings", IST)
        from collector import Collector
        extra = Collector(k, tokens, HERE / "recordings", IST)
        extra.start()
    ws = start_feed(cfg, k, tokens, q.put)
    CURRENT.update(engine=eng, second=second)
    engines = [eng] + ([second] if second else [])
    began = time.monotonic()

    volume: dict = {}
    heard = {s: 0.0 for s in cfg.symbols}
    errors, last_status, last_rest = 0, 0.0, 0.0
    notify(f"[{eng.mode}] Bot started on {', '.join(cfg.symbols)}. {about}.")
    try:
        while True:
            try:
                now = eng.clock = now_ist()
                fresh, batch = set(), []
                try:
                    batch.append(q.get(timeout=0.5))
                    while True:
                        batch.append(q.get_nowait())
                except queue.Empty:
                    pass
                for t in (t for b in batch for t in b):
                    sym, ts = tokens.get(t["instrument_token"]), t.get("exchange_timestamp")
                    if not sym or not ts:
                        continue
                    ts = ts.astimezone(IST).replace(tzinfo=None)
                    if ts.date() != now.date() or not OPEN <= ts.time() < CLOSE:
                        continue    # pre-open, or an old snapshot on a holiday
                    v = t.get("volume_traded") or 0
                    eng.data[sym].add(ts, t["last_price"], max(0, v - volume.get(sym, v)))
                    volume[sym], heard[sym] = v, time.monotonic()
                    fresh.add(sym)
                # Feed silent while holding a position: ask for the price directly.
                stale = [s for s in {s for e in engines for s in e.pos} if time.monotonic() - heard[s] > cfg.stale_data_s]
                if stale and time.monotonic() - last_rest > 3:
                    last_rest = time.monotonic()
                    for name, r in k.ltp([f"NSE:{s}" for s in stale]).items():
                        s = name.split(":", 1)[1]
                        eng.data[s].last_price = r["last_price"]
                        fresh.add(s)
                for s in fresh:
                    if s in eng.pos:
                        eng.manage(s, eng.data[s].last_price)
                eng.step(now)
                if second:
                    run_second(second, now, fresh)
                if (not eng.halted and not eng.pos and not any(heard.values())
                        and now.time() >= dtime(9, 45) and time.monotonic() - began > 600):
                    eng.halt("no live prices, so the market is probably closed today")
                if stop_file.exists():
                    eng.halt("STOP file")
                    eng.exit_all("manual stop")
                if second and eng.halted and eng.halted != "daily loss limit" and not second.halted:
                    second.halt(eng.halted)     # square-off, STOP file, closed market, repeated errors
                    second.exit_all(eng.halted)
                if eng.halted and not eng.pos and not eng.stopped and not (
                        second and (second.pos or not second.halted)):
                    break
                if eng.halted and all(p.frozen for p in eng.pos.values()) \
                        and now.time() >= CLOSE:
                    break
                if time.monotonic() - last_status > 60:
                    last_status = time.monotonic()
                    log.info("open %s | day ₹%+.0f", list(eng.pos) or "none", eng.day_pnl())
                errors = 0
            except KeyboardInterrupt:
                raise
            except Exception as e:
                errors += 1
                log.exception("loop error")
                if errors == 5:
                    notify(f"Repeated errors ({e}). Closing positions.", logging.CRITICAL)
                    eng.halt("repeated errors")
                    eng.exit_all("repeated errors")
                time.sleep(min(errors, 5))
    except KeyboardInterrupt:
        for e in engines:
            e.halt("Ctrl+C")
            e.exit_all("manual stop")
    try:
        ws.close()
    except Exception:
        pass
    CURRENT.pop("engine", None)
    CURRENT.pop("second", None)
    if rec:
        k.recorder = None       # nothing more is added while the last block is written
        extra.close()
        notify(f"[{eng.mode}] {rec.summary()}\n{extra.summary()}")
    if brain and not eng.entries and brain.best[1] and brain.m["threshold"] < 1e9:
        notify(f"[{eng.mode}] No AI trade today. Strongest was {brain.best[1]} at "
               f"{abs(brain.best[0]):.1f}, and it needs {brain.m['threshold']:.1f}.")
    left = f" STILL OPEN, CHECK YOUR BROKER APP: {', '.join(eng.pos)}" if eng.pos else ""
    notify(f"[{eng.mode}] Finished ({eng.halted}). Day net ₹{eng.realised:+.0f} "
           f"in {eng.entries} trades.{left}", logging.CRITICAL if left else logging.INFO)
    if second:
        notify(f"[{second.mode}] Day net \u20b9{second.realised:+.0f} in {second.entries} trades."
               + ("" if second.entries else f" Strongest was {second.brain.best[1] or 'nothing'} at "
                  f"{abs(second.brain.best[0]):.2f}, and it needs {second.brain.m['threshold']:.2f}."))


# ───────────────────────────── server mode ─────────────────────────────
DIRECT = "paper-direct"      # name in messages and files of the second paper account


def protect_capital(eng):
    """No new trades once the recorded trades have fallen too far from their best total."""
    lost, limit = worst_fall(trades_file(HERE, eng.mode, eng.cfg)), eng.cfg.ai_max_fall
    if lost >= limit:
        eng.brain.m["threshold"] = float("inf")     # keeps recording prices, takes no trades
        notify(f"[{eng.mode}] Capital protection: down \u20b9{lost:,.0f} from the best point. "
               f"The limit is \u20b9{limit:,.0f}, so it takes no more trades. "
               "Prices are still being recorded.", logging.WARNING)


def direct_engine(cfg, first):
    """A second paper account on the same prices, trading fixed statistics instead of the AI."""
    from direct import Direct
    c = replace(cfg, ai_stop_pct=cfg.direct_stop_pct, ai_target_pct=cfg.direct_target_pct)
    e = Engine(c, PaperBroker(c), HERE, DIRECT)
    e.data, e.clock, e.grace = first.data, first.clock, first.grace      # one set of prices
    e.brain = Direct(HERE / "direct_stats.json", first.brain)
    if e.brain.age_days(first.clock.date()) > 365:
        notify("The normal sizes in direct_stats.json are over a year old.", logging.WARNING)
    protect_capital(e)
    return e


def run_second(e, now, fresh):
    """An error here must never disturb the first strategy."""
    try:
        for s in fresh:
            if s in e.pos:
                e.manage(s, e.data[s].last_price)
        e.step(now)
    except Exception:
        log.exception("direct statistics: error")


def worst_fall(file: Path) -> float:
    """Biggest drop, in rupees, from the best total so far. Counts all recorded trades."""
    total = best = fall = 0.0
    if file.exists():
        with file.open() as fh:
            for r in csv.DictReader(fh):
                total += float(r["net"])
                best = max(best, total)
                fall = max(fall, best - total)
    return fall


def weekly_report(cfg, mode: str, today: date) -> str:
    """This week's and the running result, in plain rupees."""
    f = trades_file(HERE, mode, cfg)
    rows = []
    if f.exists():
        with f.open() as fh:
            rows = list(csv.DictReader(fh))
    # the main result uses the costs in config.json; the other shows the alternative
    other, label = ((replace(cfg, brokerage_pct=0.1), "with Upstox brokerage")
                    if cfg.brokerage_pct == 0 else
                    (replace(cfg, brokerage_pct=0.0), "with zero brokerage"))
    monday = today - timedelta(days=today.weekday())

    def total(rs, name):
        if not rs:
            return f"{name}: no trades"
        net, fees = sum(float(r["net"]) for r in rs), sum(float(r["charges"]) for r in rs)
        zero = sum(charges(other, r["side"], int(r["qty"]), float(r["entry"]))
                   + charges(other, opposite(r["side"]), int(r["qty"]), float(r["exit"])) for r in rs)
        rupees = lambda v: f"{'+' if v >= 0 else '-'}\u20b9{abs(v):,.0f}"
        won = sum(float(r["net"]) > 0 for r in rs)
        return (f"{name}: {len(rs)} trades, {won} won\n  Before fees {rupees(net + fees)}, "
                f"fees \u20b9{fees:,.0f}\n  Result {rupees(net)}  ({label} "
                f"{rupees(net + fees - zero)})")
    week = [r for r in rows if monday <= date.fromisoformat(r["date"]) <= today]
    days = ""
    for r in week:
        a, z = ("bought", "sold") if r["side"] == "BUY" else ("sold", "bought")
        net = float(r["net"])
        days += (f"  {date.fromisoformat(r['date']):%a %d %b} {r['symbol']}: {a} {float(r['entry']):.2f}, "
                 f"{z} {float(r['exit']):.2f}, {r['qty']} shares: {'+' if net >= 0 else '-'}\u20b9{abs(net):,.0f}\n")
    title = {DIRECT: "Direct statistics", "paper": "Intraday AI" if cfg.strategy == "ai" else ""}.get(mode, "")
    return (f"[{mode}] {title + ': ' if title else ''}Weekly report, {today:%d %b %Y}\n{total(week, 'This week')}\n{days}"
            f"{total(rows, 'Since the start')}\n"
            + ("Pretend money. " if mode != "live" else "")
            + (f"{len(rows)} of 50 trades needed for a fair verdict." if len(rows) < 50
               else "50 trades reached: time to judge it."))


def strong_stocks(cfg) -> list:
    if cfg.broker != "upstox" or not (cfg.momentum or cfg.momentum_small):
        return []
    from momentum import Momentum
    return [Momentum(HERE, cfg.momentum_budget, notify, IST, kind)
            for kind, on in (("big", cfg.momentum), ("small", cfg.momentum_small)) if on]


def options_plan(cfg):
    from options_ai import OptionsAI
    return OptionsAI(HERE, HERE / "options_model.json", notify, IST,
                     cfg.options_stop_points, cfg.options_max_fall, cfg.options_brokerage)


def options_loop(cfg):
    """Nifty CE/PE on paper, in its own thread. A failure here never touches the other strategies."""
    plan = api = None
    warned = None
    while True:
        now, wait = now_ist(), 20
        try:
            stopped = STOP_FILE.exists()
            if now.weekday() < 5 and dtime(9, 50) <= now.time() < dtime(15, 15):
                plan = plan or options_plan(cfg)
                api = api or broker_client(cfg, trading=False)
                wait = 5 if plan.pos else 10
                if plan.pos:
                    plan.watch(api, now, stopped)
                if not stopped and plan.due(now) is not None and not plan.decide(api, now):
                    wait = 5
        except (Exception, SystemExit) as e:
            api, wait = None, 15
            log.warning("options AI: %s", e)
            if warned != now.date():
                warned = now.date()
                notify(f"[paper-options] Problem today: {e}. Trying again.", logging.WARNING)
        time.sleep(wait)


def full_report(cfg, mode: str, today: date) -> str:
    text = weekly_report(cfg, mode, today)
    if cfg.direct and cfg.strategy == "ai" and mode == "paper":
        text += "\n\n" + weekly_report(cfg, DIRECT, today)
    if cfg.options_ai and cfg.broker == "upstox" and mode == "paper":
        try:
            text += "\n\n" + options_plan(cfg).status()
        except Exception as e:
            text += f"\n\nOptions AI: {e}."
    try:
        plans = strong_stocks(cfg)
        api = broker_client(cfg, trading=False) if plans else None
        for m in plans:
            text += "\n\n" + m.status(api)
    except (Exception, SystemExit) as e:
        text += f"\n\nStrong stocks: prices are not available right now ({e})."
    return text


def momentum_loop(cfg):
    """Runs beside the intraday strategy. Checks once a month, on paper only."""
    tries, day, prices = 0, None, {}
    while True:
        now = now_ist()
        if day != now.date():
            tries, day = 0, now.date()
            prices.clear()
        if (tries < 3 and now.weekday() < 5 and dtime(10, 5) <= now.time() < dtime(14, 30)
                and not STOP_FILE.exists()):
            tries += 1
            try:
                plans = strong_stocks(cfg)
                due = [m for m in plans if m.due(day)]
                if due:
                    log.info("Strong stocks: monthly check started")
                    api = broker_client(cfg, trading=False)
                    held = {s for m in plans for s in m.s["held"]}
                    for m in due:
                        m.run(api, day, prices, held)
                    prices.clear()
                tries = 3
            except (Exception, SystemExit) as e:
                log.warning("strong stocks: %s", e)
                if tries == 3:
                    notify(f"[paper] Strong stocks: today's check failed ({e}). "
                           "Trying again on the next trading day.", logging.ERROR)
                time.sleep(600)
        time.sleep(30)


class Phone:
    """Telegram control. Listens only to your own chat; needs no open ports."""

    def __init__(self, cfg, mode):
        self.cfg, self.mode, self.offset, self.strategy = cfg, mode, 0, "intraday"
        self.token, self.chat = (os.getenv(k, "").strip() for k in ("TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID"))
        self.on = bool(self.token and self.chat)
        if not self.on and mode == "live":
            raise SystemExit("Real money needs Telegram, so you can stop the bot from your phone.")

    def call(self, method, **kw):
        with urllib.request.urlopen(f"https://api.telegram.org/bot{self.token}/{method}",
                                    urllib.parse.urlencode(kw).encode(), timeout=40) as r:
            return json.loads(r.read())["result"]

    def status(self) -> str:
        eng = CURRENT.get("engine")
        if self.strategy == "invest":
            return investor(self.cfg, self.mode).status() + (
                "\nStopped: send /start to allow orders." if STOP_FILE.exists() else "")
        if not eng:
            return f"{self.mode}: not trading right now." + (
                " Stopped: send /start to allow trading." if STOP_FILE.exists() else "")
        out = []
        for e in filter(None, (eng, CURRENT.get("second"))):
            out.append(f"{e.mode}: day \u20b9{e.day_pnl():+.0f}, {e.entries} trades")
            out += [f"{p.side} {p.qty} {p.symbol} @ {p.entry:.2f}, stop {p.stop:.2f}"
                    for p in list(e.pos.values())] or ["No open positions"]
            out += [f"No new entries: {e.halted}"] if e.halted else []
        return "\n".join(out)

    def handle(self, text: str, age: float) -> str:
        cmd = text.strip().split()[0].lower() if text.strip() else ""
        if cmd == "/stop":          # honoured however late it arrives
            STOP_FILE.touch()
            if self.strategy == "invest":
                CURRENT.pop("plan", None)
                return "Stopped. Your ETFs stay as they are. Send /start to allow orders again."
            return "Stopping. Closing any open positions. Send /start to allow trading again."
        if age > 600:
            return ""
        if cmd == "/start":
            STOP_FILE.unlink(missing_ok=True)
            return f"Trading allowed ({self.mode})."
        if cmd == "/status":
            return self.status()
        if cmd == "/yes":
            CURRENT["yes"] = time.time()
            return "Approved. Placing the orders." if CURRENT.get("plan") else "Nothing is waiting for approval."
        if cmd == "/week":
            return full_report(self.cfg, self.mode, now_ist().date())
        if cmd == "/login":
            return self.ask_login()
        if text.strip().startswith("http") and ("code=" in text or "request_token=" in text):
            try:
                finish_login(self.cfg, text)
                return "Logged in for today."
            except (Exception, SystemExit) as e:
                return f"Login failed: {e}\nSend /login for a new link."
        return "Commands: /status /week /yes /stop /start /login"

    def ask_login(self) -> str:
        return ("Open this, log in, then copy the full address of the page you land on "
                "(it may show an error, that is fine) and send it here:\n" + login_link(self.cfg))

    def poll(self, wait=25):
        for u in self.call("getUpdates", offset=self.offset, timeout=wait,
                           allowed_updates='["message"]'):
            self.offset = u["update_id"] + 1
            m = u.get("message") or {}
            if str((m.get("chat") or {}).get("id")) != self.chat:
                continue
            text = m.get("text") or ""
            reply = self.handle(text, time.time() - m.get("date", 0))
            if text.strip().startswith("http"):
                try:        # do not leave the login code in the chat
                    self.call("deleteMessage", chat_id=self.chat, message_id=m["message_id"])
                except Exception:
                    pass
            if reply:
                self.call("sendMessage", chat_id=self.chat, text=reply)

    def run(self):
        while True:
            try:
                self.poll()
            except Exception as e:      # never log the URL: it holds the token
                log.warning("Telegram unavailable (%s)", type(e).__name__)
                time.sleep(5)


def load_env(path: Path):
    """Read private settings from bot.env when run on a PC. Real variables win."""
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            k, eq, v = line.strip().partition("=")
            if eq and not k.startswith("#"):
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def keep_awake():
    """Ask Windows to stay on, screen included: many laptops sleep once the screen is off.
    Closing the lid or pressing the power button still puts it to sleep."""
    if os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001 | 0x00000002)


def slept(before: datetime, now: datetime) -> str:
    """A message when the clock jumped during market hours, or an empty text."""
    if now - before < timedelta(minutes=2) or now.weekday() > 4 \
            or before.date() == now.date() and (before.time() > dtime(15, 30) or now.time() < dtime(9, 0)):
        return ""
    return (f"The computer was asleep from {before:%H:%M} to {now:%H:%M}. Nothing was checked in that time, "
            "stop-losses included. Keep it plugged in with the lid open.")


def watch_sleep():
    last = now_ist()
    while True:
        time.sleep(20)
        now = now_ist()
        if text := slept(last, now):
            notify(text, logging.WARNING)
        last = now


# ───────────────────────────── Nifty + gold ─────────────────────────────
def investor(cfg, mode) -> invest.Investor:
    return invest.Investor(HERE, mode, cfg.invest_budget, cfg.invest_weights, cfg.invest_band, notify)


def invest_prices(cfg, k, today) -> dict:
    """Live prices, or {} if the market has not traded today."""
    out = {}
    for name, q in k.ltp([f"NSE:{s}" for s in cfg.invest_weights]).items():
        ts = q.get("exchange_timestamp")
        if ts and ts.astimezone(IST).date() != today:
            return {}
        out[name.split(":", 1)[1]] = float(q["last_price"])
    return out if set(out) == set(cfg.invest_weights) else {}


def invest_broker(cfg, k, ins, live):
    if not live:
        return PaperBroker(cfg)
    b = LiveBroker(k, cfg, {s: float(i["tick_size"]) or 0.05 for s, i in ins.items()})
    b.product = "CNC"
    return b


def invest_once(cfg, mode, approve) -> bool:
    """Check and, if needed, trade. True when finished for this month."""
    inv, today = investor(cfg, mode), now_ist().date()
    if inv.blocked():
        raise SystemExit(inv.blocked())
    if not inv.due(today):
        return True
    live = mode == "live"
    k = broker_client(cfg, trading=False)
    ins = instruments(k, list(cfg.invest_weights))
    price = invest_prices(cfg, k, today)
    if not price:
        return False        # holiday, or no trades yet
    orders = inv.proposal(price)
    if not orders:
        inv.finish(price, today)
        notify(f"[{mode}] Monthly check: nothing to change.\n" + inv.status(price))
        return True
    if live:
        if not approve(f"[live] REAL orders to approve:\n{inv.describe(orders, price)}"):
            return False
        k = broker_client(cfg, trading=True)
        ins = instruments(k, list(cfg.invest_weights))
        price = invest_prices(cfg, k, today)        # may have moved while waiting
        fresh = inv.proposal(price) if price else []
        same = {(a, s) for a, s, _ in orders} == {(a, s) for a, s, _ in fresh}
        if not same or any(q > 1.03 * q0 + 1 for (_, _, q), (_, _, q0) in zip(fresh, orders)):
            notify("[live] Prices moved too much since you approved. Nothing was ordered.")
            return False
        orders = fresh
    try:
        done = inv.trade(orders, price, invest_broker(cfg, k, ins, live), today, OrderFailed)
    except OrderUncertain:
        raise SystemExit("URGENT: " + inv.blocked())
    notify(inv.status(price) + ("" if done else "\nNot everything filled. Trying again next trading day."))
    return done


def cmd_invest(cfg, args):
    mode = os.getenv("BOT_MODE", "paper").strip()
    if STOP_FILE.exists():
        raise SystemExit("A STOP file is present. Delete it to allow orders.")
    now = now_ist()
    if now.weekday() > 4 or not dtime(9, 20) <= now.time() <= dtime(15, 20):
        raise SystemExit("The market is closed. Run this on a trading day, 9:20 to 15:20.\n"
                         + investor(cfg, mode).status())
    ask = lambda text: input(f"{text}\nType YES to place them: ").strip() == "YES"
    if not invest_once(cfg, mode, ask):
        print("Not finished. If the market is open, run this again later.")
    else:
        print(investor(cfg, mode).status())


def cmd_resolve(cfg, args):
    inv = investor(cfg, os.getenv("BOT_MODE", "paper").strip())
    inv.resolve(args.qty, args.price, now_ist().date())
    print("Recorded.\n" + inv.status())


def serve_invest(cfg, mode, phone):
    phone.strategy = "invest"
    tried = None

    def approve(text) -> bool:
        """Wait today for /yes, sent after this plan, and for a broker login."""
        CURRENT.pop("yes", None)
        CURRENT["plan"] = True
        notify(text + "\nSend /yes to place them, today before 15:00. /stop cancels."
               + ("" if logged_in(cfg) else "\nAlso needed: " + phone.ask_login()))
        try:
            while now_ist().time() < dtime(15, 0) and not STOP_FILE.exists():
                if CURRENT.get("yes") and logged_in(cfg):
                    return True
                time.sleep(2)
            return False
        finally:
            CURRENT.pop("plan", None)

    while True:
        now = now_ist()
        if (tried == now.date() or now.weekday() > 4 or STOP_FILE.exists()
                or not dtime(10, 0) <= now.time() < dtime(15, 0)):
            time.sleep(5)
            continue
        tried = now.date()
        try:
            invest_once(cfg, mode, approve)
        except (Exception, SystemExit) as e:
            notify(f"[{mode}] Monthly check failed: {e}", logging.ERROR)


def cmd_serve(cfg, args):
    keep_awake()
    mode = os.getenv("BOT_MODE", "paper").strip()
    if mode not in ("paper", "live"):
        raise SystemExit("BOT_MODE must be paper or live.")
    threading.Thread(target=watch_sleep, daemon=True).start()
    phone = Phone(cfg, mode)
    if phone.on:
        threading.Thread(target=phone.run, daemon=True).start()
    else:
        print("Telegram is not set up. Messages appear in this window and in bot.log.")
        if cfg.broker == "upstox" and not os.getenv("UPSTOX_ANALYTICS_TOKEN", "").strip():
            raise SystemExit("UPSTOX_ANALYTICS_TOKEN is empty in bot.env. The bot needs it for live prices.")
    strategy = os.getenv("BOT_STRATEGY", "intraday").strip()
    if strategy not in ("invest", "intraday"):
        raise SystemExit("BOT_STRATEGY must be invest or intraday.")
    notify(f"Server started: {strategy} strategy, {mode} mode.")
    if cfg.options_ai and cfg.broker == "upstox" and mode == "paper" and strategy == "intraday":
        threading.Thread(target=options_loop, args=(cfg,), daemon=True).start()
    if strong_stocks(cfg):
        threading.Thread(target=momentum_loop, args=(cfg,), daemon=True).start()
    if strategy == "invest":
        return serve_invest(cfg, mode, phone)
    needs_login = mode == "live" or cfg.broker != "upstox" \
        or not os.getenv("UPSTOX_ANALYTICS_TOKEN", "").strip()
    needs_token = not os.getenv("UPSTOX_ANALYTICS_TOKEN", "").strip()
    done = asked = studied = reported = None
    while True:
        now = now_ist()
        today = now.date()
        if (now.weekday() == 4 or not phone.on and now.weekday() < 5) \
                and now.time() >= dtime(15, 20) and reported != today:
            reported = today
            try:
                text = full_report(cfg, mode, today)
                for _ in range(6):          # the network needs a moment after waking up
                    if "not available right now" not in text:
                        break
                    time.sleep(20)
                    text = full_report(cfg, mode, today)
                notify(text)
            except Exception as e:
                log.warning("weekly report failed: %s", e)
        if cfg.strategy != "ai" and cfg.ai == "auto" and studied != today and (now.weekday() > 4 or now.time() >= dtime(16, 0)) \
                and (logged_in(cfg) or cfg.broker == "upstox" and not needs_token) and model_age(cfg) >= 7:
            studied = today
            try:
                cmd_learn(cfg)
            except (Exception, SystemExit) as e:
                notify(f"AI training failed: {e}", logging.ERROR)
        if (done == today or now.weekday() > 4 or STOP_FILE.exists()
                or not dtime(8, 30) <= now.time() < hhmm(cfg.square_off)):
            time.sleep(5)
            continue
        if needs_login and not logged_in(cfg):
            slot = (today, now.time() >= dtime(9, 5))       # ask, then remind once
            if asked != slot:
                asked = slot
                notify(f"[{mode}] Good morning. " + phone.ask_login())
            time.sleep(3)
            continue
        if now.time() < dtime(9, 0):
            time.sleep(5)
            continue
        try:
            cmd_realtime(cfg, args, mode == "live", confirmed=True)
            done = None if STOP_FILE.exists() else today
        except SystemExit as e:
            done = today
            notify(f"[{mode}] Not trading today: {e}", logging.ERROR)
        except Exception as e:      # e.g. network down at start: try again
            log.exception("start failed")
            notify(f"[{mode}] Could not start ({e}). Trying again in a minute.", logging.ERROR)
            time.sleep(60)


def main():
    for out in (sys.stdout, sys.stderr):    # Windows consoles may not know the rupee sign
        if hasattr(out, "reconfigure"):
            out.reconfigure(encoding="utf-8", errors="replace")
    load_env(HERE / "bot.env")
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["demo", "login", "fetch", "backtest", "paper", "live",
                                        "check", "serve", "learn", "invest", "resolve"])
    ap.add_argument("--qty", type=int, default=0, help="resolve: units that really traded")
    ap.add_argument("--price", type=float, default=0, help="resolve: their average price")
    ap.add_argument("--days", type=int, default=60, help="fetch: days of history")
    ap.add_argument("--seed", type=int, help="demo: repeat the same random day")
    ap.add_argument("--delay", type=float, default=0.02, help="demo: seconds per market minute")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S", stream=sys.stdout)
    if args.command in ("paper", "live", "serve"):
        fh = logging.FileHandler(HERE / "bot.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logging.getLogger().addHandler(fh)
    cfg = Config.load(HERE / "config.json")
    if cfg.strategy == "ai" and args.command in ("demo", "backtest", "learn"):
        print("This command shows the simpler VWAP strategy, not the combined AI.")
        cfg = replace(cfg, strategy="vwap")
    if args.command in ("paper", "live"):
        cmd_realtime(cfg, args, args.command == "live")
    else:
        {"demo": cmd_demo, "login": cmd_login, "fetch": cmd_fetch,
         "backtest": cmd_backtest, "check": cmd_check, "learn": cmd_learn,
         "invest": cmd_invest, "resolve": cmd_resolve, "serve": cmd_serve}[args.command](cfg, args)


if __name__ == "__main__":
    main()
