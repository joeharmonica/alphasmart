#!/usr/bin/env python3
"""
Alternative technical / cross-vehicle strategies — trap-avoiding search.

Traps avoided: no hand-picked stock universe (ETFs + one century-old pair), every rule
and parameter fixed here BEFORE results, train <= 2014-12 / test 2015+, costs on traded
notional, cash earns 13-week T-bill (^IRX), leverage pays T-bill + 1%/yr.  No tuning
after viewing.  yfinance adjusted OHLC.

 S1 Pairs mean reversion: EWA/EWC, GLD/GDX, KO/PEP.  Spread = log(A) - b*log(B), b = 60d
    rolling OLS (through t-1).  z = (spread - 60d mean)/60d std.  Enter |z|>2 (short the rich
    leg, long the cheap leg, 0.5 gross each), exit |z|<0.5 or after 20 days.  5 bps/side.
    Book = equal-weight average of the three pairs.
 S2 Credit-regime rotation: hold QQQ when HYG/IEF ratio > its 50d mean (at close t-1), else IEF.
    2 bps/side.  (HYG starts 2007.)
 S3 Leveraged trend: synthetic 2x QQQ (2*r - (T-bill + 1%)/252) when QQQ close > 200d mean,
    else T-bills.  Signal at close t, applied from t+1.  2 bps/side on switches (x2 notional).
 S4 Dual momentum (GEM, published 2014): month-end, if SPY 12m return > T-bill 12m: hold the
    better 12m of SPY/EFA, else IEF.  2 bps/side.
 S5 IBS mean reversion: IBS = (C-L)/(H-L).  If QQQ IBS < 0.2 at close t, long QQQ close t ->
    close t+1, else cash.  Same for SPY; book = average.  1 bp/side.
 S6 Pre-registered blend: equal-weight daily of S1..S5 (whatever they return).
 Benchmarks: SPY, QQQ buy & hold; 60/40.

    venv-company/bin/python alt_strategies.py
"""
from __future__ import annotations
from pathlib import Path
import numpy as np, pandas as pd, yfinance as yf

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "data" / "alt_prices.pkl"
SYMS = ["SPY", "QQQ", "EFA", "IEF", "HYG", "EWA", "EWC", "GLD", "GDX", "KO", "PEP", "^IRX"]
SPLIT = "2015-01-01"


def load():
    if CACHE.exists():
        return pd.read_pickle(CACHE)
    d = yf.download(SYMS, start="1998-01-01", auto_adjust=True, progress=False)
    out = {k: d[k] for k in ("Open", "High", "Low", "Close")}
    pd.to_pickle(out, CACHE)
    return out


def m(r: pd.Series) -> tuple:
    r = r.dropna()
    if len(r) < 200:
        return (np.nan,) * 3
    eq = (1 + r).cumprod()
    return (eq.iloc[-1] ** (252 / len(r)) - 1, r.mean() / r.std() * np.sqrt(252), (1 - eq / eq.cummax()).max())


def fmt(x):
    return f"{x[0]:6.1%} {x[1]:5.2f} {x[2]:5.1%}"


def s1(c, tb):
    books = []
    for a, b in (("EWA", "EWC"), ("GLD", "GDX"), ("KO", "PEP")):
        p = c[[a, b]].dropna()
        la, lb = np.log(p[a]), np.log(p[b])
        beta = (la.rolling(60).cov(lb) / lb.rolling(60).var()).shift(1)
        sp = la - beta * lb
        z = (sp - sp.rolling(60).mean().shift(1)) / sp.rolling(60).std().shift(1)
        ra, rb = p[a].pct_change(), p[b].pct_change()
        pos, held, out, cost = 0, 0, [], []
        zz = z.values
        for i in range(len(p)):
            prev = pos
            if pos == 0 and not np.isnan(zz[i]):
                if zz[i] > 2: pos, held = -1, 0
                elif zz[i] < -2: pos, held = 1, 0
            elif pos != 0:
                held += 1
                if abs(zz[i]) < 0.5 or held >= 20 or np.isnan(zz[i]): pos = 0
            out.append(pos); cost.append(abs(pos - prev) * 1.0 * 5 / 1e4)  # 1.0 gross per switch side
        pos = pd.Series(out, index=p.index).shift(1).fillna(0)
        r = pos * 0.5 * (ra - rb) - pd.Series(cost, index=p.index).shift(1).fillna(0) * 2 / 2
        books.append(r.rename(a + "/" + b))
    return pd.concat(books, axis=1).mean(axis=1), books


