"""Nifty CE/PE, bought intraday by an AI. PAPER ONLY, one lot of 65.

Every half hour from 10:00 to 13:30 the AI reads about 50 Nifty indicators, how much Nifty
has been moving, and the days left to expiry. It estimates what a CE and a PE would earn in
the next half hour. It buys one only if the estimate beats the costs, keeps it while it still
likes it, and otherwise sells or switches. A safety stop and 15:00 close whatever is left.

It learned from option prices CALCULATED out of Nifty's moves, because real past option
prices were not available. This paper test uses real buy and sell prices, and is there to
find out whether the idea survives them."""
from __future__ import annotations

import csv
import json
import logging
import math
import os
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path

log = logging.getLogger("bot")
NIFTY, LOT, SIDES = "NSE_INDEX|Nifty 50", 65, ("CE", "PE")
CANDLES, OPEN, CLOSE_AT = 69, dtime(9, 15), dtime(15, 0)
COLUMNS = ["date", "time", "symbol", "side", "qty", "entry", "exit", "charges", "net", "reason"]


def option_charges(buy: float, sell: float, qty=LOT, order=20.0) -> float:
    """Brokerage on two orders, tax on the sale, exchange fee, GST and stamp duty."""
    exchange = (buy + sell) * qty * 0.00035
    return 2 * order + sell * qty * 0.0015 + exchange + (2 * order + exchange) * 0.18 + buy * qty * 0.00003


