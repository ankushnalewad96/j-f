"""Long-term strategy: hold a Nifty ETF and a gold ETF in fixed shares.

Checked once a month. Trades only if a holding has drifted more than `band`
away from its target, or if there is new money to invest. Keeps its own ledger,
so units you bought yourself are never touched."""
from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path


def cost(side: str, value: float) -> float:
    """Upstox delivery: Rs 20 + GST per order, STT, exchange fee, stamp duty, and the
    depository fee on a sale. Slightly too high for ETFs, on purpose."""
    return 23.6 + value * 0.00104 + (value * 0.00015 if side == "BUY" else 24)


def plan(cash: float, qty: dict, price: dict, weights: dict, band: float) -> list:
    """[(side, symbol, quantity)], sales first. Empty when nothing needs doing."""
    total = cash + sum(qty.get(s, 0) * price[s] for s in weights)
    if total <= 0:
        return []
    off = {s: w * total - qty.get(s, 0) * price[s] for s, w in weights.items()}
    if max(map(abs, off.values())) <= band * total:
        return []
    out = []
    for s, w in weights.items():
        want = int((w * total * 0.995 - 50) / price[s])     # keep a little for charges
        d = max(want, 0) - qty.get(s, 0)
        if d and abs(d) * price[s] >= max(1000, 0.01 * total):
            out.append(("BUY" if d > 0 else "SELL", s, abs(d)))
    return sorted(out, key=lambda o: o[0] == "BUY")


class Investor:
    def __init__(self, folder: Path, mode: str, budget: float, weights: dict, band: float, say):
        self.file = Path(folder) / f"invest_{mode}.json"
        self.mode, self.weights, self.band, self.say = mode, weights, band, say
        self.s = dict(cash=0.0, budget=0.0, qty={}, last={}, month="", pending=None, trades=[])
        if self.file.exists():
            self.s = json.loads(self.file.read_text())
        self.changed = budget != self.s["budget"]
        self.s["cash"] += budget - self.s["budget"]     # more or less money to manage
        self.s["budget"] = budget

    def save(self):
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.s, indent=1))
        os.replace(tmp, self.file)

    def due(self, today: date) -> bool:
        return self.changed or self.s["month"] != f"{today:%Y-%m}"

    def blocked(self) -> str:
        p = self.s["pending"]
        return "" if not p else (
            f"an earlier order is unclear: {p['side']} {p['qty']} {p['symbol']}. Look in your broker "
            "app how many units really traded and at what price, then run: "
            "python intraday_bot.py resolve --qty UNITS --price PRICE")

    def proposal(self, price: dict) -> list:
        for s, px in price.items():
            old = self.s["last"].get(s)
            if self.s["qty"].get(s) and old and not 0.6 < px / old < 1.7:
                raise RuntimeError(f"{s} went from {old} to {px}. That looks like a unit split. "
                                   f"Correct the units in {self.file.name} first.")
        return plan(self.s["cash"], self.s["qty"], price, self.weights, self.band)

    def describe(self, orders, price) -> str:
        return "\n".join(f"  {side} {q} {s} at about Rs {price[s]:.2f} = Rs {q * price[s]:,.0f}"
                         for side, s, q in orders)

    def _record(self, side, sym, qty, avg, day):
        if qty:
            v, sign = qty * avg, 1 if side == "BUY" else -1
            fee = cost(side, v)
            self.s["cash"] -= sign * v + fee
            self.s["qty"][sym] = self.s["qty"].get(sym, 0) + sign * qty
            self.s["trades"].append(dict(day=str(day), side=side, symbol=sym, qty=qty,
                                         price=round(avg, 2), charges=round(fee, 2)))
        self.s["pending"] = None
        self.save()

    def trade(self, orders, price, broker, today, refused=Exception):
        """`refused` is the error meaning an order definitely did not happen."""
        if self.blocked():
            raise RuntimeError(self.blocked())
        complete = True
        for side, sym, qty in orders:
            if side == "BUY":       # never spend more than the ledger holds
                qty = min(qty, int((self.s["cash"] - 60) / (price[sym] * 1.004)))
                if qty < 1:
                    complete = False
                    continue
            self.s["pending"] = dict(side=side, symbol=sym, qty=qty)
            self.save()             # so a crash here cannot lead to buying twice
            try:
                f = broker.execute(sym, side, qty, price[sym])
            except refused as e:
                self._record(side, sym, 0, 0, today)
                self.say(f"[{self.mode}] {side} {sym} was refused: {e}")
                complete = False
                continue
            self._record(side, sym, f.qty, f.avg, today)
            if f.qty:
                self.say(f"[{self.mode}] {side} {f.qty} {sym} @ {f.avg:.2f}")
            complete = complete and f.qty == qty
        self.finish(price, today, complete)
        return complete

    def finish(self, price, today, complete=True):
        self.s["last"] = dict(price)
        if complete:
            self.s["month"], self.changed = f"{today:%Y-%m}", False
        self.save()

    def resolve(self, qty: int, avg: float, today):
        p = self.s["pending"]
        if not p:
            raise SystemExit("Nothing is waiting to be resolved.")
        if not 0 <= qty <= p["qty"] or (qty and avg <= 0):
            raise SystemExit(f"Units must be 0 to {p['qty']}, with a price above 0.")
        self._record(p["side"], p["symbol"], qty, avg, today)

    def value(self, price) -> float:
        return self.s["cash"] + sum(q * price.get(s, self.s["last"].get(s, 0))
                                    for s, q in self.s["qty"].items())

    def status(self, price=None) -> str:
        price = price or self.s["last"]
        v, b = self.value(price), self.s["budget"]
        rows = [f"  {s}: {q} units, Rs {q * price.get(s, 0):,.0f}" for s, q in self.s["qty"].items() if q]
        return "\n".join([f"{self.mode} investment: Rs {v:,.0f} (put in Rs {b:,.0f}, {v - b:+,.0f})",
                          *rows, f"  cash: Rs {self.s['cash']:,.0f}"])
