"""Monthly strong-stocks strategies. PAPER ONLY.

Once a month each one looks at a group of NSE stocks and holds the 10 that have
risen most steadily over the last 6 and 12 months. A holding is sold only when it
drops out of the top 30. "big" uses the 200 most traded stocks; "small" uses places
251 to 500, where large funds have trouble fitting. Rules and tests: README.md."""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path

log = logging.getLogger("bot")
HOLD, KEEP, PREFILTER = 10, 30, 1000
# name in messages, file, size places from-to, price lost on every order
KINDS = {"big": ("Strong stocks", "momentum_paper.json", 0, 200, 0.0015),
         "small": ("Small strong stocks", "momentum_small_paper.json", 250, 500, 0.004)}
NIFTY = "NSE_INDEX|Nifty 50"


def fees(side: str, value: float) -> float:
    """Rs 20 + GST an order, STT, exchange fee, stamp duty, and the depository fee on a sale."""
    return 23.6 + value * (0.00118 if side == "BUY" else 0.00103) + (0 if side == "BUY" else 20)


def rank(close, turnover, low=0, high=200):
    """close, turnover: tables of days x stocks up to yesterday. Returns stock -> place, 1 is best."""
    import numpy as np
    raw = close.ffill(limit=5)
    ret = raw.pct_change(fill_method=None)
    odd = (ret > .25) | (ret < -.6)             # splits, bonuses and data errors
    ret = ret.mask(odd, 0).fillna(0)
    c = (1 + ret).cumprod().where(raw.notna())
    fine = (close.notna().iloc[-300:].sum() >= 250) & ~odd.iloc[-260:].any()
    size = turnover.iloc[-126:].median().where(turnover.iloc[-126:].notna().sum() >= 100)
    place = size.where(fine).rank(ascending=False)
    top = (place > low) & (place <= high)
    logs = np.log1p(ret).iloc[-252:]
    vol = logs.std() * 252 ** .5
    past = lambda n: c.iloc[-22] / c.iloc[-1 - n] - 1
    a, b = (past(252) / vol).where(top), (past(126) / vol).where(top)
    score = a.rank(pct=True) + b.rank(pct=True)
    return score.rank(ascending=False).dropna().sort_values()


