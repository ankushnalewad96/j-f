"""Run: python -m unittest test_bot    (uses a fake broker, needs no account)"""
import json, logging, tempfile, unittest
from datetime import date, datetime, timedelta
from pathlib import Path
import intraday_bot as b
logging.disable(logging.CRITICAL)


class FakeKite:
    """Tiny exchange: LIMIT orders fill at `px`, SL orders trigger on tick()."""
    def __init__(s):
        s.o, s.net, s.px, s.fill, s.reject_sl, s.timeout, s.dead = {}, {}, 100.0, 1.0, False, None, False
        s.sl_fills = True
    def _do(s, o, q, p):
        o["average_price"] = p; o["filled_quantity"] += q
        s.net[o["tradingsymbol"]] = s.net.get(o["tradingsymbol"], 0) + (q if o["transaction_type"] == "BUY" else -q)
    def place_order(s, **k):
        if s.timeout == "lost": raise TimeoutError("lost")
        oid = str(len(s.o) + 1)
        o = s.o[oid] = dict(k, order_id=oid, filled_quantity=0, average_price=0, status="OPEN")
        if k["order_type"] == "SL":
            o["status"] = "REJECTED" if s.reject_sl else "TRIGGER PENDING"
        else:
            q = int(k["quantity"] * s.fill)
            if q: s._do(o, q, s.px)
            if q == k["quantity"]: o["status"] = "COMPLETE"
        if s.timeout == "placed": s.timeout = None; raise TimeoutError("slow")
        return oid
    def tick(s, px):
        s.px = px
        for o in s.o.values():
            if o["status"] == "TRIGGER PENDING":
                sell = o["transaction_type"] == "SELL"
                if (px <= o["trigger_price"]) if sell else (px >= o["trigger_price"]):
                    o["status"] = "OPEN"
                    if s.sl_fills: s._do(o, o["quantity"], px); o["status"] = "COMPLETE"
    def order_history(s, i):
        if s.dead: raise ConnectionError()
        return [dict(s.o[i])]
    def orders(s):
        if s.dead: raise ConnectionError()
        return [dict(o) for o in s.o.values()]
    def cancel_order(s, variety, order_id):
        if s.o[order_id]["status"] in ("COMPLETE", "REJECTED", "CANCELLED"): raise ValueError("final")
        s.o[order_id]["status"] = "CANCELLED"
    def modify_order(s, variety, order_id, **k): s.o[order_id].update(k)
    def positions(s):
        return {"net": [dict(tradingsymbol=t, quantity=q, product="MIS", exchange="NSE") for t, q in s.net.items()]}


T = datetime(2026, 1, 5, 10, 0)


