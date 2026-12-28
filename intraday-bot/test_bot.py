"""Run: python -m unittest test_bot    (uses a fake broker, needs no account)"""
import math
import gzip, io, json, logging, os, tempfile, time, unittest
import urllib.error, urllib.parse
from unittest import mock
from datetime import date, datetime, timedelta
from pathlib import Path
import intraday_bot as b
import upstox_api as u
import invest, learner, random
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
        s.cfg = b.Config(symbols=["X"], entry_timeout_s=0, strategy="breakout")
        s.k = FakeKite(); s.dir = Path(tempfile.mkdtemp()); s.e = s.engine()
    def client(s): return s.k
    def engine(s):
        br = b.LiveBroker(s.client(), s.cfg, {"X": 0.05}, sleep=lambda x: None)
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
    def test_square_off(s): s.enter(); s.e.step(T.replace(hour=15, minute=0)); s.flat()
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
    def test_closed_by_broker_never_reverses(s):
        for side in ("BUY", "SELL"):
            for how in ("stop cancelled", "stop left"):
                with s.subTest(side + how):
                    s.setUp(); s.enter(side); s.k.net["X"] = 0
                    if how == "stop cancelled": s.working()[0]["status"] = "CANCELLED"; s.tick(100.1)
                    s.e.step(T); s.flat()
    def test_leftover_stop_reversal_is_undone(s):
        for side, px in (("BUY", 98.9), ("SELL", 101.1)):
            with s.subTest(side):
                s.setUp(); s.enter(side); s.k.net["X"] = 0; s.tick(px); s.assertNotEqual(s.k.net["X"], 0)
                s.e.step(T); s.flat(); n = len(s.k.o); s.e.step(T); s.assertEqual(len(s.k.o), n)
    def test_target_after_outside_close(s):
        for side, px in (("BUY", 101.5), ("SELL", 98.5)):
            with s.subTest(side): s.setUp(); s.enter(side); s.k.net["X"] = 0; s.tick(px); s.e.step(T); s.flat()
    def test_half_closed_outside(s): s.enter(); s.k.net["X"] -= 40; s.e.step(T.replace(hour=15)); s.flat()
    def test_one_try_per_day(s): s.enter(); s.tick(98); s.enter(); s.flat()


KEY = "NSE_EQ|INE1"


class FakeUpstox:
    """Answers Upstox's web addresses in its documented format, on top of FakeKite."""
    def __init__(s, k): s.k, s.calls, s.product = k, [], "I"
    def order(s, o):
        return dict(order_id=o["order_id"], status=o["status"].lower(), tag=o["tag"], quantity=o["quantity"],
                    filled_quantity=o["filled_quantity"], average_price=o["average_price"], order_type=o["order_type"],
                    trigger_price=o.get("trigger_price", 0), transaction_type=o["transaction_type"],
                    instrument_token=KEY, trading_symbol="X-EQ", status_message=None)
    def __call__(s, req):
        url = urllib.parse.urlparse(req.full_url); q = dict(urllib.parse.parse_qsl(url.query))
        body = json.loads(req.data) if req.data else {}
        at = (req.get_method(), url.netloc.split(".")[0], url.path); s.calls.append((at, body)); k = s.k
        if at[2].endswith("NSE.json.gz"):
            return gzip.compress(json.dumps([dict(segment="NSE_EQ", instrument_type="EQ", tick_size=5.0,
                                                  trading_symbol="X", instrument_key=KEY)]).encode())
        if at == ("POST", "api-hft", "/v3/order/place"):
            assert body["product"] == s.product and body["order_type"] in ("LIMIT", "SL") and body["instrument_token"] == KEY
            d = {"order_ids": [k.place_order(tradingsymbol="X", **{f: body[f] for f in
                 ("quantity", "price", "tag", "order_type", "transaction_type", "trigger_price")})]}
        elif at == ("PUT", "api-hft", "/v3/order/modify"):
            k.modify_order("", body["order_id"], **{f: body[f] for f in ("quantity", "price", "trigger_price")}); d = {}
        elif at == ("DELETE", "api-hft", "/v3/order/cancel"):
            try: k.cancel_order("", q["order_id"]); d = {}
            except ValueError:
                raise urllib.error.HTTPError(req.full_url, 400, "", {}, io.BytesIO(b'{"errors":[{"errorCode":"U1","message":"no"}]}'))
        elif at == ("GET", "api", "/v2/order/details"): d = s.order(k.order_history(q["order_id"])[0])
        elif at == ("GET", "api", "/v2/order/retrieve-all"): d = [s.order(o) for o in k.orders()]
        elif at == ("GET", "api", "/v2/portfolio/short-term-positions"):
            n = k.net.get("X", 0)   # reports shorts unsigned, the harder case
            d = [dict(product="I", instrument_token=KEY, quantity=abs(n), day_buy_quantity=max(n, 0) + 7, day_sell_quantity=max(-n, 0) + 7)]
        elif at == ("GET", "api", "/v3/market-quote/quotes"):
            d = {"NSE_EQ:X": dict(instrument_token=KEY, last_price=99.99999, volume=5, last_trade_time="1757000551130")}
        else: raise AssertionError(at)
        return json.dumps(dict(status="success", data=d)).encode()


class LiveUpstox(Live):
    """Every live test again, through the Upstox connection."""
    def client(s):
        s.web = FakeUpstox(s.k); p = mock.patch.object(u, "_http", s.web); p.start(); s.addCleanup(p.stop)
        c = u.Upstox("t"); s.ins = c.instruments(); s.c = c
        return c
    def test_tick_is_rupees(s): s.assertEqual(s.ins[0]["tick_size"], 0.05)
    def test_feed(s):
        got = []; f = u.PollFeed(s.c, [KEY], got.append); f.once(); f.once()
        s.assertEqual(len(got), 1); s.assertEqual(got[0][0]["last_price"], 100.0)
        s.assertEqual(got[0][0]["exchange_timestamp"].isoformat(), "2025-09-04T21:12:31.130000+05:30")
    def test_short_survives_restart(s):
        s.enter("SELL"); s.e = s.engine(); s.e.restore(T.date()); s.assertLess(s.k.net["X"], 0); s.tick(102); s.flat()
    def test_status_words(s):
        f = u.Upstox._order
        s.assertEqual(f(dict(status="modified", order_type="SL", filled_quantity=0))["status"], "TRIGGER PENDING")
        s.assertEqual(f(dict(status="not cancelled", order_type="LIMIT"))["status"], "OPEN")
    def test_errors(s):
        for code, kind in ((400, u.InputException), (401, u.TokenException), (503, ConnectionError)):
            with s.assertRaises(kind): u._raise(urllib.error.HTTPError("", code, "", {}, io.BytesIO(b"x")))