class Momentum:
    def __init__(self, folder: Path, budget: float, say, ist, kind="big"):
        self.name, file, self.low, self.high, self.slip = KINDS[kind]
        self.file, self.say, self.ist = Path(folder) / file, say, ist
        self.s = dict(budget=budget, cash=budget, held={}, month="", started="", nifty=0.0, trades=[])
        if self.file.exists():
            self.s = json.loads(self.file.read_text(encoding="utf-8"))

    def save(self):
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.s, indent=1), encoding="utf-8")
        os.replace(tmp, self.file)

    def due(self, today: date) -> bool:
        return self.s["month"] != f"{today:%Y-%m}"

    # data ----------------------------------------------------------------
    def download(self, api, today: date, pause=0.25, also=()):
        """Daily prices of the most traded shares, up to yesterday."""
        import pandas as pd
        keys = {i["instrument_token"]: i["tradingsymbol"] for i in api.instruments("NSE")
                if i["instrument_token"].startswith("NSE_EQ|INE")}      # shares only, no ETFs
        size, all_keys = {}, list(keys)
        for i in range(0, len(all_keys), 500):
            for v in api.raw_quotes(all_keys[i:i + 500]).values():
                size[v.get("instrument_token")] = (v.get("volume") or 0) * (v.get("last_price") or 0)
        pick = sorted((k for k in size if k in keys and size[k] > 0), key=lambda k: -size[k])[:PREFILTER]
        pick += [api.keys[s] for s in {*self.s["held"], *also} if api.keys.get(s) and api.keys[s] not in pick]
        close, turnover, failed = {}, {}, 0
        for k in pick:
            try:
                rows = api.daily(k, today - timedelta(days=460), today - timedelta(days=1))
            except Exception as e:
                failed += 1
                if failed > PREFILTER // 10:
                    raise RuntimeError(f"too many price downloads failed ({e})")
                time.sleep(pause * 8)
                continue
            day = {r["date"].date(): r for r in rows if r["date"].date() < today and r["close"] > 0}
            close[keys[k]] = {d: r["close"] for d, r in day.items()}
            turnover[keys[k]] = {d: r["close"] * r["volume"] for d, r in day.items()}
            time.sleep(pause)
        c = pd.DataFrame(close).sort_index()
        c = c[c.notna().sum(axis=1) > c.shape[1] * .3]      # real trading days only
        if len(c) < 260 or c.shape[1] < 150:
            raise RuntimeError(f"not enough price history ({len(c)} days, {c.shape[1]} stocks)")
        if (today - c.index[-1]).days > 7:
            raise RuntimeError(f"the newest daily prices are from {c.index[-1]}")
        return c, pd.DataFrame(turnover).reindex(index=c.index, columns=c.columns)

    def live(self, api, symbols) -> dict:
        """symbol -> (price, can buy, can sell), using today's prices only."""
        out, today = {}, datetime.now(self.ist).date()
        ks = [api.keys[s] for s in symbols if s in api.keys]
        for v in (api.raw_quotes(ks).values() if ks else []):
            px, ms = float(v.get("last_price") or 0), int(v.get("last_trade_time") or 0)
            if px <= 0 or not ms or datetime.fromtimestamp(ms / 1000, self.ist).date() != today:
                continue
            hi, lo = float(v.get("upper_circuit_limit") or 0), float(v.get("lower_circuit_limit") or 0)
            out[api.names[v["instrument_token"]]] = (px, not hi or px < hi, not lo or px > lo)
        return out

    def nifty(self, api) -> float:
        return next((float(v.get("last_price") or 0) for v in api.raw_quotes([NIFTY]).values()), 0.0)

    # monthly run ---------------------------------------------------------
    def _splits(self, close):
        """If the broker has restated old prices for a split or bonus, restate our units."""
        for sym, h in self.s["held"].items():
            col = close[sym].dropna() if sym in close else []
            old = {str(d): p for d, p in col.items()} if len(col) else {}
            now = old.get(h["ref_day"])
            if now and abs(h["ref_close"] / now - 1) > .02:
                k = h["ref_close"] / now
                h.update(qty=max(1, round(h["qty"] * k)), entry=h["entry"] / k, ref_close=now)
                self.say(f"[paper] {sym}: split or bonus, now {h['qty']} shares.")
            elif len(col):
                since = [p for d, p in old.items() if d >= h["ref_day"]]
                if any(b / a < .6 for a, b in zip(since, since[1:])):
                    self.say(f"[paper] {sym} fell over 40% in one day. If that was a split or bonus, "
                             f"the shares in {self.file.name} need correcting.")

    def trade(self, places, live: dict, close, today: date):
        held, s = self.s["held"], self.s
        last = close.iloc[-1]
        lines, stuck = [], []
        for sym in list(held):
            place = places.get(sym)
            if place is not None and place <= KEEP:
                continue
            if sym not in live or not live[sym][2]:
                stuck.append(sym)               # not trading, or locked at the lower limit
                continue
            h = held.pop(sym)
            px = live[sym][0] * (1 - self.slip)
            v = px * h["qty"]
            f = fees("SELL", v)
            s["cash"] += v - f
            gain = (px - h["entry"]) * h["qty"] - f
            s["trades"].append(dict(day=str(today), side="SELL", symbol=sym, qty=h["qty"],
                                    price=round(px, 2), fees=round(f, 2), gain=round(gain, 2)))
            lines.append(f"SELL {h['qty']} {sym} @ {px:.2f} ({'+' if gain >= 0 else '-'}\u20b9{abs(gain):,.0f})")
        total = s["cash"] + sum(h["qty"] * live.get(x, (h["entry"],))[0] for x, h in held.items())
        for sym in places.index[:HOLD * 2]:
            if len(held) >= HOLD:
                break
            if sym in held or sym not in live or not live[sym][1]:
                continue
            px = live[sym][0] * (1 + self.slip)
            slot = min(total / HOLD, s["cash"] * .995)
            qty = int((slot - 24) / (px * 1.0012))
            if qty < 1 or qty * px < total / HOLD * .5:
                continue
            f = fees("BUY", qty * px)
            s["cash"] -= qty * px + f
            held[sym] = dict(qty=qty, entry=px, bought=str(today), ref_day=str(close.index[-1]),
                             ref_close=float(last[sym]))
            s["trades"].append(dict(day=str(today), side="BUY", symbol=sym, qty=qty,
                                    price=round(px, 2), fees=round(f, 2)))
            lines.append(f"BUY {qty} {sym} @ {px:.2f}")
        s["month"] = f"{today:%Y-%m}"
        self.save()
        return lines, stuck

    def run(self, api, today: date, prices=None, also=()) -> bool:
        """True when this month's check is finished. `prices` lets both kinds share one download."""
        if not self.due(today):
            return True
        api.instruments("NSE")
        if not self.live(api, ["RELIANCE", "HDFCBANK", "ICICIBANK"]):
            return False                        # holiday
        prices = {} if prices is None else prices
        if today not in prices:
            prices.clear()
            prices[today] = self.download(api, today, also=also)
        close, turnover = prices[today]
        self._splits(close)
        places = rank(close, turnover, self.low, self.high)
        want = list(places.index[:HOLD * 2]) + list(self.s["held"])
        live = self.live(api, want)
        if len(live) < HOLD:
            raise RuntimeError("live prices are missing")
        if not self.s["started"]:
            self.s["started"], self.s["nifty"] = str(today), self.nifty(api)
        lines, stuck = self.trade(places, live, close, today)
        self.say(f"[paper] {self.name}, monthly check:\n" + ("\n".join(lines) or "No changes.")
                 + (f"\nCould not sell today: {', '.join(stuck)}" if stuck else ""))
        return True

    def status(self, api) -> str:
        s = self.s
        if not s["started"]:
            return f"[paper] {self.name}: not started yet. The first check is on the next trading day after 10:05."
        if not api.keys:
            api.instruments("NSE")
        px = {}
        for v in api.raw_quotes([api.keys[x] for x in s["held"] if x in api.keys]).values() if s["held"] else []:
            px[api.names.get(v.get("instrument_token"))] = float(v.get("last_price") or 0)
        value = s["cash"] + sum(h["qty"] * (px.get(x) or h["entry"]) for x, h in s["held"].items())
        n = self.nifty(api)
        sign = lambda v: f"{'+' if v >= 0 else '-'}\u20b9{abs(v):,.0f}"
        text = (f"[paper] {self.name} since {s['started']}\n  \u20b9{s['budget']:,.0f} is now "
                f"\u20b9{value:,.0f} ({sign(value - s['budget'])})")
        if n and s["nifty"]:
            m = s["budget"] * n / s["nifty"]
            text += f"\n  The same money in Nifty: \u20b9{m:,.0f} ({sign(m - s['budget'])})"
        return text + "\n  Holding: " + (", ".join(s["held"]) or "nothing")
