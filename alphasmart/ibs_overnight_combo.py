#!/usr/bin/env python3
"""
QQQ IBS + overnight combination.

PRE-REGISTERED (written before results; no parameter search; same IBS<0.2 rule as alt_strategies S5):
  Decision at close t, IBS_t = (C-L)/(H-L).
  C1  Always long QQQ close t -> open t+1 (overnight).  If IBS_t < 0.2 ALSO hold open t+1 -> close t+1
      (i.e. hold the full close-to-close day); otherwise sell at the open, buy back at the close.
      Cost: one round trip (2 sides) on every non-IBS day; IBS days trade nothing.
  C2  C1 at 1.5x gross; the borrowed 0.5 pays (T-bill + 1%)/252 per day held (charged even for
      overnight-only days: conservative).  Cash earns nothing in C1/C2 (intraday flat, no sweep).
  Components: ON = overnight only every day; IBS = close-to-close on IBS days only, else T-bill.
  Benchmark: QQQ buy & hold.  Costs 1 and 2 bps/side.  Train <= 2014, test 2015+.
  yfinance adjusted OHLC (consolidated open = auction price).

    venv-company/bin/python ibs_overnight_combo.py
"""
import numpy as np, pandas as pd
import alt_strategies as A

d = A.load(); o, c, h, l = (d[k]["QQQ"] for k in ("Open", "Close", "High", "Low"))
tb = (d["Close"]["^IRX"] / 100).reindex(c.index).ffill().fillna(0)
on_r = o / c.shift(1) - 1           # overnight into day t
id_r = c / o - 1                    # intraday day t
cc = c.pct_change()
ibs = ((c - l) / (h - l)).replace([np.inf, -np.inf], np.nan)
trig = (ibs < 0.2).shift(1).fillna(False).astype(bool)   # decided at close t-1, applies to day t


def strategies(cost):
    k = cost / 1e4
    s = {}
    s["ON only"] = on_r - 2 * k
    s["IBS only"] = cc.where(trig, tb / 252) - trig * 2 * k
    c1 = np.where(trig, cc, on_r) - (~trig) * 2 * k
    s["C1 IBS+ON"] = pd.Series(c1, index=c.index)
    s["C2 IBS+ON 1.5x"] = 1.5 * s["C1 IBS+ON"] - 0.5 * (tb + 0.01) / 252
    s["QQQ B&H"] = cc
    return {n: x.dropna()["1999-04":] for n, x in s.items()}


for cost in (1, 2):
    print(f"\n== cost {cost} bp/side      {'full 1999+ CAGR Sharpe MaxDD':30s} | {'train ..2014':22s} | test 2015+")
    for n, x in strategies(cost).items():
        print(f"  {n:16s} {A.fmt(A.m(x)):30s} | {A.fmt(A.m(x[:'2014'])):22s} | {A.fmt(A.m(x['2015':]))}")
print(f"\nIBS days: {trig.mean():.0%} of sessions")
s = strategies(1)
yr = pd.DataFrame({n: (1 + x).groupby(x.index.year).prod() - 1 for n, x in s.items()}) * 100
print("\nby year %, 1 bp/side:\n", yr[["C1 IBS+ON", "C2 IBS+ON 1.5x", "QQQ B&H"]].round(0).astype(int).T.to_string())
print("\nyears C1 beat QQQ: %d/%d" % ((yr["C1 IBS+ON"] > yr["QQQ B&H"]).sum(), len(yr)))