class OptionsAI:
    def __init__(self, folder: Path, model: Path, say, ist, stop_points=20.0, max_fall=20000.0, order=0.0):
        try:
            import numpy as np
            import pandas  # noqa: F401
        except ImportError:
            raise RuntimeError("the options AI needs numpy and pandas")
        import features5
        self.np, self.f5, self.say, self.ist = np, features5, say, ist
        self.m = json.loads(Path(model).read_text())
        self.stop_points, self.max_fall, self.order = stop_points, max_fall, order
        self.state = Path(folder) / "state_paper-options.json"
        self.trades = Path(folder) / "trades_paper-options.csv"
        self.days, self.day, self.done = [], None, set()
        self.pos = None
        if self.state.exists():
            self.pos = json.loads(self.state.read_text()).get("pos")

    def save(self):
        tmp = self.state.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(pos=self.pos)))
        os.replace(tmp, self.state)

    # the AI --------------------------------------------------------------
    def _tree(self, nodes, x):
        i = 0
        while isinstance(nodes[i], list):
            feature, limit, missing_left, left, right = nodes[i]
            v = x[feature]
            i = left if (missing_left if v != v else v <= limit) else right
        return nodes[i]

    def estimate(self, x) -> tuple:
        """Rupees a CE and a PE are expected to earn in the next half hour, before costs."""
        return tuple(self.m[k]["start"] + sum(self._tree(t, x) for t in self.m[k]["trees"])
                     for k in ("call", "put"))

    def swing(self) -> float:
        """How much Nifty has been moving over the last 20 days, as a yearly rate."""
        np = self.np
        last = np.log([d[-1, 3] for d in self.days][-21:])
        return float(np.clip(np.std(np.diff(last), ddof=1) * 252 ** .5 * 1.15, .09, .6))

    def inputs(self, today, slot: int, days_left: int):
        np = self.np
        x = np.stack(self.days + [today])
        x = np.repeat(x[:, :, None, :], 4, 2)
        c = x[..., 3]
        for t in range(1, CANDLES):
            c[:, t] = np.where(np.isfinite(c[:, t]), c[:, t], c[:, t - 1])
        for i in range(3):
            x[..., i] = np.where(np.isfinite(x[..., i]), x[..., i], c)
        o, h, l, c, _ = self.f5.adjust(*(x[..., i] for i in range(4)))
        with np.errstate(all="ignore"):
            f = self.f5.build(o, h, l, c, np.ones_like(c), last_only=True)
        return [float(f[n][slot, 0]) for n in self.m["names"]] + [self.swing(), float(days_left)]

    # prices --------------------------------------------------------------
    def _candles(self, rows, before=None) -> dict:
        np, got = self.np, {}
        for r in rows:
            ts = r["date"].astimezone(self.ist).replace(tzinfo=None)
            i = int((ts - datetime.combine(ts.date(), OPEN)).total_seconds() // 300)
            if 0 <= i < CANDLES and (before is None or ts + timedelta(minutes=5) <= before):
                got.setdefault(ts.date(), np.full((CANDLES, 4), np.nan))[i] = (
                    r["open"], r["high"], r["low"], r["close"])
        return got

    def load(self, api, today: date):
        np, got = self.np, {}
        for a, b in ((69, 46), (45, 23), (22, 1)):
            for d, v in self._candles(api.historical_data(
                    NIFTY, datetime.combine(today - timedelta(days=a), OPEN),
                    datetime.combine(today - timedelta(days=b), CLOSE_AT), "5minute")).items():
                got[d] = v
        full = [v for d, v in sorted(got.items())
                if d < today and np.isfinite(v[:, 3]).sum() >= 66 and np.isfinite(v[-1, 3])]
        if len(full) < 30:
            raise RuntimeError(f"only {len(full)} past Nifty days could be loaded")
        self.days = full[-45:]

    def chain(self, api, today: date):
        """The nearest weekly contracts that do not expire today."""
        # In the last week of a month "current_week" can come back empty: ask for the month as well.
        found = []
        for which in ("current_week", "current_month", "next_week"):
            rows = api.option_chain(NIFTY, which)
            if rows and date.fromisoformat(str(rows[0]["expiry"])[:10]) > today:
                found.append(rows)
                if which == "current_week":
                    break
        if found:
            return min(found, key=lambda rows: str(rows[0]["expiry"]))
        raise RuntimeError("no Nifty option prices")

    @staticmethod
    def _prices(leg: dict) -> tuple:
        """(price to buy at, price to sell at). A missing side falls back to the last price."""
        m = leg.get("market_data") or {}
        last = float(m.get("ltp") or 0)
        return float(m.get("ask_price") or 0) or last, float(m.get("bid_price") or 0) or last

    def sell_price(self, api) -> float:
        p = self.pos
        for r in api.option_chain(NIFTY, p["expiry"]):
            leg = r["call_options" if p["side"] == "CE" else "put_options"]
            if leg.get("instrument_key") == p["key"]:
                return self._prices(leg)[1]
        return 0.0

    # trading -------------------------------------------------------------
    def total(self) -> tuple:
        """(number of trades, rupees, biggest fall from the best point)"""
        n, money, best, fall = 0, 0.0, 0.0, 0.0
        if self.trades.exists():
            with self.trades.open() as fh:
                for r in csv.DictReader(fh):
                    n, money = n + 1, money + float(r["net"])
                    best = max(best, money)
                    fall = max(fall, best - money)
        return n, money, fall

    def buy(self, rows, side: str, now: datetime, expected: float):
        spot = float(rows[0]["underlying_spot_price"])
        row = min(rows, key=lambda r: abs(float(r["strike_price"]) - spot))
        leg = row["call_options" if side == "CE" else "put_options"]
        price, sell = self._prices(leg)
        if price <= 0 or sell <= 0 or price - sell > max(2.0, price * .03):
            return log.info("Options AI: %s skipped, buy %.2f and sell %.2f are too far apart", side, price, sell)
        name = f"NIFTY {float(row['strike_price']):.0f} {side}"
        self.pos = dict(key=leg["instrument_key"], name=name, side=side, entry=price, last=sell,
                        expiry=str(row["expiry"])[:10], bought=now.isoformat(timespec="seconds"))
        self.save()
        self.say(f"[paper-options] BUY {LOT} {name} @ {price:.2f} (\u20b9{price * LOT:,.0f}). "
                 f"The AI expects about \u20b9{expected:,.0f} in half an hour. Safety stop {max(price - self.stop_points, .05):.2f}")

    def sell(self, price: float, now: datetime, reason: str):
        p, price = self.pos, max(price, 0.05)
        fees = option_charges(p["entry"], price, order=self.order)
        net = (price - p["entry"]) * LOT - fees
        fresh = not self.trades.exists()
        with self.trades.open("a", newline="") as fh:
            w = csv.writer(fh)
            if fresh:
                w.writerow(COLUMNS)
            w.writerow([p["bought"][:10], f"{now:%H:%M:%S}", p["name"], "BUY", LOT, round(p["entry"], 2),
                        round(price, 2), round(fees, 2), round(net, 2), reason])
        self.pos = None
        self.save()
        self.say(f"[paper-options] SELL {LOT} {p['name']} @ {price:.2f} ({reason}): "
                 f"{'+' if net >= 0 else '-'}\u20b9{abs(net):,.0f} after \u20b9{fees:,.0f} costs")

    def watch(self, api, now: datetime, stopped=False):
        """Safety stop, 15:00 and manual stop. Called every few seconds while holding."""
        p = self.pos
        if not p:
            return
        if p["bought"][:10] != str(now.date()):     # the bot was switched off while holding
            return self.sell(p["last"], now, "bot was off, last seen price")
        price = self.sell_price(api)
        if price > 0:
            p["last"] = price
        over = now.time() >= CLOSE_AT or stopped
        if price > 0 and price <= p["entry"] - self.stop_points:
            self.sell(price, now, "safety stop")
        elif over and (price > 0 or now.time() >= dtime(15, 10)):
            self.sell(p["last"], now, "manual stop" if stopped else "15:00")

    def due(self, now: datetime):
        """The decision candle that has just finished, or None."""
        for slot in self.f5.TIMES:
            end = datetime.combine(now.date(), OPEN) + timedelta(minutes=5 * (slot + 1))
            if (now.date(), slot) not in self.done and timedelta(seconds=4) <= now - end <= timedelta(seconds=120):
                return slot
        return None

    def decide(self, api, now: datetime) -> bool:
        """True when this half hour is settled; False if the newest candle is not there yet."""
        slot = self.due(now)
        if slot is None:
            return True
        if self.day != now.date():
            self.load(api, now.date())
            self.day = now.date()
        end = datetime.combine(now.date(), OPEN) + timedelta(minutes=5 * (slot + 1))
        rows = api.historical_data(NIFTY, datetime.combine(now.date(), OPEN), now, "5minute")
        today = self._candles(rows, before=end).get(now.date())
        if today is None or not math.isfinite(today[slot, 3]) or not math.isfinite(today[0, 3]):
            return False
        rows = self.chain(api, now.date())
        left = (date.fromisoformat(str(rows[0]["expiry"])[:10]) - now.date()).days
        ce_pe = dict(zip(SIDES, self.estimate(self.inputs(today, slot, left))))
        self.done.add((now.date(), slot))
        best = max(ce_pe, key=ce_pe.get)
        held, need = self.pos and self.pos["side"], self.m["need"]
        log.info("Options AI %s: CE %+.0f, PE %+.0f (needs %+.0f)", end.time(), ce_pe["CE"], ce_pe["PE"], need)
        if held:
            switch = best != held and ce_pe[best] > need
            if ce_pe[held] > 0 and not switch:
                return True
            price = self.sell_price(api)
            if price <= 0:
                return True                         # no buyer now; watch() keeps trying
            self.sell(price, now, "the AI switched" if switch else "the AI no longer likes it")
        if ce_pe[best] > need:
            if self.total()[2] >= self.max_fall:
                return True
            self.buy(rows, best, now, ce_pe[best])
        return True

    def status(self) -> str:
        n, money, fall = self.total()
        sign = lambda v: f"{'+' if v >= 0 else '-'}\u20b9{abs(v):,.0f}"
        out = [f"[paper-options] Nifty CE/PE by AI, 1 lot of {LOT}",
               f"  {n} trades, result {sign(money)} after costs, biggest fall \u20b9{fall:,.0f}",
               f"  Counted with \u20b9{self.order:.0f} brokerage an order"
               + ("" if self.order else f" (Kotak Neo API). At \u20b920 it would be {sign(money - 47.2 * n)}")]
        if self.trades.exists():
            with self.trades.open() as fh:
                for r in list(csv.DictReader(fh))[-10:]:
                    out.append(f"  {date.fromisoformat(r['date']):%a %d %b} {r['symbol']}: bought {float(r['entry']):.2f}, "
                               f"sold {float(r['exit']):.2f}: {sign(float(r['net']))}")
        if self.pos:
            out.append(f"  Holding {self.pos['name']}, bought at {self.pos['entry']:.2f}")
        if fall >= self.max_fall:
            out.append("  Capital protection: it fell too far and takes no more trades.")
        return "\n".join(out)
