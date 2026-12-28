"""Shows today's paper profit or loss. Only reads: safe while the bot is running."""
import csv
import logging
import sys

import intraday_bot as b


def money(v):
    return f"{'+' if v >= 0 else '-'}\u20b9{abs(v):,.0f}"


def report(cfg, api, now) -> str:
    out = [f"PAPER PROFIT AND LOSS, {now:%a %d %b %H:%M} (pretend money)"]
    for m in b.strong_stocks(cfg):
        s = m.s
        if not s["started"]:
            out += ["", f"{m.name}: nothing bought yet"]
            continue
        if not api.keys:
            api.instruments("NSE")
        px = {api.names.get(v.get("instrument_token")): float(v.get("last_price") or 0)
              for v in api.raw_quotes([api.keys[x] for x in s["held"] if x in api.keys]).values()}
        out += ["", m.name, f"  {'Share':<12}{'Qty':>5}{'Bought':>10}{'Now':>10}{'Result':>10}"]
        value = s["cash"]
        for x, h in s["held"].items():
            p = px.get(x) or h["entry"]
            value += h["qty"] * p
            out.append(f"  {x:<12}{h['qty']:>5}{h['entry']:>10.2f}{p:>10.2f}{money(h['qty'] * (p - h['entry'])):>10}"
                       + ("" if px.get(x) else "  no price"))
        out.append(f"  TOTAL after costs: {money(value - s['budget'])} on \u20b9{s['budget']:,.0f}")
        n = m.nifty(api)
        if n and s["nifty"]:
            out.append(f"  Same money in Nifty: {money(s['budget'] * (n / s['nifty'] - 1))}")
    day = str(now.date())
    for name, file in (("Intraday AI", b.trades_file(b.HERE, "paper", cfg)),
                       ("Direct Statistics", b.trades_file(b.HERE, b.DIRECT, cfg)),
                       ("Nifty CE/PE", b.HERE / "trades_paper-options.csv")):
        rows = []
        if file.exists():
            with file.open() as fh:
                rows = list(csv.DictReader(fh))
        today = [r for r in rows if r["date"] == day]
        out += ["", f"{name}: today {money(sum(float(r['net']) for r in today))} in {len(today)} closed trades, "
                    f"since start {money(sum(float(r['net']) for r in rows))} in {len(rows)}"]
        out += [f"  {r['side']} {r['qty']} {r['symbol']} {float(r['entry']):.2f} -> {float(r['exit']):.2f} "
                f"({r['reason']}): {money(float(r['net']))}" for r in today]
    return "\n".join(out)


if __name__ == "__main__":
    for o in (sys.stdout, sys.stderr):
        if hasattr(o, "reconfigure"):
            o.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.WARNING)
    b.load_env(b.HERE / "bot.env")
    c = b.Config.load(b.HERE / "config.json")
    text = report(c, b.broker_client(c, trading=False), b.now_ist())
    (b.HERE / "profit.txt").write_text(text, encoding="utf-8")
    print(text)
