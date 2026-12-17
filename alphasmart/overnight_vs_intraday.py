"""Overnight (close->open) vs intraday (open->close) decomposition of the live dual-momentum top-5 book.
Run: venv-company/bin/python overnight_vs_intraday.py"""
import sys, numpy as np, pandas as pd
sys.path.insert(0, "/Users/joepong/alphasmart/alphasmart")
from src.trader.backtest import score_dual_momentum

d = pd.read_pickle("data/intraday_daily.pkl")
d = d.sort_values(["symbol", "date"])
close = d.pivot(index="date", columns="symbol", values="c1600")
opn = d.pivot(index="date", columns="symbol", values="o930")
spy = close["SPY"]; qqq = close["QQQ"]
stocks = [c for c in close.columns if c not in ("SPY", "QQQ")]
close, opn = close[stocks], opn[stocks]
# per-day returns: overnight (prev close -> open), intraday (open -> close)
on = opn / close.shift(1) - 1
idr = close / opn - 1
score = score_dual_momentum(close)
idx = close.index
K, REB = 5, 21
w = pd.DataFrame(0.0, index=idx, columns=stocks)   # weights held DURING day t (set at close t-1)
cur = None; last = -10**9
for i, t in enumerate(idx):
    if cur is not None: w.iloc[i] = cur
    s = score.iloc[i].dropna()
    if len(s) >= 20 and (cur is None or i - last >= REB):
        top = s.nlargest(K).index
        cur_new = pd.Series(0.0, index=stocks); cur_new[top] = 1 / K
        cur = cur_new; last = i
start = score.dropna(how="all").index[0]
m = idx > start
W = w[m]
r_on = (W * on[m]).sum(axis=1); r_id = (W * idr[m]).sum(axis=1)
ew_on = on[m].mean(axis=1); ew_id = idr[m].mean(axis=1)
def row(name, a, b):
    ann = lambda x: (1 + x).prod() ** (252 / len(x)) - 1
    sh = lambda x: x.mean() / x.std() * np.sqrt(252)
    tot = a + b
    return dict(name=name, days=len(a), overnight_cagr=ann(a), intraday_cagr=ann(b), total_cagr=ann(tot),
                on_sharpe=sh(a), id_sharpe=sh(b), tot_sharpe=sh(tot),
                on_bps_day=a.mean() * 1e4, id_bps_day=b.mean() * 1e4)
spy_on = opn["AAPL"] * 0  # placeholder
sp = d[d.symbol == "SPY"].set_index("date").sort_index()
s_on = (sp.o930 / sp.c1600.shift(1) - 1)[m.tolist() and sp.index.isin(idx[m])]
s_id = (sp.c1600 / sp.o930 - 1)[sp.index.isin(idx[m])]
res = pd.DataFrame([row("Top-5 dual-momo (live proxy)", r_on, r_id),
                    row("Equal-weight 57 universe", ew_on, ew_id),
                    row("SPY", s_on, s_id)])
pd.set_option("display.width", 200); pd.options.display.float_format = "{:.3f}".format
print(f"window {r_on.index[0].date()} -> {r_on.index[-1].date()}")
print(res.T.to_string(header=False))
# by year, top-5 book (sum of daily returns, %)
yr = pd.DataFrame({"overnight": r_on, "intraday": r_id}).groupby(r_on.index.year).sum() * 100
print(yr.round(1))
# turnover/day-1 effect: does the book's edge sit in names picked? compare selected vs unselected overnight
sel_on = (W.gt(0) * on[m]).sum(axis=1) / 5
print("selection spread (top5 minus universe), bps/day  overnight %.1f  intraday %.1f" % ((r_on - ew_on).mean() * 1e4, (r_id - ew_id).mean() * 1e4))
# t-stats
for n, x in [("top5 overnight", r_on), ("top5 intraday", r_id), ("top5-EW overnight", r_on - ew_on), ("top5-EW intraday", r_id - ew_id)]:
    print(f"{n:22s} t={x.mean() / x.std() * np.sqrt(len(x)):.2f}")