class Telegram(unittest.TestCase):
    def setUp(s):
        d = Path(tempfile.mkdtemp())
        for p in (mock.patch.object(b, "STOP_FILE", d / "STOP"), mock.patch.object(b, "TOKEN_FILE", d / "t"),
                  mock.patch.dict(os.environ, TELEGRAM_TOKEN="x", TELEGRAM_CHAT_ID="42", UPSTOX_API_KEY="k",
                                  UPSTOX_API_SECRET="s", UPSTOX_REDIRECT_URL="https://127.0.0.1/")):
            p.start(); s.addCleanup(p.stop)
        s.cfg = b.Config(); s.p = b.Phone(s.cfg, "paper"); s.sent = []
    def feed(s, chat, text, age=0):
        def call(m, **k):
            s.sent.append((m, k))
            return [dict(update_id=1, message=dict(message_id=9, chat=dict(id=chat), text=text, date=time.time() - age))] if m == "getUpdates" else {}
        s.p.call = call; s.p.poll()
    def test_works_without_telegram(s):
        with mock.patch.dict(os.environ, TELEGRAM_TOKEN="", TELEGRAM_CHAT_ID=""):
            s.assertFalse(b.Phone(s.cfg, "paper").on)
            with s.assertRaisesRegex(SystemExit, "Real money"): b.Phone(s.cfg, "live")
            with mock.patch.dict(os.environ, UPSTOX_ANALYTICS_TOKEN="", BOT_MODE="paper"), mock.patch("builtins.print"), s.assertRaisesRegex(SystemExit, "ANALYTICS"): b.cmd_serve(s.cfg, None)
        s.assertTrue(s.p.on)
    def test_stranger_ignored(s): s.feed(7, "/stop"); s.assertFalse(b.STOP_FILE.exists()); s.assertEqual(len(s.sent), 1)
    def test_stop_start(s):
        s.feed(42, "/stop", age=9999); s.assertTrue(b.STOP_FILE.exists())
        s.feed(42, "/start", age=9999); s.assertTrue(b.STOP_FILE.exists())
        s.feed(42, "/start"); s.assertFalse(b.STOP_FILE.exists())
    def test_env_file(s):
        f = Path(tempfile.mkdtemp()) / "bot.env"; f.write_text("# note\nZZ_A=1=2\nTELEGRAM_CHAT_ID=99\n", encoding="utf-8")
        with mock.patch.dict(os.environ): b.load_env(f); s.assertEqual((os.environ["ZZ_A"], os.environ["TELEGRAM_CHAT_ID"]), ("1=2", "42"))
    def test_login(s):
        def http(r):
            s.assertEqual(dict(urllib.parse.parse_qsl(r.data.decode()))["code"], "abc"); return b'{"access_token":"tok"}'
        with mock.patch.object(u, "_http", http): s.feed(42, "https://127.0.0.1/?code=abc")
        s.assertTrue(b.logged_in(s.cfg))
        if os.name != "nt": s.assertEqual(b.TOKEN_FILE.stat().st_mode & 0o777, 0o600)
        s.assertIn("deleteMessage", [m for m, _ in s.sent])


class Invest(unittest.TestCase):
    W, P, D = {"N": .5, "G": .5}, {"N": 250.0, "G": 100.0}, date(2026, 1, 5)
    def setUp(s): s.dir = Path(tempfile.mkdtemp()); s.said = []
    def inv(s, budget=100000): return invest.Investor(s.dir, "paper", budget, s.W, .05, s.said.append)
    def buy(s):
        i = s.inv(); i.trade(i.proposal(s.P), s.P, b.PaperBroker(b.Config()), s.D); return i
    def test_first_buy_and_ledger(s):
        i = s.buy(); v = [i.s["qty"][k] * s.P[k] for k in s.W]
        s.assertTrue(all(48500 < x < 50000 for x in v)); s.assertGreaterEqual(i.s["cash"], 0)
        s.assertFalse(s.inv().due(s.D)); s.assertTrue(s.inv().due(date(2026, 2, 2))); s.assertEqual(s.inv().proposal(s.P), [])
    def test_rebalance(s):
        i = s.buy(); s.assertEqual(i.proposal({"N": 260., "G": 105.}), [])
        p = {"N": 330., "G": 100.}; o = i.proposal(p); s.assertEqual([(x[0], x[1]) for x in o], [("SELL", "N"), ("BUY", "G")])
        i.trade(o, p, b.PaperBroker(b.Config()), s.D); s.assertGreaterEqual(i.s["cash"], 0); s.assertEqual(i.proposal(p), [])
    def test_more_money(s): s.buy(); i = s.inv(150000); s.assertTrue(i.due(s.D)); s.assertEqual({x[0] for x in i.proposal(s.P)}, {"BUY"})
    def test_split_refused(s):
        i = s.buy()
        with s.assertRaises(RuntimeError): i.proposal({"N": 25., "G": 100.})
    def test_uncertain_blocks_until_resolved(s):
        class Br:
            def execute(*a): raise b.OrderUncertain("?")
        i = s.inv()
        with s.assertRaises(b.OrderUncertain): i.trade(i.proposal(s.P), s.P, Br(), s.D, b.OrderFailed)
        i = s.inv(); s.assertTrue(i.blocked())
        with s.assertRaises(RuntimeError): i.trade(i.proposal(s.P), s.P, Br(), s.D, b.OrderFailed)
        i.resolve(10, 250., s.D); s.assertEqual((i.blocked(), i.s["qty"]["N"]), ("", 10))
    def test_refused_retries(s):
        class Br:
            def execute(*a): raise b.OrderFailed("no funds")
        i = s.inv(); s.assertFalse(i.trade(i.proposal(s.P), s.P, Br(), s.D, b.OrderFailed)); s.assertTrue(s.inv().due(s.D)); s.assertEqual(s.inv().s["cash"], 100000)


