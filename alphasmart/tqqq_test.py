#!/usr/bin/env python3
"""
TQQQ versions of every QQQ strategy tested so far.  PRE-REGISTERED (no parameter search).

Signals are computed on QQQ (same rules as before); the position is held in TQQQ.
Position for day t uses data through close t-1 (trade at close t-1).  Idle cash earns T-bill.
2 bps/side + 0.28 bp fee on sells.  TQQQ before 2010-02 is SYNTHETIC: 3*QQQ - (2*(T-bill+0.5%) + 0.95%)/252.
Open-based strategies (overnight, intraday, IBS+overnight) use actual TQQQ only (2010-02+).
  Trend200     QQQ > 200d mean              Trend200 own  TQQQ > its own 200d mean
  IBS          QQQ IBS<0.2                  TOM           last day of month + first 3
  IBS or TOM                                Trend+IBS     50/50
  Vol target   weekly, w=min(1, 40%/20d TQQQ vol)   Credit: HYG/IEF > 50d mean -> TQQQ else IEF
  Overnight    close->open every day        Intraday      open->close every day
  IBS+Overnight  overnight daily, full day when IBS<0.2
Periods: 2000-2014, 2015+, full.  Sharpe = excess of T-bill.
"""
import numpy as np, pandas as pd, yfinance as yf
d = yf.download(["TQQQ", "QQQ", "HYG", "IEF", "^IRX"], start="1999-03-01", auto_adjust=True, progress=False)
d = d[d["Close"]["QQQ"].notna()]
C, q = d["Close"], d["Close"]["QQQ"]
tb = (C["^IRX"] / 100).ffill()
gap = C.index.to_series().diff().dt.days.fillna(1)
rf = (1 + tb.shift(1)) ** (gap / 365) - 1
rq = q.pct_change()
act = C["TQQQ"].pct_change(fill_method=None)
syn = 3 * rq - (2 * (tb.shift(1) + 0.005) + 0.0095) / 252
r = act.where(act.notna(), syn)
tq = (1 + r.fillna(0)).cumprod()
lag = lambda s: s.shift(1, fill_value=False).astype(float)
ibs = lag(((q - d["Low"]["QQQ"]) / (d["High"]["QQQ"] - d["Low"]["QQQ"])) < 0.2)
trend = lag(q > q.rolling(200).mean()); own = lag(tq > tq.rolling(200).mean())
per = C.index.to_period("M")
n = pd.Series(1, index=C.index).groupby(per).cumsum()
last = pd.Series(per, index=C.index) != pd.Series(per, index=C.index).shift(-1); last.iloc[-1] = False
tom = ((n <= 3) | last).astype(float)
vol = r.rolling(20).std() * 252 ** .5
vt = (0.40 / vol).clip(upper=1).where(C.index.dayofweek == 4).ffill().shift(1).fillna(0)
ratio = (C["HYG"] / C["IEF"]).dropna()
cred = (ratio > ratio.rolling(50).mean()).reindex(C.index, fill_value=False).shift(1, fill_value=False).astype(float)

def run(w, asset=r, other=None, c=2.0, lev_cost=True):
    dw = w.diff().fillna(0)
    cost = dw.abs() * c / 1e4 + dw.clip(upper=0).abs() * 0.28 / 1e4
    base = rf if other is None else other
    if other is not None: cost = cost * 2          # switching: sell one, buy the other
    return (w * asset.fillna(0) + (1 - w) * base.fillna(0) - cost)

def st(x, a, b=None):
    x = x[a:b].dropna(); e = (1 + x).cumprod(); ex = x - rf.reindex(x.index)
    dd = (1 - e / e.cummax().clip(lower=1)).max()
    return f"{(e.iloc[-1] ** (252 / len(x)) - 1):7.1%} {ex.mean() / ex.std() * 252 ** .5:5.2f} {dd:5.1%}"

def build(asset, c=2.0):
    R = lambda w: run(w, asset, c=c)
    return {"TQQQ hold": asset, "Trend200": R(trend), "Trend200 own": R(own), "IBS": R(ibs), "TOM": R(tom),
            "IBS or TOM": R(((ibs + tom) > 0).astype(float)), "Trend+IBS 50/50": R(0.5 * trend + 0.5 * ibs),
            "Vol target 40%": R(vt)}
T = build(r); T["Credit rotation"] = run(cred, r, other=C["IEF"].pct_change())
Q = build(rq); Q["Credit rotation"] = run(cred, rq, other=C["IEF"].pct_change()); Q["TQQQ hold"] = rq
print("data to", C.index[-1].date(), "| (CAGR, Sharpe, maxDD)")
for title, a, b in (("2000-2014", "2000", "2014"), ("2015+", "2015", None), ("full 2000+", "2000", None)):
    print(f"\n== {title}\n{'':18s} {'TQQQ':22s} | QQQ same rule")
    for k in T:
        if k == "Credit rotation" and a == "2000" : a2 = "2007-07"
        else: a2 = a
        print(f"{k.replace('TQQQ hold','Buy & hold'):18s} {st(T[k], a2, b):22s} | {st(Q[k], a2, b)}" + ("  (from 2007-07)" if a2 != a else ""))
# open-based, actual TQQQ only
def openset(s, c=2.0):
    o, cl = d["Open"][s], C[s]
    on = o / cl.shift(1) - 1; idr = cl / o - 1; cc = cl.pct_change(fill_method=None); k = c / 1e4
    trig = ibs.astype(bool)
    return {"Buy & hold": cc, "Overnight": on - 2 * k, "Intraday": idr - 2 * k,
            "IBS+Overnight": pd.Series(np.where(trig, cc, on - 2 * k), index=C.index)}
print("\n== open-based, actual prices 2010-03+ (CAGR, Sharpe, maxDD)")
a, b = openset("TQQQ"), openset("QQQ")
for k in a: print(f"{k:18s} {st(a[k], '2010-03'):22s} | {st(b[k], '2010-03')}")
print("\n== robustness, TQQQ")
for c in (2, 5, 10):
    S = build(r, c); print(f"cost {c:2d}bp 2015+:", "  ".join(f"{k}: {st(S[k],'2015').split()[0]}" for k in ("Trend200", "IBS", "IBS or TOM", "Trend+IBS 50/50")))
for m in (150, 175, 200, 225, 250):
    w = lag(q > q.rolling(m).mean()); x = run(w)
    print(f"trend {m}d  2000-14 {st(x,'2000','2014')} | 2015+ {st(x,'2015')} | full {st(x,'2000')}")
x = run(trend.shift(1).fillna(0)); print("trend200 one extra day late: full", st(x, "2000"), "| 2015+", st(x, "2015"))
print("Trend200 switches/yr:", round(trend["2000":].diff().abs().sum() / (len(trend["2000":]) / 252) / 2, 1))
y = pd.DataFrame({k: (1 + T[k]["2000":]).groupby(T[k]["2000":].index.year).prod() - 1 for k in ("TQQQ hold", "Trend200", "IBS", "IBS or TOM")}) * 100
print(y.round(0).astype(int).T.to_string())
