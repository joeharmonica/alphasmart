#!/usr/bin/env python3
"""
Which Alpaca-tradable plan is best?  PRE-REGISTERED before any result below was viewed.

Decided position for day t uses only information up to close t-1.  Index ETFs only.
yfinance adjusted OHLC.  2 bps/side + 0.28 bp regulatory fee on sells, charged on |change in weight|.
Idle cash earns the 13-week T-bill; borrowing (weight > 1) pays T-bill + 2.5%.
  P1  IBS QQQ:        long QQQ if its IBS < 0.2 at the prior close, else T-bills.  (current paper sleeve)
  P2  IBS 4 ETFs:     same rule on SPY QQQ IWM DIA; capital split equally among those triggered.
  P3  Turn of month:  long QQQ on the last trading day of the month and first 3 of the next.
  P4  Trend core:     long QQQ while prior close > 200d mean, else T-bills.
  P5  IBS or TOM:     long QQQ if P1 or P3 is long.
  P6  Core + IBS:     50% P4 + 50% P1 (capital halves, rebalanced daily by weight).
  P7  IBS 2x:         P1 at weight 2.0 (Reg-T overnight limit).
  Benchmarks: QQQ, SPY buy & hold.
SELECTION RULE: the pick is the plan with the highest TRAIN (2000-2014) excess Sharpe among P1-P7.
  Test = 2015+.  Sharpe is on returns in EXCESS of T-bills.
  DISCLOSURE: P1's and P4-like test results were already seen in earlier work; P2, P3, P5, P6 are new.
Robustness on the pick and P1 (reported, never used to choose):
  R1 cost 1/2/5/10 bps;  R2 alpha & beta vs QQQ;  R3 block-bootstrap (20d) 90% CI of test Sharpe and of
  (Sharpe - QQQ Sharpe);  R4 neighbouring IBS thresholds 0.1/0.15/0.25/0.3;
  R5 EXECUTION: IBS computed from 1-min bars through 15:44 ET (Alpaca MOC cutoff 15:50), filled at the
  official close, vs IBS from the final close (2020-07+).
"""
import json, sqlite3
from pathlib import Path
import numpy as np, pandas as pd, yfinance as yf
D = Path(__file__).resolve().parent / "data"
E = ["SPY", "QQQ", "IWM", "DIA"]
f = D / "best_prices.pkl"
if not f.exists():
    yf.download(E + ["^IRX"], start="1998-01-01", auto_adjust=True, progress=False).to_pickle(f)
raw = pd.read_pickle(f)
raw = raw[raw["Close"]["SPY"].notna()]
C, H, L = raw["Close"][E], raw["High"][E], raw["Low"][E]
tb = (raw["Close"]["^IRX"] / 100).ffill()
gap = C.index.to_series().diff().dt.days.fillna(1)
rf = (1 + tb.shift(1)) ** (gap / 365) - 1
bor = (1 + tb.shift(1) + 0.025) ** (gap / 365) - 1
R = C.pct_change()
IBS = ((C - L) / (H - L)).replace([np.inf, -np.inf], np.nan)
Z = pd.DataFrame(0.0, index=C.index, columns=E)

def one(flag, w=1.0):
    x = Z.copy(); x["QQQ"] = flag.astype(float) * w; return x
def ibsflag(s="QQQ", th=0.2, ibs=None):
    return ((IBS[s] if ibs is None else ibs) < th).shift(1, fill_value=False)
per = C.index.to_period("M")
fwd = pd.Series(1, index=C.index).groupby(per).cumsum()
last = pd.Series(per, index=C.index) != pd.Series(per, index=C.index).shift(-1)
last.iloc[-1] = False                       # month may be unfinished
tom = (fwd <= 3) | last
p1 = ibsflag(); trend = (C.QQQ > C.QQQ.rolling(200).mean()).shift(1, fill_value=False)
m = pd.concat({s: ibsflag(s) for s in E}, axis=1).astype(float)
P = {"P1 IBS QQQ": one(p1), "P2 IBS 4 ETFs": m.div(m.sum(axis=1).replace(0, np.nan), axis=0).fillna(0),
     "P3 Turn of month": one(tom), "P4 Trend core": one(trend), "P5 IBS or TOM": one(p1 | tom),
     "P6 Core + IBS": 0.5 * one(trend) + 0.5 * one(p1), "P7 IBS 2x": one(p1, 2.0),
     "QQQ hold": one(pd.Series(True, index=C.index)), }
spy = Z.copy(); spy["SPY"] = 1.0; P["SPY hold"] = spy

def net(w, c=2.0):
    dw = w.diff().fillna(0); g = w.sum(axis=1); cash = 1 - g
    # trades happen at the prior close: cost lands on the first day held / first day out
    cost = dw.abs().sum(axis=1) * c / 1e4 + dw.clip(upper=0).abs().sum(axis=1) * 0.28 / 1e4
    return ((w * R.fillna(0)).sum(axis=1) + cash.clip(lower=0) * rf + cash.clip(upper=0) * bor - cost)["2000":]
def st(r):
    x = r - rf.reindex(r.index); eq = (1 + r).cumprod(); y = len(r) / 252
    return dict(cagr=eq.iloc[-1] ** (1 / y) - 1, sharpe=x.mean() / x.std() * 252 ** .5,
                dd=(1 - eq / eq.cummax()).max(), vol=r.std() * 252 ** .5)
def show(n, r):
    a, b, c = st(r), st(r[:"2014"]), st(r["2015":])
    k = lambda s: f"{s['cagr']:6.1%} {s['sharpe']:5.2f} {s['dd']:5.1%}"
    print(f"{n:18s} full {k(a)} | train {k(b)} | test {k(c)}"); return dict(full=a, train=b, test=c)

