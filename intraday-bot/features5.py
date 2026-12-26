"""Turns 5-minute candles into about 70 indicators. The same code is used for training
and for live trading. Rows are candles 9:15-15:00 (69 a day), columns are stocks.
Every value uses only candles that had already finished."""
import numpy as np
import pandas as pd

B = 69                                      # candles a day
TIMES = [8, 14, 20, 26, 32, 38, 44, 50]     # decision candles: 10:00, 10:30 ... 13:30


def adjust(o, h, l, c):
    """Remove splits and bonuses, so old and new prices are comparable. Arrays day x candle x stock."""
    o, h, l, c = (np.where(a > 0, a, np.nan) for a in (o, h, l, c))     # a price of 0 is a data error
    last = pd.DataFrame(c.reshape(-1, c.shape[2])).ffill().values.reshape(c.shape)[:, -1]
    pc = np.vstack([np.full((1, c.shape[2]), np.nan), last[:-1]])
    with np.errstate(all="ignore"):
        gap = o[:, 0] / pc - 1
        ok = np.abs(gap) < .12
        f = np.cumprod(np.where(np.isfinite(gap) & ~ok, pc / o[:, 0], 1.), 0)[:, None, :]
    return o * f, h * f, l * f, c * f, ok


def build(o, h, l, c, v, last_only=False):
    """dict name -> array (day x 8 decision times x stock), or for last_only the newest candle's row."""
    nD, _, S = c.shape
    fl = lambda a: pd.DataFrame(a.reshape(-1, S)).ffill().astype("float64")
    O, H, L, C, V = map(fl, (o, h, l, c, v))
    n = len(C)
    ema = lambda x, k: x.ewm(span=k, adjust=False).mean()
    wil = lambda x, k: x.ewm(alpha=1 / k, adjust=False).mean()
    ma = lambda x, k: x.rolling(k, min_periods=k // 2).mean()
    sd = lambda x, k: x.rolling(k, min_periods=k // 2).std()
    hi = lambda x, k: x.rolling(k, min_periods=k // 2).max()
    lo = lambda x, k: x.rolling(k, min_periods=k // 2).min()
    F = {}
    tod = np.tile(np.arange(B), nD)[:n]
    lp = np.log(C); r = lp.diff().fillna(0)
    s1 = sd(r, 690) + 1e-6                              # normal size of one candle's move
    tr = np.maximum(H, C.shift()) - np.minimum(L, C.shift()); atr = wil(tr, 14)
    # classic indicators
    def rsi(k):
        d = C.diff(); u = wil(d.clip(lower=0), k); w = wil(-d.clip(upper=0), k); return u / (u + w + 1e-9) - .5
    F["rsi14"], F["rsi2"] = rsi(14), rsi(2)
    F["boll"] = (C - ma(C, 20)) / (sd(C, 20) + 1e-9); F["bollwidth"] = sd(C, 20) / C / s1
    F["ema9_21"] = (ema(C, 9) - ema(C, 21)) / atr; F["ema200"] = (C - ema(C, 200)) / atr
    m = ema(C, 12) - ema(C, 26); F["macd"] = (m - ema(m, 9)) / atr
    F["stoch"] = (C - lo(L, 14)) / (hi(H, 14) - lo(L, 14) + 1e-9); F["donch"] = (C - lo(L, 69)) / (hi(H, 69) - lo(L, 69) + 1e-9)
    up, dn = H.diff(), -L.diff(); P = wil(up.where((up > dn) & (up > 0), 0), 14); M = wil(dn.where((dn > up) & (dn > 0), 0), 14)
    F["di"] = (P - M) / (P + M + 1e-9); F["adx"] = wil(F["di"].abs(), 14)
    F["ichimoku"] = ((hi(H, 9) + lo(L, 9)) - (hi(H, 26) + lo(L, 26))) / 2 / atr
    F["candle"] = (C - O) / (H - L + 1e-9); F["candles3"] = ma(np.sign(C - O), 3)
    # volume and order-flow estimates
    sv = np.sign(C - O) * V; F["flow12"] = sv.rolling(12).sum() / (V.rolling(12).sum() + 1); F["flow69"] = sv.rolling(69).sum() / (V.rolling(69).sum() + 1)
    lv = np.log(V + 1); base = sum(lv.shift(B * k) for k in range(1, 11)) / 10; F["volsurge"] = lv.sub(base).rolling(6).mean()
    nsv = sv / (ma(V, 690) + 1); F["kyle"] = r.rolling(138).cov(nsv) / (nsv.rolling(138).var() + 1e-9) / s1
    F["amihud"] = np.log(ma(r.abs() / (C * V + 1), 69) / (ma(r.abs() / (C * V + 1), 690) + 1e-30) + 1e-9)
    # probability, volatility and information theory
    F["garch"] = np.log((r ** 2).ewm(span=12).mean() / ((r ** 2).ewm(span=690).mean() + 1e-12) + 1e-9)
    F["skew"] = r.rolling(138).skew(); F["kurt"] = np.log(r.rolling(138).kurt().clip(-1.5, 200) + 3)
    u = (r > 0).astype(float); p = ma(u, 48).clip(.02, .98); F["entropy"] = -(p * np.log(p) + (1 - p) * np.log(1 - p))
    pu = u.shift(); a = ma(u * pu, 345) / (ma(pu, 345) + 1e-9); b = ma(u * (1 - pu), 345) / (ma(1 - pu, 345) + 1e-9); F["markov"] = np.where(u > 0, a, b) - .5; F["markov"] = pd.DataFrame(F["markov"])
    rv = (r ** 2).rolling(69).sum(); bv = np.pi / 2 * (r.abs() * r.shift().abs()).rolling(69).sum(); F["jump"] = (rv - bv) / (rv + 1e-12)
    big = r.where(r.abs() > 3 * s1, 0) / s1; F["hawkes"] = big.ewm(span=12).mean()
    F["fractal"] = (lp - lp.shift(48)).abs() / (r.abs().rolling(48).sum() + 1e-9)
    F["varratio"] = sd(lp.diff(6), 138) ** 2 / (6 * sd(r, 138) ** 2 + 1e-12)
    # signal processing
    for k in (2, 6, 12, 24):
        F[f"wavelet{k}"] = (ma(lp, k) - ma(lp, k).shift(k)) / s1 / k ** .5
    x = lp.values; q = .02; g = np.zeros_like(x); lev, vel = x[0].copy(), np.zeros(S)
    for i in range(1, n):                               # steady-state Kalman filter: level and speed
        pr = lev + vel; e = x[i] - pr; lev = pr + .2 * e; vel = vel + q * e; g[i] = vel
    F["kalman"] = pd.DataFrame(g) / s1
    ang = 2 * np.pi * np.arange(48) / 48; det = r - ma(r, 48)
    for k in (1, 2):                                    # Fourier phase of the last 48 candles
        F[f"fourier{k}"] = sum(det.shift(j) * np.cos(k * ang[j]) for j in range(48)) / s1 / 48 ** .5
    # mean reversion
    dev = lp - ma(lp, 138); F["ou_z"] = dev / (sd(dev, 138) + 1e-9)
    phi = dev.rolling(345).cov(dev.shift()) / (dev.rolling(345).var() + 1e-12); F["ou_pull"] = (phi - 1) * dev / s1
    F["ar1"] = r.rolling(345).cov(r.shift()) / (r.rolling(345).var() + 1e-12) * r / s1
    # today's levels
    day = lambda f: np.asarray(f, float).reshape(nD, B, S)
    co, ho, loo, oo, vo = map(day, (C, H, L, O, V)); at = day(s1) * 8
    cv = np.cumsum(vo, 1); vw = np.cumsum((ho + loo + co) / 3 * vo, 1) / np.maximum(cv, 1)
    prevc = np.vstack([np.full((1, S), np.nan), co[:-1, -1]])[:, None]; ph = np.vstack([np.full((1, S), np.nan), ho.max(1)[:-1]])[:, None]; pl = np.vstack([np.full((1, S), np.nan), loo.min(1)[:-1]])[:, None]
    F["vwap"] = (co / vw - 1) / at; F["day_move"] = (co / prevc - 1) / at; F["open_move"] = (co / oo[:, :1] - 1) / at; F["gap"] = np.broadcast_to((oo[:, :1] / prevc - 1), co.shape) / at
    F["prev_high"] = (co / ph - 1) / at; F["prev_low"] = (co / pl - 1) / at; F["pivot"] = (co / ((ph + pl + prevc) / 3) - 1) / at
    F["range"] = (np.maximum.accumulate(ho, 1) - np.minimum.accumulate(loo, 1)) / co / at; F["pos_range"] = (co - np.minimum.accumulate(loo, 1)) / (np.maximum.accumulate(ho, 1) - np.minimum.accumulate(loo, 1) + 1e-9)
    F["hour1"] = np.where(np.arange(B)[None, :, None] >= 11, (co[:, 11:12] / oo[:, :1] - 1), np.nan) / at
    dc = pd.DataFrame(co[:, -1]); 
    for k in (1, 5, 20):
        z = (dc.shift(1) / dc.shift(1 + k) - 1).values; F[f"ret{k}d"] = np.broadcast_to(z[:, None], co.shape)
    # what this stock did from this time to 15:00 on the last 10 days
    rest = co[:, -1:] / co - 1; rr = pd.DataFrame(rest.reshape(nD, -1)).shift(1).rolling(10, min_periods=5).mean().values.reshape(nD, B, S); F["same_time"] = rr / at
    # the crowd: market, breadth, sector-free (PCA) residual
    dm = co / prevc - 1; mk = np.nanmean(dm, 2, keepdims=True); F["market"] = np.broadcast_to(mk * 100, co.shape); F["breadth"] = np.broadcast_to(np.nanmean(dm > 0, 2, keepdims=True), co.shape)
    F["relative"] = (dm - mk) / at; F["dispersion"] = np.broadcast_to(np.nanstd(dm, 2, keepdims=True) * 100, co.shape)
    rk = pd.DataFrame(dm.reshape(-1, S)).rank(axis=1, pct=True); F["rank"] = rk - .5
    rm = r.mean(axis=1); F["mktvol"] = pd.DataFrame(np.repeat(np.log((rm ** 2).ewm(span=138).mean() + 1e-12).values[:, None], S, 1)); F["mkt1h"] = pd.DataFrame(np.repeat((rm.rolling(12).sum() / (rm.rolling(690, min_periods=345).std() + 1e-9)).values[:, None], S, 1))
    R = day(r / s1); R = np.nan_to_num(np.clip(R, -8, 8)); pc = np.full(co.shape, np.nan); W = 10
    for d in (range(nD - 1, nD) if last_only else range(W, nD)):
        if d < W: continue
        X = R[d - W:d].reshape(-1, S); _, vec = np.linalg.eigh(X.T @ X); U = vec[:, -3:]; e = R[d] - R[d] @ U @ U.T; pc[d] = pd.DataFrame(e).rolling(12, min_periods=6).sum().values / 3.5
    F["pca_resid"] = pc
    F["time"] = np.broadcast_to(np.arange(B)[None, :, None] / B, co.shape)
    out = {}
    for k, f in F.items():
        a = np.asarray(f, float).reshape(nD, B, S)
        out[k] = a[:, TIMES].astype(np.float32) if not last_only else a[-1].astype(np.float32)
    return out