class Live(unittest.TestCase):
    def setUp(s):
        s.cfg = b.Config(symbols=["X"], entry_timeout_s=0)
        s.k = FakeKite(); s.dir = Path(tempfile.mkdtemp()); s.e = s.engine()
    def engine(s):
        br = b.LiveBroker(s.k, s.cfg, {"X": 0.05}, sleep=lambda x: None)
        br._throttle = lambda: None
        w = br._wait; br._wait = lambda oid, sec: w(oid, 0)
        e = b.Engine(s.cfg, br, s.dir, "live", True); e.day, e.clock = T.date(), T
        return e
    def enter(s, side="BUY"):
        s.e.data["X"].last_price = 100.0
        s.e.enter(b.Signal("X", side, 100.0, 1.0))
    def tick(s, px):
        s.k.tick(px); s.e.sl_checked.clear(); s.e.data["X"].last_price = px
        if "X" in s.e.pos: s.e.manage("X", px)
    def working(s): return [o for o in s.k.o.values() if o["status"] in ("OPEN", "TRIGGER PENDING")]
    def flat(s):
        s.assertEqual(s.k.net.get("X", 0), 0); s.assertEqual(s.e.pos, {}); s.assertEqual(s.working(), [])

    def test_stop(s):
        for side, px in (("BUY", 98.9), ("SELL", 101.1)):
            with s.subTest(side):
                s.setUp(); s.enter(side)
                s.assertEqual(len(s.working()), 1); s.tick(px); s.flat(); s.assertLess(s.e.realised, 0)
    def test_book_trail(s):
        for side, sg in (("BUY", 1), ("SELL", -1)):
            with s.subTest(side):
                s.setUp(); s.enter(side); q = s.e.pos["X"].qty
                s.tick(100 + 1.5 * sg)
                s.assertEqual(s.e.pos["X"].qty, q - q // 2)
                s.assertEqual(s.working()[0]["quantity"], q - q // 2)
                s.tick(100 + 2.6 * sg); s.assertAlmostEqual(s.e.pos["X"].stop, 100 + 1.6 * sg)
                s.tick(100 + 1.5 * sg); s.flat(); s.assertGreater(s.e.realised, 0)
    def test_target2(s): s.enter(); s.tick(101.5); s.tick(103); s.flat()
    def test_partial_entry(s):
        s.k.fill = .5; s.enter(); q = s.k.net["X"]
        s.assertEqual((s.e.pos["X"].qty, s.working()[0]["quantity"]), (q, q)); s.k.fill = 1; s.tick(98); s.flat()
    def test_unfilled_entry(s): s.k.fill = 0; s.enter(); s.flat()
    def test_unfilled_booking_restores_stop(s):
        s.enter(); q = s.e.pos["X"].qty; s.k.fill = 0; s.tick(101.5)
        s.assertEqual((s.e.pos["X"].qty, s.working()[0]["quantity"]), (q, q))
    def test_stop_rejected_closes(s): s.k.reject_sl = True; s.enter(); s.flat()
    def test_stop_triggered_not_filled(s): s.enter(); s.k.sl_fills = False; s.tick(98); s.flat()
    def test_stop_cancelled_by_user(s):
        s.enter(); s.working()[0]["status"] = "CANCELLED"; s.tick(100.1); s.flat()
    def test_timeout_but_placed(s):
        s.k.timeout = "placed"; s.enter(); s.assertEqual(s.k.net["X"], s.e.pos["X"].qty); s.assertEqual(len(s.k.o), 2)
    def test_timeout_lost(s): s.k.timeout = "lost"; s.enter(); s.assertEqual(len(s.k.o), 0); s.assertEqual(s.e.pos, {})
    def test_unknown_freezes(s):
        s.k.timeout = "placed"; s.k.dead = True; s.enter()
        s.assertTrue(s.e.pos["X"].frozen and s.e.halted); n = len(s.k.o); s.tick(90); s.assertEqual(len(s.k.o), n)
        s.k.dead = False; s.k.px = 99; s.e = s.engine(); s.e.restore(T.date()); s.tick(99); s.flat()
    def test_square_off(s): s.enter(); s.e.step(T.replace(hour=15, minute=10)); s.flat()
    def test_daily_loss(s):
        s.enter(); s.e.realised = -1500; s.e.step(T); s.flat(); s.assertEqual(s.e.halted, "daily loss limit")
    def test_daily_loss_after_other_halt(s):
        s.enter(); s.e.halt("x"); s.e.realised = -1500; s.e.step(T); s.flat()
    def test_restart(s):
        s.enter(); s.e = s.engine(); s.e.restore(T.date()); s.assertFalse(s.e.pos["X"].exiting); s.tick(98); s.flat()
    def test_restart_after_stop_filled(s): s.enter(); s.k.tick(98); s.e = s.engine(); s.e.restore(T.date()); s.flat()
    def test_foreign_position_refused(s):
        s.k.net["X"] = 5
        with s.assertRaises(SystemExit): s.e.restore(T.date())
    def test_one_try_per_day(s): s.enter(); s.tick(98); s.enter(); s.flat()


class Sim(unittest.TestCase):
    def test_many_days(s):
        cfg = b.Config()
        n = 0
        for d in range(150):
            day = date(2025, 1, 1) + timedelta(days=d)
            e = b.run_day(cfg, {x: b.synthetic_day(day, d * 100 + i, 400 + 350 * i) for i, x in enumerate(cfg.symbols)})
            s.assertEqual(e.pos, {}); s.assertLessEqual(e.entries, cfg.max_trades_per_day)
            s.assertAlmostEqual(e.realised, sum(t["net"] for t in e.trades), delta=.2)
            s.assertGreater(e.realised, -cfg.capital * .025); n += e.entries
            for t in e.trades: s.assertLessEqual(t["time"], "15:10:00")
        s.assertGreater(n, 50)
    def test_no_lookahead(s):
        cfg = b.Config(); day = date(2025, 1, 1)
        bars = {x: b.synthetic_day(day, 7 + i, 500) for i, x in enumerate(cfg.symbols)}
        full = b.run_day(cfg, bars).trades
        cut = b.run_day(cfg, {k: v[:200] for k, v in bars.items()}).trades
        end = "12:34:00"
        s.assertEqual([t for t in full if t["time"] < end], [t for t in cut if t["time"] < end])
    def test_late_tick(s):
        d = b.SymbolData(b.Config()); d.add(T, 1, 1); d.close_due(T + timedelta(minutes=5)); d.add(T + timedelta(minutes=4), 2, 1)
        s.assertEqual((len(d.candles), d.current, d.candles[0].volume), (1, None, 2))
    def test_charges(s):  # 25,000 buy + sell: worked by hand
        c = b.Config(); s.assertAlmostEqual(b.charges(c, "BUY", 100, 250) + b.charges(c, "SELL", 100, 250), 26.66, 1)


if __name__ == "__main__":
    unittest.main()
