"""Learns from past breakouts which ones were worth taking.

Each past breakout becomes one lesson: the indicators at that moment, and what
the trade then made or lost after charges, in R (1R = the amount risked).
The model is a ridge regression: with a few thousand lessons, bigger models
mostly memorise noise. It is judged only on days later than those it learned from.
Standard library only."""
from __future__ import annotations

import math
import statistics as st

NAMES = ["RSI", "EMA 9/21 trend", "MACD momentum", "distance from VWAP", "breakout strength",
         "opening range width", "volatility (ATR)", "volume surge", "candle body",
         "close within candle", "last 3 candles", "time of day", "move since open",
         "long or short", "Bollinger position", "trend smoothness"]
RIDGE, WARMUP, FOLDS, MIN_DAYS = 50.0, 0.4, 8, 40


def _ema(xs, n):
    out, k = [xs[0]], 2 / (n + 1)
    for x in xs[1:]:
        out.append(out[-1] + k * (x - out[-1]))
    return out


def features(cs, side: str) -> list:
    """Indicators from completed candles only, flipped for shorts so + always means 'with us'."""
    g = 1 if side == "BUY" else -1
    closes = [c.close for c in cs]
    last, px = cs[-1], closes[-1]
    atr = st.fmean(c.high - c.low for c in cs[-14:]) or px * 1e-4
    moves = [b - a for a, b in zip(closes, closes[1:])][-14:]
    up, down = sum(m for m in moves if m > 0), -sum(m for m in moves if m < 0)
    rsi = 100 * up / (up + down) if up + down else 50
    macd = [a - b for a, b in zip(_ema(closes, 12), _ema(closes, 26))]
    vol = sum(c.volume for c in cs) or 1
    vwap = sum((c.high + c.low + c.close) / 3 * c.volume for c in cs) / vol
    rng = cs[:3]
    hi, lo = max(c.high for c in rng), min(c.low for c in rng)
    span = (last.high - last.low) or atr
    w = closes[-20:]
    sd = st.pstdev(w) or atr
    med = st.median(c.volume for c in cs[:-1]) or 1
    return [
        g * (rsi - 50) / 50,
        g * (_ema(closes, 9)[-1] - _ema(closes, 21)[-1]) / atr,
        g * (macd[-1] - _ema(macd, 9)[-1]) / atr,
        g * (px - vwap) / atr,
        g * (px - (hi if g > 0 else lo)) / atr,
        (hi - lo) / px * 100,
        atr / px * 100,
        math.log(max(last.volume, 1) / med),
        g * (last.close - last.open) / span,
        ((last.close - last.low) if g > 0 else (last.high - last.close)) / span,
        g * sum((c.close > c.open) - (c.close < c.open) for c in cs[-3:]) / 3,
        len(cs) / 75,
        g * (px - cs[0].open) / px * 100,
        g,
        g * (px - st.fmean(w)) / sd,
        abs(closes[-1] - closes[0]) / (sum(abs(b - a) for a, b in zip(closes, closes[1:])) or 1),
    ]


def _solve(a, b):
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(m[r][i]))
        m[i], m[p] = m[p], m[i]
        for r in range(i + 1, n):
            f = m[r][i] / m[i][i]
            for c in range(i, n + 1):
                m[r][c] -= f * m[i][c]
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (m[i][n] - sum(m[i][c] * x[c] for c in range(i + 1, n))) / m[i][i]
    return x


def _scale(x, mean, sd):
    return [max(-4.0, min(4.0, (v - m) / s)) for v, m, s in zip(x, mean, sd)]


def fit(lessons) -> dict:
    xs = [l["x"] for l in lessons]
    cols = list(zip(*xs))
    mean, sd = [st.fmean(c) for c in cols], [st.pstdev(c) or 1.0 for c in cols]
    z = [_scale(x, mean, sd) for x in xs]
    y = [max(-2.0, min(3.0, l["r"])) for l in lessons]
    base, k = st.fmean(y), len(mean)
    a = [[sum(r[i] * r[j] for r in z) + (RIDGE if i == j else 0) for j in range(k)] for i in range(k)]
    return dict(mean=mean, sd=sd, base=base,
                w=_solve(a, [sum(r[i] * (t - base) for r, t in zip(z, y)) for i in range(k)]))


def score(model, x) -> float:
    """Expected result of this trade in R, after charges."""
    return model["base"] + sum(w * v for w, v in zip(model["w"], _scale(x, model["mean"], model["sd"])))


def _judge(rows) -> dict:
    """Trades on one day move together, so certainty is measured across days."""
    days: dict = {}
    for l in rows:
        days.setdefault(l["day"], []).append(l["r"])
    d = [st.fmean(v) for v in days.values()]
    t = st.fmean(d) / (st.stdev(d) / len(d) ** .5) if len(d) > 2 and st.stdev(d) else 0.0
    return dict(trades=len(rows), days=len(d), avg_r=st.fmean(l["r"] for l in rows) if rows else 0.0,
                wins=sum(l["r"] > 0 for l in rows) / len(rows) if rows else 0.0, t=t)


def learn(lessons) -> dict:
    """Walk forward: learn on earlier days, take the test on the next block, repeat."""
    lessons = sorted(lessons, key=lambda l: l["day"])
    days = sorted({l["day"] for l in lessons})
    if len(lessons) < 300 or len(days) < 100:
        return dict(approved=False, why=f"only {len(lessons)} past breakouts on {len(days)} days; "
                                        "needs 300 on 100 days")
    start = int(len(days) * WARMUP)
    cuts = [start + (len(days) - start) * i // FOLDS for i in range(FOLDS + 1)]
    unseen, taken = [], []
    for a, b in zip(cuts, cuts[1:]):
        train = [l for l in lessons if l["day"] < days[a]]
        test = [l for l in lessons if days[a] <= l["day"] <= days[b - 1]]
        if len(train) < 100 or not test:
            continue
        m = fit(train)
        unseen += test
        taken += [l for l in test if score(m, l["x"]) > 0]
    rules, ai = _judge(unseen), _judge(taken)
    why = ("too few trades passed the filter" if ai["days"] < MIN_DAYS else
           "it lost money on unseen days" if ai["avg_r"] <= 0 else
           "it was no better than the plain rules" if ai["avg_r"] <= rules["avg_r"] else
           "its profit on unseen days could easily be luck" if ai["t"] < 2 else "")
    m = fit(lessons)
    top = sorted(zip(NAMES, m["w"]), key=lambda p: -abs(p[1]))[:4]
    return dict(approved=not why, why=why, rules=rules, ai=ai, model=m, lessons=len(lessons),
                first=days[0], last=days[-1], top=[[n, round(w, 3)] for n, w in top])


def summary(r: dict) -> str:
    if "ai" not in r:
        return "AI not ready: " + r["why"]
    line = lambda n, s: (f"{n}: {s['trades']} trades, {s['wins']:.0%} won, "
                         f"average {s['avg_r']:+.2f}R after charges")
    return "\n".join([
        f"AI studied {r['lessons']} past breakouts, {r['first']} to {r['last']}.",
        "On days it had not seen:", "  " + line("Plain rules", r["rules"]),
        "  " + line("With AI", r["ai"]),
        "Mattered most: " + ", ".join(n for n, _ in r["top"]),
        "RESULT: passed. The AI now decides which breakouts to trade." if r["approved"]
        else f"RESULT: not passed, {r['why']}. The AI only watches for now."])