class InvestLive(unittest.TestCase):
    """Real order path through the simulated Upstox, as delivery orders."""
    def run_once(s, ok):
        k = FakeKite(); web = FakeUpstox(k); web.product = "D"; d = Path(tempfile.mkdtemp())
        cfg = b.Config(invest_weights={"X": 1.0}, invest_budget=10000); c = u.Upstox("t")
        q = lambda n: {"NSE:X": dict(last_price=100.0, exchange_timestamp=datetime.now(b.IST))}
        with mock.patch.object(u, "_http", web), mock.patch.object(b, "HERE", d), mock.patch.object(c, "ltp", q), \
                mock.patch.object(b, "broker_client", lambda *a, **z: c), mock.patch.object(b, "notify", lambda *a, **z: None):
            r = b.invest_once(cfg, "live", lambda t: ok); again = b.invest_once(cfg, "live", lambda t: ok) if ok else None
        return r, again, k
    def test_needs_approval(s): r, _, k = s.run_once(False); s.assertFalse(r); s.assertEqual(k.o, {})
    def test_buys_once(s):
        r, again, k = s.run_once(True); s.assertTrue(r and again); s.assertEqual(len(k.o), 1); s.assertIn(k.net["X"], (98, 99))


class Vwap(unittest.TestCase):
    def day(s, seed, drift):
        b.TREND, old = drift, b.TREND
        try: return {f"S{i}": b.synthetic_day(date(2025, 1, 1), seed * 10 + i, 300 + 90 * i) for i in range(6)}
        finally: b.TREND = old
    def test_rules(s):
        n = 0
        for sd in range(40):
            bars = s.day(sd, .0002); cfg = b.Config(symbols=list(bars)); e = b.run_day(cfg, bars)
            s.assertEqual(e.pos, {}); s.assertLessEqual(e.entries, cfg.max_open_positions); n += e.entries
            for t in e.trades: s.assertTrue(t["time"] == "15:00:00" or t["reason"] == "stop-loss", t)
            for sym in e.attempted:
                cs = [c for c in e.data[sym].candles if c.start.time() < b.dtime(11, 30)]
                v = sum((c.high + c.low + c.close) / 3 * c.volume for c in cs) / sum(c.volume for c in cs)
                far = cs[-1].close / v - 1; s.assertGreaterEqual(abs(far), .008)
                s.assertEqual({t["side"] for t in e.trades if t["symbol"] == sym}, {"BUY" if far > 0 else "SELL"})
        s.assertGreater(n, 20)
    def test_missing_morning(s):
        bars = {k: [c for c in v if c.start.time() >= b.dtime(10, 0)] for k, v in s.day(1, .0004).items()}
        s.assertEqual(b.run_day(b.Config(symbols=list(bars)), bars).entries, 0)


try:
    import numpy, pandas; HAVE = True
except ImportError: HAVE = False


