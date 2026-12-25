"""Replays REAL market days through the bot's live order code against a simulated
exchange, and breaks things on purpose. Needs 1-minute CSVs in ./data (see: fetch).

    python test_real.py                 every day in ./data, no faults
    python test_real.py --faults 5      each day 5 more times, with random faults
"""
import argparse, logging, random, shutil, sys, tempfile, time as real_time
from collections import Counter
from datetime import timedelta
from pathlib import Path

import intraday_bot as b


class Clock:
    """Stands in for `time`, so waiting costs nothing."""
    t = 0.0
    def monotonic(s): s.t += 0.001; return s.t
    def time(s): return s.t
    def sleep(s, x): s.t += x


class Exchange:
    """Matches orders against real prices. A stop-LIMIT order fills only inside its limit."""
    def __init__(s, rng, faults, slip=0.0003):
        s.o, s.net, s.px, s.cash, s.r, s.f, s.slip, s.hit = {}, Counter(), {}, 0.0, rng, faults, slip, Counter()
        s.seen_by = {}
    def bad(s, name, p):
        if s.f and s.r.random() < p: s.hit[name] += 1; return True
        return False
    def _fill(s, o, q):
        buy = o["transaction_type"] == "BUY"; px = s.px[o["tradingsymbol"]] * (1 + s.slip if buy else 1 - s.slip)
        px = min(px, o["price"]) if buy else max(px, o["price"])
        n = o["filled_quantity"]; o["average_price"] = (o["average_price"] * n + px * q) / (n + q); o["filled_quantity"] = n + q
        s.net[o["tradingsymbol"]] += q if buy else -q; s.cash += -px * q if buy else px * q
        if n + q == o["quantity"]: o["status"] = "COMPLETE"
    def _match(s, o):
        px, buy = s.px[o["tradingsymbol"]], o["transaction_type"] == "BUY"
        if o["status"] == "TRIGGER PENDING" and (px >= o["trigger_price"] if buy else px <= o["trigger_price"]): o["status"] = "OPEN"
        if o["status"] == "OPEN" and (px <= o["price"] if buy else px >= o["price"]):
            left = o["quantity"] - o["filled_quantity"]
            if left > 1 and s.bad("part filled", .15): s._fill(o, s.r.randint(1, left - 1))
            elif not s.bad("not filled", .1): s._fill(o, left)
    def tick(s, sym, px):
        s.px[sym] = px
        for o in s.o.values():
            if o["tradingsymbol"] == sym and o["status"] in ("OPEN", "TRIGGER PENDING"): s._match(o)
    def place_order(s, **k):
        if s.bad("request lost", .03): raise TimeoutError("lost")
        oid = str(len(s.o) + 1); o = s.o[oid] = dict(k, order_id=oid, filled_quantity=0, average_price=0.0, status="OPEN")
        if s.bad("order rejected", .04): o["status"] = "REJECTED"
        elif k["order_type"] == "SL": o["status"] = "TRIGGER PENDING"
        s._match(o) if o["status"] != "REJECTED" else None
        if s.bad("reply lost", .04): raise TimeoutError("slow")
        return oid
    def _net(s):
        if s.bad("status check failed", .05): raise ConnectionError("down")
    def order_history(s, i): s._net(); return [dict(s.o[i])]
    def orders(s): s._net(); return [dict(o) for o in s.o.values()]
    def cancel_order(s, variety, order_id):
        s._net(); o = s.o[order_id]
        if o["status"] in ("COMPLETE", "REJECTED", "CANCELLED"): raise ValueError("final")
        o["status"] = "CANCELLED"
    def modify_order(s, variety, order_id, **k):
        s._net(); o = s.o[order_id]
        if o["status"] != "TRIGGER PENDING": raise ValueError(o["status"])
        o.update(k); s._match(o)
    def positions(s):
        s._net(); return {"net": [dict(tradingsymbol=t, quantity=q, product="MIS", exchange="NSE") for t, q in s.net.items()]}
    def outside_close(s, sym, cancel_stops):
        """The broker's own square-off, or the user selling in the app."""
        if cancel_stops:
            for o in s.o.values():
                if o["tradingsymbol"] == sym and o["status"] in ("OPEN", "TRIGGER PENDING"): o["status"] = "CANCELLED"
        q = s.net[sym]; s.cash += q * s.px[sym]; s.net[sym] = 0