nets = {n: net(w) for n, w in P.items()}
print("data to", C.index[-1].date(), " (CAGR, excess Sharpe, MaxDD)")
T = {n: show(n, r) for n, r in nets.items()}
for n in T:
    w = P[n]["2015":]; T[n]["exposure"] = float(w.sum(axis=1).mean())
    T[n]["trades_yr"] = float(w.diff().clip(lower=0).sum().sum() / (len(w) / 252))
cand = [n for n in T if n[0] == "P" and n[1].isdigit()]
pick = max(cand, key=lambda n: T[n]["train"]["sharpe"]); print("\nPICK by train Sharpe:", pick)
print("train ranking:", sorted(((round(T[n]['train']['sharpe'], 2), n) for n in cand), reverse=True))

rob = {}
rng = np.random.default_rng(7)
def boot(r, q, n=4000, b=20):
    X = np.column_stack([(r - rf.reindex(r.index)).values, (q - rf.reindex(q.index)).values]); N = len(X); out = []
    for _ in range(n):
        s = rng.integers(0, N - b, N // b + 1); i = (s[:, None] + np.arange(b)).ravel()[:N]; y = X[i]
        out.append(y.mean(0) / y.std(0) * 252 ** .5)
    o = np.array(out); d = o[:, 0] - o[:, 1]
    return dict(ci=np.quantile(o[:, 0], [.05, .95]).tolist(), dci=np.quantile(d, [.05, .95]).tolist(), pbeat=float((d > 0).mean()))
for n in dict.fromkeys([pick, "P1 IBS QQQ"]):
    r = nets[n]["2015":]; q = nets["QQQ hold"]["2015":]; x = r - rf.reindex(r.index); y = q - rf.reindex(q.index)
    beta = x.cov(y) / y.var(); e = x - beta * y; al = e.mean() * 252; t = e.mean() / (e - 0).std() * len(e) ** .5
    rob[n] = dict(cost={c: st(net(P[n], c)["2015":]) for c in (1, 2, 5, 10)}, beta=beta, alpha=al, alpha_t=t, **boot(r, q))
    print(f"\n{n}: test beta {beta:.2f} alpha {al:.1%}/yr t={t:.1f}; Sharpe 90% CI {rob[n]['ci']}, minus QQQ {rob[n]['dci']}, P(beat QQQ Sharpe) {rob[n]['pbeat']:.0%}")
    print("  cost:", {c: (round(s['cagr'], 3), round(s['sharpe'], 2)) for c, s in rob[n]['cost'].items()})
print("\nthreshold neighbours P1:"); th = {}
for x in (.1, .15, .2, .25, .3):
    r = net(one(ibsflag(th=x))); th[x] = dict(train=st(r[:"2014"]), test=st(r["2015":])); print(" ", x, {k: (round(v['cagr'], 3), round(v['sharpe'], 2)) for k, v in th[x].items()})
# edge per held day vs any day, and count of round trips
q = R.QQQ["1999-06":]; h = p1.reindex(q.index)
a, b = q[h], q[~h]; tt = (a.mean() - b.mean()) / np.sqrt(a.var() / len(a) + b.var() / len(b))
edge = dict(held_days=int(h.sum()), trips=int((h & ~h.shift(1, fill_value=False)).sum()), held_bp=a.mean() * 1e4, other_bp=b.mean() * 1e4, t=tt)
print("\nedge:", edge)
# R5 execution realism
con = sqlite3.connect(D / "alpaca_1m.db"); z = pd.read_sql("select ts,h,l,c from bars where symbol='QQQ' order by ts", con)
t = pd.to_datetime(z.ts, utc=True).dt.tz_convert("America/New_York"); z["d"] = t.dt.normalize().dt.tz_localize(None); z["m"] = t.dt.hour * 60 + t.dt.minute
z = z[(z.m >= 570) & (z.m <= 944)]; g = z.groupby("d"); hi, lo, cl = g.h.max(), g.l.min(), g.c.last(); n_ = g.size()
est = ((cl - lo) / (hi - lo))[n_ > 200]
ix = C.index[(C.index >= est.index[0]) & (C.index <= est.index[-1])]
e2 = est.reindex(ix); fin = IBS.QQQ.reindex(ix)
print("sessions", len(ix), "missing 15:44 IBS", int(e2.isna().sum()), "(treated as no signal)")
exe = {}
for nm, s in (("final close", fin), ("15:44 estimate", e2)):
    full = pd.Series(np.nan, index=C.index); full.loc[ix] = s
    r = net(one(ibsflag(ibs=full)))[ix[1]:ix[-1]]; exe[nm] = st(r); print(" ", nm, {k: round(v, 3) for k, v in exe[nm].items()}, "signals", int((s < .2).sum()))
A, B = fin < .2, e2 < .2
exe["agree"] = dict(both=int((A & B).sum()), final_only=int((A & ~B).sum()), est_only=int((~A & B).sum())); print("  overlap", exe["agree"])
yr = {n: ((1 + r).groupby(r.index.year).prod() - 1).to_dict() for n, r in nets.items()}
wk = pd.DataFrame({n: (1 + r["2015":]).cumprod() for n, r in nets.items()}).resample("ME").last()
json.dump(dict(asof=str(C.index[-1].date()), table=T, pick=pick, rob=rob, th=th, edge=edge, exe=exe, yr=yr,
    curve=dict(d=[str(x.date()) for x in wk.index], **{n: wk[n].round(4).tolist() for n in wk})), open(D / "best_results.json", "w"), default=float)
print("\nyears:"); print((pd.DataFrame(yr).loc[2000:] * 100).round(0).astype(int).to_string())