@unittest.skipUnless(HAVE, "needs numpy and pandas")
class CombinedAI(unittest.TestCase):
    def setUp(s):
        from brain import Brain
        s.b = Brain(b.HERE / "brain_model.json"); s.day = date(2026, 1, 30); s.cfg = b.Config(strategy="ai", symbols=list(s.b.symbols))
        class K:
            def historical_data(k, token, a, z, i):
                out, d = [], a.date()
                while d <= z.date():
                    if d.weekday() < 5:
                        cs = b.synthetic_day(d, d.toordinal() * 50 + token, 500)
                        for n in range(0, 375, 5):
                            g = cs[n:n + 5]; out.append(dict(date=g[0].start.replace(tzinfo=b.IST), open=g[0].open, high=max(c.high for c in g), low=min(c.low for c in g), close=g[-1].close, volume=sum(c.volume for c in g)))
                    d += timedelta(days=1)
                return out
        with mock.patch("brain.time.sleep"): s.b.load_history(K(), {x: i for i, x in enumerate(s.b.symbols)}, s.day, b.IST)
    def run_day(s, threshold):
        s.b.m["threshold"] = threshold; e = b.Engine(s.cfg, b.PaperBroker(s.cfg), None, "paper", True); e.brain = s.b
        bars = {x: b.synthetic_day(s.day, 99 + i, 500) for i, x in enumerate(s.b.symbols)}; e.day = s.day
        for m in range(350):
            for x, cs in bars.items():
                c = cs[m]; e.clock = c.start; e.data[x].add(c.start, c.close, c.volume)
                if x in e.pos: e.manage(x, c.close)
            e.step(bars[x][m].start + timedelta(minutes=1))
        return e
    def test_history(s): s.assertGreaterEqual(len(s.b.days), 22); s.assertLessEqual(len(s.b.days), 30)
    def test_one_trade_fixed_size(s):
        e = s.run_day(0.01); s.assertEqual((e.entries, e.pos), (1, {})); t = e.trades[0]
        s.assertTrue(38000 < t["qty"] * t["entry"] <= 40100, t)
    def direct(s, folder=None):
        first = b.Engine(s.cfg, b.PaperBroker(s.cfg), None, "paper", True); first.brain = s.b; first.clock = datetime.combine(s.day, b.OPEN)
        with mock.patch.object(b, "trades_file", lambda *a: Path("/nonexistent/x")): e = b.direct_engine(s.cfg, first)
        e.folder, e.quiet, e.day = folder, True, s.day; return first, e
    def test_direct_score(s):
        import numpy as np
        d = s.direct()[1].brain; z = np.array(d.m["size"]); x = np.stack([z * 2, -z * 3, z * np.r_[np.ones(9), -np.ones(3)], z * 99, z * np.nan])
        s.assertEqual([round(float(v), 3) for v in d.score(x)], [2, -3, 0, 4, 0])
    def test_direct_trades_once_beside_ai(s):
        first, e = s.direct(); s.b.m["threshold"] = 1e9; e.brain.m["threshold"] = .01
        bars = {x: b.synthetic_day(s.day, 99 + i, 500) for i, x in enumerate(s.b.symbols)}; first.day = s.day; seen = []
        for m in range(350):
            t = bars["TCS"][m].start + timedelta(minutes=1); first.clock = e.clock = t - timedelta(minutes=1)
            for x, cs in bars.items(): first.data[x].add(cs[m].start, cs[m].close, cs[m].volume)
            first.step(t); b.run_second(e, t, list(bars)); seen += [(t.time(), p.stop, p.entry) for p in e.pos.values()][:1] if not seen else []
        s.assertEqual((first.entries, e.entries, e.pos), (0, 1, {})); s.assertEqual(seen[0][0], b.dtime(10)); s.assertAlmostEqual(abs(seen[0][1] / seen[0][2] - 1), .015, 3)
    def test_direct_error_is_contained(s):
        e = s.direct()[1]; e.brain.decide = lambda *a: 1 / 0
        with mock.patch.object(b.log, "exception") as x: b.run_second(e, datetime.combine(s.day, b.dtime(10)), [])
        x.assert_called_once()
    def test_capital_protection(s):
        e = s.direct()[1]; f = Path(tempfile.mkdtemp()) / "t.csv"; f.write_text("net\n-6999\n"); keep = e.brain.m["threshold"]
        with mock.patch.object(b, "trades_file", lambda *a: f):
            b.protect_capital(e); s.assertEqual(e.brain.m["threshold"], keep); f.write_text("net\n-7001\n"); b.protect_capital(e); s.assertEqual(e.brain.m["threshold"], float("inf"))
    def test_day_lines(s):
        d = Path(tempfile.mkdtemp()); (d / "trades_paper_ai.csv").write_text("date,time,symbol,side,qty,entry,exit,charges,net,reason\n2026-01-05,15:00:00,TCS,SELL,10,500,490,2,98,square-off\n2026-01-06,15:00:00,ITC,BUY,10,400,395,2,-52,stop-loss\n")
        with mock.patch.object(b, "HERE", d): t = b.weekly_report(b.Config(strategy="ai"), "paper", date(2026, 1, 9))
        s.assertIn("Mon 05 Jan TCS: sold 500.00, bought 490.00, 10 shares: +\u20b998", t); s.assertIn("Tue 06 Jan ITC: bought 400.00, sold 395.00, 10 shares: -\u20b952", t)
    def test_worst_fall(s):
        f = Path(tempfile.mkdtemp()) / "t.csv"; s.assertEqual(b.worst_fall(f), 0)
        f.write_text("date,net\n" + "".join(f"2026-01-0{i + 1},{v}\n" for i, v in enumerate((1000, -3000, 500, -5000, 9000)))); s.assertEqual(b.worst_fall(f), 7500)
    def test_takes_big_profit_at_once(s):
        for side, sg in (("BUY", 1), ("SELL", -1)):
            for goal, move, open_ in ((15, .149, True), (15, .151, False), (0, .3, True)):
                c = b.replace(s.cfg, ai_target_pct=goal); e = b.Engine(c, b.PaperBroker(c), None, "paper", True); e.day = s.day; e.clock = datetime.combine(s.day, b.dtime(11)); x = c.symbols[0]; e.data[x].last_price = 800
                e.enter(b.Signal(x, side, 800, 24, 5, True, 40000)); p = e.pos[x]; e.manage(x, p.entry * (1 + sg * move)); s.assertEqual(x in e.pos, open_, (side, goal, move))
                if not open_: s.assertEqual(e.trades[0]["reason"], "target"); s.assertGreater(e.realised, 5500)
    def test_silent_when_weak(s): e = s.run_day(1e9); s.assertEqual(e.entries, 0); s.assertEqual(len(s.b.done), 8); s.assertTrue(s.b.best[1])
    def test_never_live(s):
        with mock.patch.object(b, "broker_client", lambda *a, **k: None), mock.patch.object(b, "HERE", Path(tempfile.mkdtemp())), mock.patch.object(b, "STOP_FILE", Path("/nonexistent/x")), mock.patch.object(b, "now_ist", lambda: datetime.combine(s.day, b.dtime(10))):
            with s.assertRaisesRegex(SystemExit, "paper"): b.cmd_realtime(s.cfg, None, True, True)


class Recording(unittest.TestCase):
    def q(s, last=100.0, bid=99.95, ask=100.05):
        return dict(instrument_token=KEY, last_price=last, volume=5, last_trade_time="1757000551130", total_buy_quantity=10, total_sell_quantity=20,
                    depth=dict(buy=[dict(price=bid, quantity=7, orders=2)], sell=[dict(price=ask, quantity=9, orders=3), dict(price=0, quantity=0, orders=0)]))
    def read(s, r):
        import csv
        with gzip.open(r.path, "rt") as f: return list(csv.DictReader(f))
    def rec(s, **k):
        import recorder
        return recorder.Recorder(Path(tempfile.mkdtemp()) / "recordings", b.IST, min_free_gb=0, **k)
    def test_saves_queues_and_survives_restart(s):
        r = s.rec(); r.add("X", s.q()); r.add("X", s.q()); r.flush(); r.add("X", s.q(101)); r.flush(); x = s.read(r)
        s.assertEqual([(y["last"], y["buy1_qty"], y["sell1_price"], y["sell5_qty"]) for y in x], [("100.0", "7", "100.05", "0"), ("101", "7", "100.05", "0")])
        import recorder
        r2 = recorder.Recorder(r.folder, b.IST, min_free_gb=0); r2.add("Y", s.q()); r2.flush(); s.assertEqual([y["symbol"] for y in s.read(r2)], ["X", "X", "Y"])
        s.assertIn("about \u20b940 on", r.summary())
    def test_missing_depth(s): r = s.rec(); r.add("X", dict(last_price=5)); r.flush(); s.assertEqual(s.read(r)[0]["buy1_price"], "0")
    def test_failure_never_stops_prices(s):
        c = u.Upstox("t"); r = c.recorder = s.rec(); r._levels = lambda *_: 1 / 0
        with mock.patch.object(c, "_call", lambda *a: {"a": s.q()}): s.assertEqual(len(c.quotes([KEY])), 1); s.assertEqual(len(c.quotes([KEY])), 1)
        s.assertTrue(r.off); s.assertIn("stopped early", r.summary())
    def test_full_disk(s): r = s.rec(); r.min_free = 1e12; r.add("X", s.q()); r.flush(); s.assertIn("free", r.off); s.assertFalse(list(r.folder.glob("*")))


