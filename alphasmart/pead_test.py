#!/usr/bin/env python3
"""
Post-earnings announcement drift (PEAD) on the point-in-time S&P 500.

PRE-REGISTERED (written before any result; no parameter search):
  Data: earnings dates + EPS estimate/actual from yfinance (get_earnings_dates, ~2002+),
        prices data/pit_prices.pkl, membership data/pit_membership.pkl (pit_universe_test.py).
        Tickers Yahoo no longer serves are missing (same residual survivorship as prices).
  Event eligibility: stock is an S&P 500 member on the reaction day.
  Reaction day d0: announcement at/after 16:00 ET -> next trading day; otherwise same day.
  Signals (computed at close d0):
    EAR = stock return close(d0-1)->close(d0) minus SPY return (earnings announcement return)
    SUE = Surprise(%) from yfinance (actual vs consensus EPS)
  Breakpoints: top/bottom 10% of that signal across all events in the previous 252 trading
    days (rolling, no look-ahead; needs >= 200 prior events).
  Trade: enter at close d0+1 (one-day delay, conservative), exit at close d0+21 (20 days).
  Book: each day, equal weight across open long positions (L) and open short positions (S).
    Report L excess vs SPY, S excess vs SPY (short side = -(stock - SPY)), and L/S = 0.5L - 0.5S.
  Costs: 5 bps per side per position (10 bps round trip), charged on entry/exit days,
    spread over the book (cost / number of open positions).
  Periods: train 2004-2014, test 2015+.

    venv-company/bin/python pead_test.py fetch   # data/earnings_dates.pkl (~10 min)
    venv-company/bin/python pead_test.py run
"""
from __future__ import annotations
import sys, time
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parent
EARN = ROOT / "data" / "earnings_dates.pkl"
PX = ROOT / "data" / "pit_prices.pkl"
SPLIT = pd.Timestamp("2015-01-01")
HOLD, DELAY, COST = 20, 1, 5 / 1e4


def fetch() -> None:
    import yfinance as yf
    px = pd.read_pickle(PX)
    syms = [s for s in px.columns if s not in ("SPY", "QQQ")]
    done = pd.read_pickle(EARN) if EARN.exists() else pd.DataFrame()
    have = set(done["symbol"]) if len(done) else set()
    rows = [done] if len(done) else []
    for i, s in enumerate(syms):
        if s in have:
            continue
        try:
            e = yf.Ticker(s).get_earnings_dates(limit=100)
            if e is not None and len(e):
                e = e.dropna(subset=["Reported EPS"]).reset_index()
                e.columns = ["ts", "est", "eps", "surprise"]
                e["symbol"] = s
                rows.append(e)
        except Exception as x:
            print(s, "ERR", str(x)[:80], flush=True)
        if i % 50 == 0:
            print(f"{i}/{len(syms)}", flush=True)
            pd.concat(rows).to_pickle(EARN) if rows else None
        time.sleep(0.3)
    out = pd.concat(rows, ignore_index=True)
    out.to_pickle(EARN)
    print(f"done: {out.symbol.nunique()} symbols, {len(out)} events, {out.ts.min()}..{out.ts.max()}")


