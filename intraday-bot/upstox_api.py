"""Upstox connection. Offers the same methods the bot uses on Zerodha's client,
so the trading engine and its safety checks are identical for both brokers.
Uses only the Python standard library."""
from __future__ import annotations

import gzip
import json
import logging
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
API, ORDERS = "https://api.upstox.com", "https://api-hft.upstox.com"
INSTRUMENTS = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
UA = {"User-Agent": "intraday-bot/1.0", "Accept": "application/json"}
log = logging.getLogger("bot")


# The engine treats these two as "definitely refused". Anything else is unclear.
class InputException(Exception):
    pass


class TokenException(Exception):
    pass


def _http(req) -> bytes:
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read()


def _raise(e: urllib.error.HTTPError):
    try:
        errs = json.loads(e.read()).get("errors") or [{}]
        msg = f"{errs[0].get('errorCode') or errs[0].get('error_code') or e.code}: " \
              f"{errs[0].get('message') or 'refused'}"
    except Exception:
        msg = f"HTTP {e.code}"
    if e.code in (401, 403):
        raise TokenException(msg) from None
    if 400 <= e.code < 500 and e.code != 408:
        raise InputException(msg) from None
    raise ConnectionError(msg) from None


def login_url(key: str, redirect: str) -> str:
    return f"{API}/v2/login/authorization/dialog?" + urllib.parse.urlencode(
        dict(response_type="code", client_id=key, redirect_uri=redirect))


def exchange_code(code: str, key: str, secret: str, redirect: str) -> str:
    body = urllib.parse.urlencode(dict(code=code, client_id=key, client_secret=secret,
                                       redirect_uri=redirect, grant_type="authorization_code"))
    req = urllib.request.Request(
        f"{API}/v2/login/authorization/token", body.encode(),
        {**UA, "Content-Type": "application/x-www-form-urlencoded"}, method="POST")
    try:
        return json.loads(_http(req))["access_token"]
    except urllib.error.HTTPError as e:
        _raise(e)