class Collecting(unittest.TestCase):
    def setUp(s):
        import collector; s.C = collector; s.dir = Path(tempfile.mkdtemp()); s.urls = []; s.arts = [dict(heading="Big order, \u20b9500 cr", summary="a\nb", article_link="L1", published_time=1757000551130)]
        s.c = u.Upstox("t"); s.down = set(); p = mock.patch.object(u, "_http", s.http); p.start(); s.addCleanup(p.stop)
    def http(s, req):
        x = urllib.parse.urlparse(req.full_url); q = dict(urllib.parse.parse_qsl(x.query)); s.urls.append((x.path, q)); s.assertEqual(req.get_method(), "GET")
        if x.path in s.down: raise TimeoutError("down")
        if x.path == "/v2/news": s.assertLessEqual(len(q["instrument_keys"].split(",")), 30); d = {KEY: s.arts} if KEY in q["instrument_keys"].split(",") else {}
        elif x.path == "/v2/option/chain": d = [dict(strike_price=26000, pcr=1.1)]
        else: d = {"NSE_INDEX:Nifty 50": dict(last_price=26000.5, ohlc={}, depth="big")}
        return json.dumps(dict(status="success", data=d)).encode()
    def col(s): c = s.C.Collector(s.c, {KEY: "X", **{f"K{i}": f"S{i}" for i in range(32)}}, s.dir, b.IST); c.load_seen(); return c
    def news(s):
        import csv
        with next(s.dir.glob("news-*.csv")).open(newline="", encoding="utf-8") as f: return list(csv.DictReader(f))
    def test_everything_saved_once(s):
        c = s.col(); c.step(0); c.step(10); s.assertEqual(c.saved, dict(news=1, options=1, indices=1)); s.assertEqual(sum(p == "/v2/news" for p, _ in s.urls), 2)
        c.step(61); s.assertEqual(c.saved["indices"], 2); r = s.news()[0]; s.assertEqual((r["symbol"], r["heading"], r["summary"], r["published"]), ("X", "Big order, \u20b9500 cr", "a\nb", "2025-09-04 21:12:31"))
        s.arts.append(dict(heading="Two", article_link="L2")); d = s.col(); d.step(0); s.assertEqual(d.saved["news"], 1); s.assertEqual([x["link"] for x in s.news()], ["L1", "L2"])
        with gzip.open(next(s.dir.glob("market-*")), "rt") as f: x = [json.loads(q) for q in f]
        s.assertEqual([q["kind"] for q in x], ["options", "indices", "indices", "options", "indices"]); s.assertEqual(x[0]["data"][0]["pcr"], 1.1)
    def test_one_source_down(s):
        s.down = {"/v2/news"}; c = s.col(); c.step(0); s.assertEqual(c.saved, dict(news=0, options=1, indices=1)); s.assertIn("news 1", c.summary()); s.down = set(); c.step(301); s.assertEqual(c.saved["news"], 1)
    def test_list_shape(s):
        with mock.patch.object(s.c, "_call", lambda *a: [{KEY: s.arts}]): s.assertEqual(s.c.news([KEY]), {KEY: s.arts})
    def test_thread_stops(s): c = s.col(); c.start(); time.sleep(.3); c.close(); s.assertFalse(c.thread.is_alive())