def run() -> None:
    import pit_universe_test as P
    px = pd.read_pickle(PX).sort_index()
    snaps = pd.read_pickle(P.MEM)
    stocks = [c for c in px.columns if c not in ("SPY", "QQQ")]
    mem = P.member_mask(snaps, px.index, stocks)
    ret = px.pct_change()
    ex = ret[stocks].sub(ret["SPY"], axis=0)          # excess return vs SPY
    dates = px.index
    e = pd.read_pickle(EARN)
    e = e[e.symbol.isin(stocks)].copy()
    ts = pd.to_datetime(e["ts"], utc=True).dt.tz_convert("America/New_York")
    day = ts.dt.tz_localize(None).dt.normalize()
    after = ts.dt.hour >= 16
    pos = dates.searchsorted(day.values)            # first trading day >= announcement date
    pos = np.where(after.values, pos + 1, pos)
    # if the announcement date itself is not a trading day searchsorted already moved forward
    e["i0"] = pos
    e = e[(e.i0 > 0) & (e.i0 + DELAY + HOLD < len(dates))]
    e["d0"] = dates[e.i0.values]
    e["member"] = [bool(mem.at[d, s]) if s in mem.columns else False for d, s in zip(e.d0, e.symbol)]
    e = e[e.member]
    e["EAR"] = [ex.at[d, s] for d, s in zip(e.d0, e.symbol)]
    e["SUE"] = pd.to_numeric(e["surprise"], errors="coerce")
    e = e.sort_values("i0").drop_duplicates(["symbol", "i0"])
    print(f"events: {len(e)} ({e.symbol.nunique()} symbols) {e.d0.min().date()}..{e.d0.max().date()}")
    print("events per year:", e.groupby(e.d0.dt.year).size().to_dict())

    for sig in ("EAR", "SUE"):
        ev = e.dropna(subset=[sig]).reset_index(drop=True)
        side = np.zeros(len(ev))
        i0s, vals = ev.i0.values, ev[sig].values
        for k in range(len(ev)):
            prior = vals[(i0s < i0s[k]) & (i0s >= i0s[k] - 252)]
            if len(prior) < 200:
                continue
            hi, lo = np.quantile(prior, 0.9), np.quantile(prior, 0.1)
            side[k] = 1 if vals[k] >= hi else (-1 if vals[k] <= lo else 0)
        ev["side"] = side
        L = np.zeros(len(dates)); nL = np.zeros(len(dates)); cL = np.zeros(len(dates))
        S = np.zeros(len(dates)); nS = np.zeros(len(dates)); cS = np.zeros(len(dates))
        exv = ex.values
        col = {s: j for j, s in enumerate(stocks)}
        for _, r in ev[ev.side != 0].iterrows():
            a, b = int(r.i0) + DELAY + 1, int(r.i0) + DELAY + HOLD + 1   # returns earned days a..b-1
            x = exv[a:b, col[r.symbol]]
            x = np.nan_to_num(x)
            if r.side > 0:
                L[a:b] += x; nL[a:b] += 1; cL[a - 1] += COST; cL[b - 1] += COST
            else:
                S[a:b] += -x; nS[a:b] += 1; cS[a - 1] += COST; cS[b - 1] += COST
        idx = dates
        with np.errstate(invalid="ignore", divide="ignore"):
            nLc = np.maximum(nL, 1); nSc = np.maximum(nS, 1)
            lg = pd.Series(np.where(nL > 0, (L - cL) / nLc, 0), index=idx)
            sh = pd.Series(np.where(nS > 0, (S - cS) / nSc, 0), index=idx)
            lg_g = pd.Series(np.where(nL > 0, L / nLc, 0), index=idx)
        ls = 0.5 * lg + 0.5 * sh
        live = pd.Series((nL > 0) | (nS > 0), index=idx)
        print(f"\n== signal {sig}   trades: {int((ev.side != 0).sum())}  (long {int((ev.side > 0).sum())}, short {int((ev.side < 0).sum())})"
              f"  avg open positions L {nL[nL > 0].mean():.1f} S {nS[nS > 0].mean():.1f}")
        for name, x in (("long excess (gross)", lg_g), ("long excess (net)", lg), ("short excess (net)", sh), ("L/S (net)", ls)):
            cells = []
            for per, sel in (("train", (idx < SPLIT) & live.values), ("test", (idx >= SPLIT) & live.values)):
                y = x[sel]
                if len(y) < 100:
                    cells.append(f"{per}: n/a"); continue
                ann = y.mean() * 252; t = y.mean() / y.std() * np.sqrt(len(y)); shp = y.mean() / y.std() * np.sqrt(252)
                cells.append(f"{per}: {ann:6.1%}/yr t={t:4.1f} Sh={shp:4.2f}")
            print(f"  {name:22s} " + " | ".join(cells))
        yr = (ls[live]).groupby(ls[live].index.year).sum() * 100
        print("  L/S net by year %: " + " ".join(f"{y % 100:02d}:{v:+.0f}" for y, v in yr.items()))
        yl = (lg[live]).groupby(lg[live].index.year).sum() * 100
        print("  long excess net by year %: " + " ".join(f"{y % 100:02d}:{v:+.0f}" for y, v in yl.items()))


if __name__ == "__main__":
    {"fetch": fetch, "run": run}[sys.argv[1]]()