class Upstox:
    def __init__(self, token: str, algo_name: str = ""):
        self.token, self.algo = token, algo_name
        self.names: dict = {}       # instrument key -> symbol
        self.keys: dict = {}        # symbol -> instrument key
        self.recorder = None        # see recorder.py

    def _call(self, method, url, body=None):
        head = {**UA, "Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        if self.algo and url.startswith(ORDERS):
            head["X-Algo-Name"] = self.algo
        data = json.dumps(body).encode() if body is not None else None
        try:
            out = json.loads(_http(urllib.request.Request(url, data, head, method=method)))
        except urllib.error.HTTPError as e:
            _raise(e)
        if isinstance(out, dict):
            if out.get("status") != "success":
                raise ConnectionError(f"unexpected reply: {out.get('status')}")
            return out.get("data")
        return out

    # instruments and prices ----------------------------------------------
    def instruments(self, exchange="NSE"):
        raw = json.loads(gzip.decompress(_http(urllib.request.Request(INSTRUMENTS, headers=UA))))
        out = []
        for i in raw:
            if i.get("segment") == "NSE_EQ" and i.get("instrument_type") == "EQ":
                t = float(i["tick_size"])
                t = t / 100 if t >= 1 else t        # this file gives paise
                out.append(dict(tradingsymbol=i["trading_symbol"], tick_size=t,
                                instrument_token=i["instrument_key"]))
                self.names[i["instrument_key"]] = i["trading_symbol"]
                self.keys[i["trading_symbol"]] = i["instrument_key"]
        return out

    def quotes(self, tokens) -> list:
        q = urllib.parse.urlencode({"instrument_key": ",".join(tokens)})
        out = []
        for v in (self._call("GET", f"{API}/v3/market-quote/quotes?{q}") or {}).values():
            if not v.get("last_price") or not int(v.get("last_trade_time") or 0):
                continue
            if self.recorder:
                self.recorder.add(self.names.get(v["instrument_token"], v["instrument_token"]), v)
            out.append(dict(
                instrument_token=v["instrument_token"], last_price=round(float(v["last_price"]), 2),
                volume_traded=int(v.get("volume") or 0),
                exchange_timestamp=datetime.fromtimestamp(int(v["last_trade_time"]) / 1000, IST)))
        return out

    def raw_quotes(self, keys) -> dict:
        q = urllib.parse.urlencode({"instrument_key": ",".join(keys)})
        return self._call("GET", f"{API}/v3/market-quote/quotes?{q}") or {}

    def news(self, keys, page=1) -> dict:
        """instrument key -> articles of the last 7 days. At most 30 keys."""
        q = urllib.parse.urlencode(dict(category="instrument_keys", instrument_keys=",".join(keys),
                                        page_number=page, page_size=100))
        data = self._call("GET", f"{API}/v2/news?{q}") or {}
        if isinstance(data, list):      # the docs describe both shapes
            merged: dict = {}
            for part in data:
                for k, rows in (part or {}).items():
                    if isinstance(rows, list):
                        merged.setdefault(k, []).extend(rows)
            data = merged
        return data

    def option_chain(self, key, expiry) -> list:
        q = urllib.parse.urlencode({"instrument_key": key, "expiry_date": expiry})
        return self._call("GET", f"{API}/v2/option/chain?{q}") or []

    def ltp(self, names):
        got = self.quotes([self.keys[n.split(":", 1)[1]] for n in names])
        return {f"NSE:{self.names[q['instrument_token']]}": q for q in got}

    def historical_data(self, token, start, end, interval):
        n = interval.replace("minute", "") or "1"
        key = urllib.parse.quote(token, safe="")
        if start.date() == datetime.now(IST).date():
            path = f"intraday/{key}/minutes/{n}"
        else:
            path = f"{key}/minutes/{n}/{end:%Y-%m-%d}/{start:%Y-%m-%d}"
        rows = (self._call("GET", f"{API}/v3/historical-candle/{path}") or {}).get("candles") or []
        out = [dict(date=datetime.fromisoformat(r[0]), open=r[1], high=r[2], low=r[3],
                    close=r[4], volume=r[5]) for r in rows]
        return sorted(out, key=lambda r: r["date"])

    def daily(self, token, start, end) -> list:
        key = urllib.parse.quote(token, safe="")
        url = f"{API}/v3/historical-candle/{key}/days/1/{end:%Y-%m-%d}/{start:%Y-%m-%d}"
        rows = (self._call("GET", url) or {}).get("candles") or []
        return [dict(date=datetime.fromisoformat(r[0]), close=float(r[4]), volume=float(r[5] or 0))
                for r in rows]

    # orders --------------------------------------------------------------
    @staticmethod
    def _order(o: dict) -> dict:
        s = str(o.get("status") or "").upper()
        if s == "CANCELLED AFTER MARKET ORDER":
            s = "CANCELLED"
        elif s in ("MODIFIED", "NOT MODIFIED", "NOT CANCELLED"):    # still working
            waiting = o.get("order_type") == "SL" and not o.get("filled_quantity")
            s = "TRIGGER PENDING" if waiting else "OPEN"
        return {**o, "status": s}

    def _named(self, o):
        o = self._order(o)
        o["tradingsymbol"] = self.names.get(o.get("instrument_token"), o.get("trading_symbol"))
        return o

    def orders(self):
        return [self._named(o) for o in self._call("GET", f"{API}/v2/order/retrieve-all") or []]

    def order_history(self, order_id):
        q = urllib.parse.urlencode({"order_id": order_id})
        return [self._named(self._call("GET", f"{API}/v2/order/details?{q}"))]

    def place_order(self, *, tradingsymbol, transaction_type, quantity, order_type, price, tag,
                    trigger_price=0, validity="DAY", variety=None, exchange=None, product=None):
        ids = self._call("POST", f"{ORDERS}/v3/order/place", dict(
            quantity=quantity, product="D" if product == "CNC" else "I", validity=validity, price=price, tag=tag,
            instrument_token=self.keys[tradingsymbol], order_type=order_type,
            transaction_type=transaction_type, disclosed_quantity=0,
            trigger_price=trigger_price, is_amo=False, slice=False))["order_ids"]
        if len(ids) != 1:
            raise ConnectionError(f"expected one order id, got {len(ids)}")
        return ids[0]

    def modify_order(self, *, order_id, quantity, order_type, price, trigger_price, variety=None):
        self._call("PUT", f"{ORDERS}/v3/order/modify", dict(
            order_id=order_id, quantity=quantity, validity="DAY", price=price,
            order_type=order_type, trigger_price=trigger_price))

    def cancel_order(self, *, order_id, variety=None):
        q = urllib.parse.urlencode({"order_id": order_id})
        self._call("DELETE", f"{ORDERS}/v3/order/cancel?{q}")

    def positions(self):
        out = []
        for p in self._call("GET", f"{API}/v2/portfolio/short-term-positions") or []:
            if p.get("product") != "I" or p.get("instrument_token") not in self.names:
                continue
            # The docs do not say how a short is signed, so take it from buys minus sells.
            net = int(p.get("day_buy_quantity") or 0) - int(p.get("day_sell_quantity") or 0)
            q = int(p.get("quantity") or 0)
            if abs(net) != abs(q):
                raise ConnectionError(f"unclear position for {p.get('trading_symbol')}")
            out.append(dict(tradingsymbol=self.names[p["instrument_token"]], quantity=net,
                            product="MIS", exchange="NSE"))
        return {"net": out}


class PollFeed:
    """Asks for all prices once a second and passes on the ones that changed."""

    def __init__(self, api: Upstox, tokens, on_ticks, every=1.0):
        self.api, self.tokens, self.on_ticks, self.every = api, list(tokens), on_ticks, every
        self.last: dict = {}
        self.stop = threading.Event()

    def once(self):
        new = []
        for q in self.api.quotes(self.tokens):
            mark = (q["exchange_timestamp"], q["last_price"], q["volume_traded"])
            if self.last.get(q["instrument_token"]) != mark:
                self.last[q["instrument_token"]] = mark
                new.append(q)
        if new:
            self.on_ticks(new)

    def _run(self):
        fails = 0
        while not self.stop.is_set():
            try:
                self.once()
                fails = 0
            except Exception as e:
                fails += 1
                if fails in (1, 10) or fails % 60 == 0:
                    log.warning("Price request failed (%s times): %s", fails, e)
            self.stop.wait(self.every * min(max(fails, 1), 5))

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def close(self):
        self.stop.set()