@unittest.skipUnless(HAVE, "needs numpy and pandas")
class StrongStocks(unittest.TestCase):
    TODAY = date(2026, 1, 5)
    class Api:
        def __init__(a, today): a.today, a.names, a.keys, a.split, a.locked, a.down, a.calls = today, {}, {}, {}, set(), False, 0
        def instruments(a, e):
            out = [(f"NSE_EQ|INE{i:03}", f"S{i:03}") for i in range(180)] + [("NSE_EQ|INF001", "LIQUIDBEES")] + [("NSE_EQ|INE900", "RELIANCE")]
            a.names = dict(out); a.keys = {v: k for k, v in out}; return [dict(instrument_token=k, tradingsymbol=v) for k, v in out]
        def price(a, sym, d):
            i = 90 if sym == "RELIANCE" else 0 if sym == "LIQUIDBEES" else int(sym[1:]); n = (d - date(2024, 1, 1)).days
            return 200 * (1 + (i - 90) * 1e-5) ** n * (1 + .004 * ((n * 7 + i) % 5 - 2)) / a.split.get(sym, 1)
        def daily(a, k, s, e):
            a.calls += 1
            if a.down: raise ConnectionError("down")
            ds = [s + timedelta(days=x) for x in range((e - s).days + 1)]; return [dict(date=datetime.combine(d, b.OPEN), close=a.price(a.names[k], d), volume=1e5 + int(k[-3:])) for d in ds if d.weekday() < 5]
        def raw_quotes(a, ks):
            t = str(int(datetime.combine(a.today, b.OPEN).replace(tzinfo=b.IST).timestamp() * 1000))
            return {k: dict(instrument_token=k, last_price=26000 if "INDEX" in k else a.price(a.names[k], a.today), volume=1e5, last_trade_time=t, upper_circuit_limit=1 if a.names.get(k) in a.locked else 1e9, lower_circuit_limit=0) for k in ks}
    def go(s, m, a, day):
        import momentum
        a.today = day
        class Now(datetime):
            @classmethod
            def now(c, tz=None): return datetime.combine(day, b.dtime(10, 10)).replace(tzinfo=tz)
        with mock.patch.object(momentum, "datetime", Now), mock.patch.object(momentum.time, "sleep"): return m.run(a, day)
    def new(s, d): import momentum; return momentum.Momentum(d, 100000, s.said.append, b.IST)
    def setUp(s): s.said = []; s.dir = Path(tempfile.mkdtemp()); s.a = s.Api(s.TODAY)
    def test_buys_strongest_ten_once(s):
        s.a.locked = {"S179"}; s.assertTrue(s.go(s.new(s.dir), s.a, s.TODAY)); m = s.new(s.dir); s.assertEqual(len(m.s["held"]), 10)
        s.assertNotIn("S179", m.s["held"]); s.assertNotIn("LIQUIDBEES", m.s["held"]); s.assertTrue(all(int(x[1:]) > 160 for x in m.s["held"]), m.s["held"])
        s.assertGreaterEqual(m.s["cash"], 0); s.assertLess(m.s["cash"], 6000); n = s.a.calls; s.go(m, s.a, date(2026, 1, 6)); s.assertEqual(s.a.calls, n)
        t = m.status(s.a); s.assertIn("The same money in Nifty: \u20b9100,000", t)
    def test_small_group(s):
        import momentum, numpy as np, pandas as pd
        ds = pd.bdate_range("2024-10-01", periods=330); g = np.random.default_rng(3)
        c = pd.DataFrame(100 * np.cumprod(1 + g.normal(0, .01, (330, 600)), 0), ds, [f"N{i:03}" for i in range(600)])
        t = pd.DataFrame(np.tile(np.arange(600, 0, -1) * 1e6, (330, 1)), ds, c.columns)
        big, small = momentum.rank(c, t), momentum.rank(c, t, 250, 500)
        s.assertEqual((set(big.index), set(small.index)), (set(c.columns[:200]), set(c.columns[250:500])))
    def test_both_kinds_share_one_download(s):
        import momentum
        with mock.patch.dict(momentum.KINDS, small=("Small strong stocks", "momentum_small_paper.json", 50, 150, .004)):
            m, n, prices = s.new(s.dir), momentum.Momentum(s.dir, 100000, s.said.append, b.IST, "small"), {}
            run, s.a.today = momentum.Momentum.run, s.TODAY
            with mock.patch.object(momentum.Momentum, "run", lambda x, a, d: run(x, a, d, prices)):
                s.go(m, s.a, s.TODAY); k = s.a.calls; s.go(n, s.a, s.TODAY); s.assertEqual(s.a.calls, k)
        s.assertNotEqual(m.file, n.file); s.assertEqual(len(n.s["held"]), 10); s.assertFalse(set(m.s["held"]) & set(n.s["held"]))
        s.assertGreaterEqual(n.s["cash"], 0); s.assertIn("Small strong stocks, monthly", s.said[-1]); s.assertIn("Small strong stocks since", n.status(s.a))
    def test_switches(s):
        k = lambda **q: [x.name for x in b.strong_stocks(b.Config(**q))]
        s.assertEqual(k(), ["Strong stocks", "Small strong stocks"]); s.assertEqual(k(momentum=False), ["Small strong stocks"]); s.assertEqual(k(momentum=False, momentum_small=False), [])
    def test_profit_screen(s):
        import profit
        m = s.new(s.dir); s.go(m, s.a, s.TODAY); x = next(iter(m.s["held"])); m.s["held"][x]["entry"] = 1.0
        (s.dir / "trades_paper-options.csv").write_text("date,time,symbol,side,qty,entry,exit,charges,net,reason\n2026-01-05,11:00:00,NIFTY 1 CE,BUY,65,100,120,24,1276,15:00\n")
        with mock.patch.object(b, "HERE", s.dir), mock.patch.object(b, "strong_stocks", lambda c: [m]): t = profit.report(b.Config(strategy="ai"), s.a, datetime(2026, 1, 5, 12))
        s.assertIn(x, t); s.assertIn("TOTAL after costs", t); s.assertIn("today +\u20b91,276 in 1 closed", t); s.assertIn("100.00 -> 120.00", t); s.assertIn("Intraday AI: today +\u20b90 in 0", t)
    def test_next_month_keeps_winners(s): m = s.new(s.dir); s.go(m, s.a, s.TODAY); h = set(m.s["held"]); s.go(m, s.a, date(2026, 2, 2)); s.assertEqual(set(m.s["held"]), h); s.assertIn("No changes", s.said[-1])
    def test_sells_dropout(s):
        m = s.new(s.dir); s.go(m, s.a, s.TODAY); h = m.s["held"]; x = next(iter(h)); h["S005"] = h.pop(x); h["S005"].update(ref_close=s.a.price("S005", date(2026, 1, 2)), ref_day="2026-01-02"); s.go(m, s.a, date(2026, 2, 2)); s.assertNotIn("S005", m.s["held"]); s.assertEqual(len(m.s["held"]), 10)
    def test_split(s):
        m = s.new(s.dir); s.go(m, s.a, s.TODAY); x = next(iter(m.s["held"])); q = m.s["held"][x]["qty"]; s.a.split[x] = 5; s.go(m, s.a, date(2026, 2, 2)); s.assertEqual(m.s["held"][x]["qty"], q * 5); s.assertIn("split or bonus", " ".join(s.said))
    def test_holiday_and_failure_change_nothing(s):
        m = s.new(s.dir); s.a.down = True
        with s.assertRaises(RuntimeError): s.go(m, s.a, s.TODAY)
        s.assertEqual((m.s["held"], m.s["month"]), ({}, "")); s.a.down = False
        import momentum
        with mock.patch.object(momentum.Momentum, "live", lambda *a: {}): s.assertFalse(m.run(s.a, s.TODAY))