def replay(cfg, bars, seed=0, faults=False):
    """One day. Returns (engine, exchange, problems found)."""
    clock = Clock(); b.time = clock
    rng = random.Random(seed); ex = Exchange(rng, faults); folder = Path(tempfile.mkdtemp()); problems = []
    def engine():
        e = b.Engine(cfg, b.LiveBroker(ex, cfg, {s: 0.05 for s in cfg.symbols}, sleep=clock.sleep), folder, "live", True); return e
    times = sorted({c.start for cs in bars.values() for c in cs}); idx = {s: {c.start: c for c in cs} for s, cs in bars.items()}
    since = Counter()
    def flag(key, wrong, text):     # a mismatch counts only if it lasts over ten minutes
        since[key] = since[key] + 1 if wrong else 0
        if since[key] == 40: problems.append(text)
    e = engine(); e.day, e.clock = times[0].date(), times[0]; outside = False; froze = False
    try:
        for ts in times:
            e.clock = ts
            for sym, ix in idx.items():
                c = ix.get(ts)
                if not c: continue
                p = e.pos.get(sym); mid = (c.high, c.low) if p and p.side == "SELL" else (c.low, c.high)
                for i, px in enumerate((c.open, *mid, c.close)):
                    clock.t += 15; ex.tick(sym, px); e.data[sym].add(ts, px, c.volume if i == 3 else 0)
                    if sym in e.pos: e.manage(sym, px)
                    p = e.pos.get(sym); held = ex.net[sym]
                    froze |= bool(p and p.frozen)
                    live = [o for o in ex.o.values() if o["tradingsymbol"] == sym and o["status"] in ("OPEN", "TRIGGER PENDING")]
                    if not (p and p.frozen) and not froze:
                        ours = p.sign * p.qty if p else 0; stop = sum(o["quantity"] - o["filled_quantity"] for o in live)
                        flag((sym, 1), held != ours, f"{ts} {sym}: bot thinks {ours}, exchange {held}")
                        flag((sym, 2), held and not stop, f"{ts} {sym}: holding {held} with no stop")
                        flag((sym, 3), stop > abs(ours), f"{ts} {sym}: stop {stop} larger than position {ours}")
            if faults and e.pos and rng.random() < .004:
                sym = rng.choice(list(e.pos)); p = e.pos[sym]
                if not p.frozen: outside = True; ex.hit["closed outside the bot"] += 1; ex.outside_close(sym, rng.random() < .5)
            if faults and rng.random() < .01 and not outside:
                ex.hit["restart"] += 1; old, ex.f = e, False; e = engine(); e.clock = ts; e.data, e.seen = old.data, old.seen
                e.restore(ts.date()); ex.f = True; froze = False
            e.step(ts + timedelta(minutes=1))
        last = max(ts, times[0].replace(hour=15, minute=0))     # e.g. the exchange outage of 24 Feb 2021
        for m in range(10):
            for sym in list(e.pos): clock.t += 60; ex.tick(sym, ex.px[sym]); e.manage(sym, ex.px[sym]) if sym in e.pos else None
            e.clock = last; e.step(last + timedelta(minutes=m)); clock.t += 60
    except SystemExit as x: problems.append(f"stopped: {x}")
    finally: b.time = real_time; shutil.rmtree(folder, ignore_errors=True)
    frozen = [p for p in e.pos.values() if p.frozen]
    if [p for p in e.pos.values() if not p.frozen]: problems.append(f"still open at the end: {list(e.pos)}")
    for s, q in ex.net.items():
        if q and not frozen and not froze: problems.append(f"end: exchange still holds {q} {s}")
    gross = sum((1 if t["side"] == "BUY" else -1) * (t["exit"] - t["entry"]) * t["qty"] for t in e.trades)
    if not frozen and not froze and not outside and abs(gross - ex.cash) > 0.02 * sum(t["qty"] for t in e.trades) + 1:
        problems.append(f"P&L: bot {gross:.2f}, exchange {ex.cash:.2f}")
    if e.realised < -cfg.capital * cfg.max_daily_loss_pct / 100 * 1.6: problems.append(f"loss {e.realised:.0f} far beyond the daily limit")
    ex.froze = froze
    return e, ex, problems


def main(days, cfg, faults):
    b.log.setLevel(100); total = Counter(); hits = Counter(); shown = 0; live = paper = 0.0; worst = (0, "")
    for n, (day, bars) in enumerate(days.items()):
        for k in range(faults + 1):
            e, ex, bad = replay(cfg, bars, n * 1000 + k, k > 0)
            total["days replayed"] += 1; total["trades"] += e.entries; total["days with an unclear order (URGENT alert)"] += ex.froze; hits += ex.hit
            if any(x.startswith(("end", "still", "P&L", "loss", "stopped")) for x in bad): total["days ending with a wrong position or P&L"] += 1
            if bad:
                total["DAYS WITH A PROBLEM"] += 1
                if shown < 15: shown += 1; print(f"  {day} run {k}: {bad[0]}")
            if k == 0:
                live += e.realised; paper += b.run_day(cfg, bars).realised; worst = min(worst, (e.realised, str(day)))
    for k, v in total.items(): print(f"{k}: {v}")
    if faults: print("faults injected:", dict(hits))
    print(f"No-fault result: live code Rs {live:,.0f}, paper code Rs {paper:,.0f}. Worst day Rs {worst[0]:,.0f} on {worst[1]}")
    return total["DAYS WITH A PROBLEM"]


if __name__ == "__main__":
    a = argparse.ArgumentParser(); a.add_argument("--faults", type=int, default=0); a = a.parse_args()
    for out in (sys.stdout, sys.stderr): out.reconfigure(encoding="utf-8", errors="replace")
    cfg = b.Config.load(b.HERE / "config.json"); days = b.load_csvs(b.HERE / "data", cfg.symbols)
    if not days: raise SystemExit("No data. Run: python intraday_bot.py fetch")
    sys.exit(bool(main(days, cfg, a.faults)))