def s2(c, tb):
    ratio = (c["HYG"] / c["IEF"]).dropna()
    on = (ratio > ratio.rolling(50).mean()).shift(1).fillna(False).astype(bool)
    rq, ri = c["QQQ"].pct_change(), c["IEF"].pct_change()
    r = pd.Series(np.where(on, rq.reindex(on.index), ri.reindex(on.index)), index=on.index)
    sw = on.astype(float).diff().abs().fillna(0) * 2 * 2 / 1e4
    return (r - sw)[ratio.index[50]:]


def s3(c, tb):
    q = c["QQQ"].dropna(); rq = q.pct_change()
    on = (q > q.rolling(200).mean()).shift(1).fillna(False).astype(bool)
    t = tb.reindex(q.index).ffill()
    lev = 2 * rq - (t + 0.01) / 252
    r = pd.Series(np.where(on, lev, t / 252), index=q.index)
    sw = on.astype(float).diff().abs().fillna(0) * 2 * 2 / 1e4
    return (r - sw)[q.index[200]:]


def s4(c, tb):
    px = c[["SPY", "EFA", "IEF"]].dropna()
    me = px.groupby(px.index.to_period("M")).tail(1).index
    rets = px.pct_change()
    hold = pd.Series(index=px.index, dtype=object)
    cur = None
    tb12 = tb.rolling(252).mean()
    for d in px.index:
        if d in me:
            i = px.index.get_loc(d)
            if i >= 252:
                r12 = px.iloc[i] / px.iloc[i - 252] - 1
                if r12["SPY"] > tb12.get(d, 0):
                    cur = "SPY" if r12["SPY"] >= r12["EFA"] else "EFA"
                else:
                    cur = "IEF"
        hold[d] = cur
    h = hold.shift(1)
    r = pd.Series([rets.at[d, s] if isinstance(s, str) else np.nan for d, s in h.items()], index=h.index)
    sw = (h != h.shift(1)) & h.notna() & h.shift(1).notna()
    return (r - sw.astype(float) * 2 * 2 / 1e4).dropna()


def s5(c, h, l, tb):
    out = []
    for s in ("QQQ", "SPY"):
        ibs = ((c[s] - l[s]) / (h[s] - l[s])).replace([np.inf, -np.inf], np.nan)
        on = (ibs < 0.2).shift(1).fillna(False).astype(bool)
        r = c[s].pct_change()
        out.append((r.where(on, tb / 252) - on.astype(float) * 2 * 1 / 1e4))
    return pd.concat(out, axis=1).mean(axis=1).dropna()


def main():
    d = load(); c, h, l = d["Close"], d["High"], d["Low"]
    tb = (c["^IRX"] / 100).ffill().reindex(c.index).ffill().fillna(0)
    spy, qqq = c["SPY"].pct_change(), c["QQQ"].pct_change()
    sixty = 0.6 * spy + 0.4 * c["IEF"].pct_change()
    r1, pairs = s1(c, tb)
    strat = {"S1 pairs (3)": r1, "S2 credit rotation": s2(c, tb), "S3 2x QQQ trend": s3(c, tb),
             "S4 dual momentum GEM": s4(c, tb), "S5 IBS reversion": s5(c, h, l, tb)}
    strat["S6 blend S1-S5"] = pd.concat(strat.values(), axis=1).dropna().mean(axis=1)
    strat.update({"SPY B&H": spy, "QQQ B&H": qqq, "60/40": sixty})
    print(f"{'':22s} {'full: CAGR Sharpe MaxDD':26s} | {'train ..2014':22s} | {'test 2015+':22s} | start")
    for k, r in strat.items():
        r = r.dropna()
        print(f"{k:22s} {fmt(m(r)):26s} | {fmt(m(r[:'2014'])):22s} | {fmt(m(r[SPLIT:])):22s} | {r.index[0].date()}")
    print("\npairs individually (test 2015+):", "  ".join(f"{p.name}: {fmt(m(p[SPLIT:]))}" for p in pairs))
    R = pd.concat({k: v for k, v in strat.items() if k.startswith("S")}, axis=1)[SPLIT:].dropna()
    print("\ntest-period correlation:\n", R.corr().round(2).to_string())


if __name__ == "__main__":
    main()