@unittest.skipUnless(HAVE, "needs numpy and pandas")
class Options(unittest.TestCase):
    """A fake market: Nifty moves on a fixed path and a CE or PE is worth 100 plus half the move."""
    DAY = date(2026, 1, 7)      # a Wednesday
    def setUp(s):
        import options_ai
        s.O, s.said, s.dir = options_ai, [], Path(tempfile.mkdtemp()); s.o = s.new(); s.spot, s.now, s.wide, s.expires, s.late = 26000.0, None, 0.5, date(2026, 1, 13), False
        s.guess = {}; s.asked = []
    def new(s): return s.O.OptionsAI(s.dir, b.HERE / "options_model.json", s.said.append, b.IST)
    def at(s, h, m, sec=8): s.now = datetime.combine(s.DAY, b.dtime(h, m, sec)); return s.now
    def historical_data(s, key, a, z, i):
        out, d = [], a.date()
        while d <= z.date():
            if d.weekday() < 5:
                p = 26000 + 40 * math.sin(d.toordinal())
                for n in range(75):
                    t = datetime.combine(d, b.OPEN) + timedelta(minutes=5 * n)
                    if d == s.DAY and t + timedelta(minutes=10 * s.late) > s.now: break
                    q = p + 30 * math.sin(n / 7); out.append(dict(date=t.replace(tzinfo=b.IST), open=p, high=max(p, q) + 3, low=min(p, q) - 3, close=q)); p = q
            d += timedelta(days=1)
        return out
    def option_chain(s, key, which):
        s.asked.append(which); ex = s.expires if which != "next_week" else s.expires + timedelta(days=7)
        def leg(k, side):
            v = max(100 + (1 if side == "CE" else -1) * (s.spot - 26000) / 2 + (26000 - k) / 2 * (1 if side == "CE" else -1), 1)
            return dict(instrument_key=f"{k}{side}", market_data=dict(ltp=v, ask_price=v + s.wide / 2, bid_price=v - s.wide / 2))
        return [dict(expiry=str(ex), strike_price=float(k), underlying_spot_price=s.spot, call_options=leg(k, "CE"), put_options=leg(k, "PE")) for k in range(25800, 26250, 50)]
    def go(s, ce, pe): s.o.estimate = lambda x: (ce, pe); return s.o.decide(s, s.now)
    def rows(s):
        import csv
        with s.o.trades.open() as f: return list(csv.DictReader(f))
    def test_costs(s): s.assertAlmostEqual(s.O.option_charges(150, 160), 71.44, 1); s.assertAlmostEqual(s.O.option_charges(150, 160, order=0), 24.24, 1); s.assertEqual(s.o.order, 0)
    def test_buys_keeps_switches_and_sells(s):
        s.at(10, 0); s.assertTrue(s.go(50, 71)); s.assertIsNone(s.o.pos)
        s.at(10, 30); s.go(200, 10); s.assertEqual((s.o.pos["name"], s.o.pos["entry"]), ("NIFTY 26000 CE", 100.25)); s.assertTrue(s.o.decide(s, s.now)); s.assertEqual(len(s.o.done), 2)
        s.spot = 26040; s.at(11, 0); s.go(5, 60); s.assertEqual(s.o.pos["side"], "CE")
        s.at(11, 30); s.go(5, 90); r = s.rows()[0]; s.assertEqual((r["reason"], float(r["exit"])), ("the AI switched", 119.75)); s.assertAlmostEqual(float(r["net"]), 19.5 * 65 - s.O.option_charges(100.25, 119.75, order=0), 1)
        s.assertEqual(s.o.pos["name"], "NIFTY 26050 PE"); s.at(12, 0); s.go(-5, -1); s.assertIsNone(s.o.pos); s.assertEqual(s.rows()[1]["reason"], "the AI no longer likes it")
        s.assertIn("2 trades", s.o.status()); s.assertIn("sold 119.75", s.o.status())
    def test_safety_stop_and_close(s):
        s.at(10, 0); s.go(200, 0); s.spot = 25962; s.at(10, 5); s.o.watch(s, s.now); s.assertTrue(s.o.pos); s.spot = 25950; s.o.watch(s, s.now); s.assertIsNone(s.o.pos); s.assertEqual(s.rows()[0]["reason"], "safety stop")
        s.at(13, 30); s.go(0, 200); s.at(14, 59); s.o.watch(s, s.now); s.assertTrue(s.o.pos); s.at(15, 0); s.o.watch(s, s.now); s.assertEqual(s.rows()[1]["reason"], "15:00")
    def test_manual_stop_and_restart(s):
        s.at(10, 0); s.go(200, 0); s.o = s.new(); s.assertEqual(s.o.pos["side"], "CE"); s.o.watch(s, s.now, stopped=True); s.assertEqual(s.rows()[0]["reason"], "manual stop"); s.assertIsNone(s.new().pos)
        s.at(10, 30); s.go(200, 0); s.o.watch(s, s.now + timedelta(days=1)); s.assertIn("was off", s.rows()[1]["reason"])
    def test_waits_for_candle(s): s.late = True; s.at(10, 0); s.assertFalse(s.go(200, 0)); s.assertIsNone(s.o.pos); s.late = False; s.assertTrue(s.go(200, 0)); s.assertTrue(s.o.pos)
    def test_month_end_week(s):
        f = s.option_chain; s.option_chain = lambda k, w: [] if w == "current_week" else [dict(r, expiry="2026-01-20") for r in f(k, w)] if w == "next_week" else f(k, w)
        self_rows = s.o.chain(s, s.DAY); s.assertEqual(self_rows[0]["expiry"], "2026-01-13")
    def test_sleep_message(s):
        t = lambda h, m, d=7: datetime(2026, 1, d, h, m)
        s.assertIn("asleep from 13:20 to 14:10", b.slept(t(13, 20), t(14, 10))); s.assertEqual((b.slept(t(13, 20), t(13, 21)), b.slept(t(16, 0), t(18, 0)), b.slept(t(12, 0, 10), t(18, 0, 10))), ("", "", ""))
    def test_skips_expiry_day_and_wide_prices(s):
        s.expires = s.DAY; s.at(10, 0); s.go(200, 0); s.assertEqual(s.o.pos["expiry"], "2026-01-14"); s.o.watch(s, s.now, stopped=True); s.wide = 9; s.at(10, 30); s.go(200, 0); s.assertIsNone(s.o.pos)
    def test_capital_protection(s):
        s.o.trades.write_text("date,time,symbol,side,qty,entry,exit,charges,net,reason\n2026-01-06,15:00:00,NIFTY 1 CE,BUY,65,400,90,70,-20100,x\n"); s.at(10, 0); s.go(200, 0); s.assertIsNone(s.o.pos); s.assertIn("takes no more trades", s.o.status())
    def test_real_model_runs(s): s.at(10, 0); s.assertTrue(s.o.decide(s, s.now)); s.assertGreaterEqual(len(s.o.days), 30)


