#!/usr/bin/env python3
"""
Unbiased re-tests of candidate strategies (no hand-picked stock universe).

PRE-REGISTERED (fixed before results; no parameter search). yfinance adjusted daily data.

 T1 Cross-asset trend (time-series momentum), long/flat.
    Universe fixed a priori by asset class (not by performance):
      SPY IWM EFA EEM (equity)  TLT IEF LQD HYG (bonds)  GLD DBC (commodities)  VNQ (REITs).
    Month-end: asset is "on" if its 12-month total return > 0.  Weights inverse 63d vol among
    "on" assets, then scaled so portfolio ex-ante vol = 10%/yr (63d cov), gross capped at 1.0.
    Rest in cash (0%).  Costs 5 bps/side on traded notional.  Window 2008-06 .. now.
 T2 SPY volatility targeting.  Weekly (Friday close): weight = min(cap, 15% / realised 20d vol).
    cap = 1.0 (no leverage) and 1.5.  Costs 2 bps/side.  Window 2000-01 .. now.
 T3 Overnight SPY/QQQ, genuinely out of sample (the 2020-2026 result was the discovery set):
    long close(t) -> open(t+1), 1 bp/side.  Periods 2000-2009, 2010-2020-06, 2020-07+ (in-sample).
 Benchmarks: SPY buy & hold; 60/40 SPY/IEF rebalanced monthly (5 bps).

    venv-company/bin/python strategy_retest.py
"""
from __future__ import annotations
from pathlib import Path
import numpy as np, pandas as pd, yfinance as yf

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "data" / "retest_prices.pkl"
T1 = ["SPY", "IWM", "EFA", "EEM", "TLT", "IEF", "LQD", "HYG", "GLD", "DBC", "VNQ"]


def load():
    if CACHE.exists():
        return pd.read_pickle(CACHE)
    d = yf.download(sorted(set(T1 + ["QQQ"])), start="1999-01-01", auto_adjust=True, progress=False)
    out = {"close": d["Close"], "open": d["Open"]}
    pd.to_pickle(out, CACHE)
    return out


def metrics(r: pd.Series) -> str:
    r = r.dropna()
    eq = (1 + r).cumprod()
    cagr = eq.iloc[-1] ** (252 / len(r)) - 1
    sh = r.mean() / r.std() * np.sqrt(252)
    dd = (1 - eq / eq.cummax()).max()
    return f"CAGR {cagr:6.1%}  Sharpe {sh:5.2f}  MaxDD {dd:5.1%}  vol {r.std()*np.sqrt(252):5.1%}"


def t1(c: pd.DataFrame) -> pd.Series:
    px = c[T1].dropna()
    rets = px.pct_change()
    me = px.resample("ME").last().index
    me = [px.index[px.index <= m][-1] for m in me if m >= px.index[0]]
    w = pd.DataFrame(0.0, index=px.index, columns=T1)
    cur = pd.Series(0.0, index=T1)
    for d in px.index:
        if d in me:
            i = px.index.get_loc(d)
            if i >= 252:
                on = px.iloc[i] / px.iloc[i - 252] - 1 > 0
                win = rets.iloc[i - 62:i + 1]
                vol = win.std() * np.sqrt(252)
                raw = (1 / vol).where(on, 0.0)
                if raw.sum() > 0:
                    raw = raw / raw.sum()
                    pv = np.sqrt(raw @ (win.cov() * 252) @ raw)
                    cur = raw * min(1.0 / raw.sum(), 0.10 / pv) if pv > 0 else raw
                    cur = cur * min(1.0, 1.0 / cur.sum())
                else:
                    cur = raw * 0
        w.loc[d] = cur
    held = w.shift(1).fillna(0)
    turn = w.diff().abs().sum(axis=1).fillna(0)
    r = (held * rets).sum(axis=1) - turn * 5 / 1e4
    return r[px.index[252]:]


def t2(c: pd.DataFrame, cap: float) -> pd.Series:
    spy = c["SPY"].dropna()
    r = spy.pct_change()
    vol = r.rolling(20).std() * np.sqrt(252)
    tgt = (0.15 / vol).clip(upper=cap)
    w = tgt.where(spy.index.dayofweek == 4).ffill()
    held = w.shift(1)
    out = held * r - w.diff().abs().fillna(0) * 2 / 1e4
    return out["2000-01-01":]


def bench(c: pd.DataFrame):
    spy = c["SPY"].pct_change()
    two = c[["SPY", "IEF"]].dropna().pct_change()
    w = pd.DataFrame({"SPY": 0.6, "IEF": 0.4}, index=two.index)
    # monthly rebalance approx: daily drift ignored, cost on month-end only
    me = two.index.to_series().groupby(two.index.to_period("M")).transform("max") == two.index.to_series()
    r = (w * two).sum(axis=1) - me.astype(float) * 0.02 * 5 / 1e4
    return spy, r


def main():
    d = load(); c, o = d["close"], d["open"]
    spy, sixty = bench(c)
    print("== T1 cross-asset trend (2008-06+)")
    r1 = t1(c); s0 = r1.index[0]
    print("  T1       ", metrics(r1)); print("  SPY      ", metrics(spy[s0:])); print("  60/40    ", metrics(sixty[s0:]))
    for a, b in (("2008-06", "2014-12"), ("2015-01", "2020-12"), ("2021-01", "2026-12")):
        print(f"   {a}..{b}: T1 {metrics(r1[a:b])} | SPY {metrics(spy[a:b])}")
    print("  corr(T1, SPY) daily:", round(r1.corr(spy[s0:]), 2))
    print("\n== T2 SPY vol targeting (2000+)")
    for cap in (1.0, 1.5):
        print(f"  cap {cap}  ", metrics(t2(c, cap)))
    print("  SPY      ", metrics(spy["2000":]))
    print("\n== T3 overnight, out of sample (1 bp/side)")
    for s in ("SPY", "QQQ"):
        on = (o[s] / c[s].shift(1) - 1).dropna() - 2 / 1e4
        idr = (c[s] / o[s] - 1).dropna()
        for a, b in (("2000-01", "2009-12"), ("2010-01", "2020-06"), ("2020-07", "2026-12")):
            x, y = on[a:b], idr[a:b]
            t = x.mean() / x.std() * np.sqrt(len(x))
            print(f"  {s} {a}..{b}: ON net {x.mean()*1e4:5.2f} bp/day (t={t:4.1f})  {metrics(x)} | intraday {y.mean()*1e4:5.2f} bp/day")


if __name__ == "__main__":
    main()
