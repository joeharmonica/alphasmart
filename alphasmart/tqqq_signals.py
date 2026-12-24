#!/usr/bin/env python3
"""
TQQQ entry/exit signal tests.  PRE-REGISTERED (textbook parameters, no search).
Signals use QQQ / VIX / VIX3M closes; TQQQ is held long or cash (T-bill).  A signal at close t is
filled at close t (position earns from t+1).  VIX prints 15 min after the ETF close, so a one-day-late
fill is reported too.  2 bps/side + 0.28bp sell fee.  TQQQ pre-2010 synthetic (as tqqq_test.py).
Selection on TRAIN 2000-2014 Sharpe (excess of T-bill); test 2015+.
"""
import numpy as np, pandas as pd, yfinance as yf
d = yf.download(["TQQQ", "QQQ", "^VIX", "^VIX3M", "^IRX"], start="1999-03-01", auto_adjust=True, progress=False)
d = d[d["Close"]["QQQ"].notna()]
C = d["Close"]; q = C["QQQ"]; vix = C["^VIX"].ffill(); v3 = C["^VIX3M"]
tb = (C["^IRX"] / 100).ffill()
rf = (1 + tb.shift(1)) ** (C.index.to_series().diff().dt.days.fillna(1) / 365) - 1
act = C["TQQQ"].pct_change(fill_method=None)
r = act.where(act.notna(), 3 * q.pct_change() - (2 * (tb.shift(1) + .005) + .0095) / 252).fillna(0)
sma = lambda s, n: s.rolling(n).mean()

def state(enter, exit_):
    """1 after an entry signal until an exit signal."""
    out, on = np.zeros(len(C)), 0
    for i, (e, x) in enumerate(zip(enter.fillna(False).values, exit_.fillna(False).values)):
        if on and x: on = 0
        elif not on and e: on = 1
        out[i] = on
    return pd.Series(out, index=C.index)
hold = lambda cond: cond.fillna(False).astype(float)

ibs = (q - d["Low"]["QQQ"]) / (d["High"]["QQQ"] - d["Low"]["QQQ"])
dq = q.diff(); up = dq.clip(lower=0).ewm(alpha=.5, adjust=False).mean(); dn = (-dq.clip(upper=0)).ewm(alpha=.5, adjust=False).mean()
rsi2 = 100 * up / (up + dn)
macd = q.ewm(span=12, adjust=False).mean() - q.ewm(span=26, adjust=False).mean(); sig = macd.ewm(span=9, adjust=False).mean()
ratio = q / vix
t200 = q > sma(q, 200)
S = {
 "IBS<0.2": hold(ibs < .2),
 "IBS<0.2 & VIX>20": hold((ibs < .2) & (vix > 20)),
 "RSI2<10, exit>5dMA": state(rsi2 < 10, q > sma(q, 5)),
 "RSI2<10 in uptrend": state((rsi2 < 10) & t200, q > sma(q, 5)),
 "VIX spike >1.1x10d": state(vix > 1.1 * sma(vix, 10), vix < sma(vix, 10)),
 "VIX in<20 out>25": state(vix < 20, vix > 25),
 "QQQ/VIX > 50dMA": hold(ratio > sma(ratio, 50)),
 "VIX<VIX3M (2006+)": hold((vix / v3) < 1),
 "MACD 12/26/9": hold(macd > sig),
 "MA 50>200": hold(sma(q, 50) > sma(q, 200)),
 "Breakout 50d/25d": state(q >= q.rolling(50).max(), q <= q.rolling(25).min()),
 "QQQ>200dMA": hold(t200),
 "QQQ>200dMA & VIX<25": hold(t200 & (vix < 25)),
}

def net(s, extra=0, c=2.0):
    w = s.shift(1 + extra).fillna(0); dw = w.diff().fillna(0)
    return w * r + (1 - w) * rf.fillna(0) - dw.abs() * c / 1e4 - dw.clip(upper=0).abs() * .28 / 1e4
def st(x, a, b=None):
    x = x[a:b].dropna(); e = (1 + x).cumprod(); ex = x - rf.reindex(x.index)
    return (e.iloc[-1] ** (252 / len(x)) - 1, ex.mean() / ex.std() * 252 ** .5, (1 - e / e.cummax().clip(lower=1)).max())
def trades(s, a):
    w = s.shift(1).fillna(0)[a:]; rr = net(s)[a:]; grp = (w.diff().fillna(w) == 1).cumsum()
    t = [( (1 + rr[g.index]).prod() - 1, len(g)) for _, g in w[w == 1].groupby(grp[w == 1])]
    t = np.array(t)
    return dict(n=len(t), per_yr=len(t) / (len(w) / 252), days=t[:, 1].mean(), win=(t[:, 0] > 0).mean(),
                avg=t[:, 0].mean(), worst=t[:, 0].min(), inmkt=w.mean())

f = lambda s: f"{s[0]:6.1%} {s[1]:5.2f} {s[2]:5.1%}"
print("data to", C.index[-1].date())
print(f"{'rule':21s} | {'train 2000-14':19s} | {'test 2015+':19s} | {'full':19s} | late-fill test")
res = {}
for k, s in S.items():
    a = "2006-08" if "VIX3M" in k else "2000"
    x = net(s); res[k] = (st(x, a, "2014"), st(x, "2015"), st(x, a), st(net(s, 1), "2015"))
for k, v in sorted(res.items(), key=lambda kv: -kv[1][0][1]):
    print(f"{k:21s} | " + " | ".join(f(z) for z in v))
print(f"{'TQQQ buy & hold':21s} | " + " | ".join(f(st(r, *p)) for p in (("2000", "2014"), ("2015",), ("2000",))))
print(f"\nTRADES 2015+ {'':8s} n  /yr  days  win%  avg%  worst%  in-mkt | signal at last close")
for k, s in S.items():
    t = trades(s, "2015")
    print(f"{k:21s} {t['n']:4d} {t['per_yr']:4.0f} {t['days']:5.1f} {t['win']:5.0%} {t['avg']:5.1%} {t['worst']:6.1%} {t['inmkt']:6.0%} | {'LONG' if s.iloc[-1] else 'cash'}")
print("\nlast close: QQQ %.2f  200dMA %.2f  VIX %.1f  VIX3M %.1f  IBS %.2f  RSI2 %.0f" % (q.iloc[-1], sma(q,200).iloc[-1], vix.iloc[-1], v3.ffill().iloc[-1], ibs.iloc[-1], rsi2.iloc[-1]))