class Weekly(unittest.TestCase):
    def test_report(s):
        d = Path(tempfile.mkdtemp()); cfg = b.Config(strategy="ai")
        with mock.patch.object(b, "HERE", d):
            s.assertIn("no trades", b.weekly_report(cfg, "paper", date(2026, 1, 9)))
            rows = [("2026-01-02", 100, 50), ("2026-01-05", 300, 85), ("2026-01-09", -200, 85)]
            with b.trades_file(d, "paper", cfg).open("w", newline="") as f:
                f.write("date,time,symbol,side,qty,entry,exit,charges,net,reason\n"); [f.write(f"{x},15:00,X,BUY,80,500,500,{c},{n},square-off\n") for x, n, c in rows]
            t = b.weekly_report(cfg, "paper", date(2026, 1, 9))
        s.assertIn("This week: 2 trades, 1 won\n  Before fees +\u20b9270, fees \u20b9170\n  Result +\u20b9100", t); s.assertIn("Since the start: 3 trades, 2 won", t); s.assertIn("3 of 50", t); s.assertIn("with zero brokerage", t)
        with mock.patch.object(b, "HERE", d): z = b.weekly_report(b.Config(strategy="ai", brokerage_pct=0), "paper", date(2026, 1, 9))
        s.assertIn("with Upstox brokerage", z)
        c = b.Config(brokerage_pct=0); s.assertAlmostEqual(b.charges(c, "BUY", 80, 500) + b.charges(c, "SELL", 80, 500), 14.2, 1)


class AI(unittest.TestCase):
    def lessons(s, seed, edge, n=250):
        r = random.Random(seed); out = []
        for d in range(n):
            for _ in range(10):
                x = [r.gauss(0, 1) for _ in learner.NAMES]
                out.append(dict(day=str(date(2025, 1, 1) + timedelta(days=d)), x=x, r=-.15 + edge * x[3] + r.gauss(0, 1)))
        return out
    def test_finds_real_pattern(s):
        m = learner.learn(s.lessons(1, .4)); s.assertTrue(m["approved"], m["why"]); s.assertEqual(m["top"][0][0], learner.NAMES[3])
    def test_rejects_noise(s): s.assertLessEqual(sum(learner.learn(s.lessons(i, 0))["approved"] for i in range(10)), 0)
    def test_needs_data(s): s.assertFalse(learner.learn(s.lessons(1, .4, 20))["approved"])
    def test_features_flip_for_shorts(s):
        up = b.synthetic_day(date(2025, 1, 1), 5, 500)[:30]
        dn = [b.Candle(c.start, 1000 - c.open, 1000 - c.low, 1000 - c.high, 1000 - c.close, c.volume) for c in up]
        for n, p, q in zip(learner.NAMES, learner.features(up, "BUY"), learner.features(dn, "SELL")):
            if n not in ("long or short", "opening range width", "volatility (ATR)", "move since open"): s.assertAlmostEqual(p, q, 6, n)
    def test_skip_blocks_trade(s):
        cfg = b.Config(); day = date(2025, 1, 1)
        for sd in range(20):
            bars = {x: b.synthetic_day(day, sd * 100 + i, 500) for i, x in enumerate(cfg.symbols)}
            s.assertEqual(b.run_day(cfg, bars, judge=lambda *a: (False, "")).entries, 0)
    def test_gate(s):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(b, "MODEL_FILE", Path(d) / "m"):
            c = b.Config(); s.assertFalse(b.load_ai(c)[1])
            r = learner.learn(s.lessons(1, .4)); r.update(trained=str(b.now_ist().date()), rules_used=b.rules_id(c))
            b.MODEL_FILE.write_text(json.dumps(r)); s.assertTrue(b.load_ai(c)[1])
            s.assertFalse(b.load_ai(b.Config(target1_r=2))[1]); s.assertFalse(b.load_ai(b.Config(ai="off"))[1])
            r["trained"] = "2025-01-01"; b.MODEL_FILE.write_text(json.dumps(r)); s.assertFalse(b.load_ai(c)[1])


class Sim(unittest.TestCase):
    def test_many_days(s):
        cfg = b.Config(strategy="breakout")
        n = 0
        for d in range(150):
            day = date(2025, 1, 1) + timedelta(days=d)
            e = b.run_day(cfg, {x: b.synthetic_day(day, d * 100 + i, 400 + 350 * i) for i, x in enumerate(cfg.symbols)})
            s.assertEqual(e.pos, {}); s.assertLessEqual(e.entries, cfg.max_trades_per_day)
            s.assertAlmostEqual(e.realised, sum(t["net"] for t in e.trades), delta=.2)
            s.assertGreater(e.realised, -cfg.capital * .025); n += e.entries
            for t in e.trades: s.assertLessEqual(t["time"], "15:00:00")
        s.assertGreater(n, 50)
    def test_no_lookahead(s):
        cfg = b.Config(strategy="breakout"); day = date(2025, 1, 1)
        bars = {x: b.synthetic_day(day, 7 + i, 500) for i, x in enumerate(cfg.symbols)}
        full = b.run_day(cfg, bars).trades
        cut = b.run_day(cfg, {k: v[:200] for k, v in bars.items()}).trades
        end = "12:34:00"
        s.assertEqual([t for t in full if t["time"] < end], [t for t in cut if t["time"] < end])
    def test_late_tick(s):
        d = b.SymbolData(b.Config(strategy="breakout")); d.add(T, 1, 1); d.close_due(T + timedelta(minutes=5)); d.add(T + timedelta(minutes=4), 2, 1)
        s.assertEqual((len(d.candles), d.current, d.candles[0].volume), (1, None, 2))
    def test_charges(s):  # 25,000 buy + sell, by hand: 40 + 1.535 + .05 + 7.485 GST + 6.25 + .75
        c = b.Config(); s.assertAlmostEqual(b.charges(c, "BUY", 100, 250) + b.charges(c, "SELL", 100, 250), 56.07, 2)


if __name__ == "__main__":
    unittest.main()
