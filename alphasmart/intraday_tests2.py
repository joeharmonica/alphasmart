#!/usr/bin/env python3
"""
Round 2 intraday/overnight tests (Alpaca 1-min IEX bars, 57 stocks).

PRE-REGISTERED SPECS — written before any result was viewed; no parameter search.
Universe: 57 stocks (SPY/QQQ used only as market factor).  Equal-weight dollar-neutral
long/short, 5 longs + 5 shorts, 0.5 gross per side (1.0 gross).  Train 2020-08..2023-12,
test 2024-01+.  Costs per day on 1.0 gross notional (one round trip): 0 / 2 / 6 bps.
Cost is charged in full every trade even if a name repeats (conservative).

 1a  Tug-of-war, fade:  signal = yesterday's intraday return (open->close, t).  Long the 5 lowest,
     short the 5 highest.  Hold overnight: close t -> open t+1.
 1b  Overnight persistence:  signal = overnight return into day t (close t-1 -> open t).  Long the 5
     highest, short the 5 lowest.  Hold overnight again: close t -> open t+1.
 2a  Residual reversal:  resid_t = r_cc,t - beta*r_SPY,t (beta = trailing 60d OLS vs SPY, through t-1).
     Long the 5 lowest resid, short the 5 highest.  Hold close t -> close t+1.
 2b  Same signal as 2a, but hold open t+1 -> close t+1 (tests whether the reversal lives overnight).
 3   Time-of-day continuation (Heston-Korajczyk-Sadka): 13 half-hour slots 09:30-16:00.  For each
     stock/slot, signal = mean of that slot's return over the previous 20 sessions.  In every slot,
     long the 5 highest signal, short the 5 lowest, held for that slot only.  Costs charged per slot
     trade (13 per day).  Reported per slot and summed.  Unit: bps per slot on 1.0 gross.

    venv-company/bin/python intraday_tests2.py build   # data/halfhour.pkl
    venv-company/bin/python intraday_tests2.py run
"""
from __future__ import annotations
import sqlite3, sys
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "alpaca_1m.db"
HH = ROOT / "data" / "halfhour.pkl"
DAILY = ROOT / "data" / "intraday_daily.pkl"
TZ = "America/New_York"
SPLIT = pd.Timestamp("2024-01-01")
BOUNDS = np.arange(570, 961, 30)  # 570=09:30 ... 960=16:00 -> 14 boundaries, 13 slots
K = 5


def build() -> None:
    con = sqlite3.connect(DB)
    syms = [r[0] for r in con.execute("SELECT DISTINCT symbol FROM bars ORDER BY 1")]
    out = []
    for sym in syms:
        df = pd.read_sql("SELECT ts,o,c FROM bars WHERE symbol=? ORDER BY ts", con, params=(sym,))
        t = pd.to_datetime(df["ts"], utc=True).dt.tz_convert(TZ)
        df["date"] = t.dt.normalize().dt.tz_localize(None)
        df["m"] = t.dt.hour * 60 + t.dt.minute
        df = df[(df["m"] >= 570) & (df["m"] < 960)]
        for date, g in df.groupby("date", sort=True):
            m = g["m"].to_numpy()
            if m[0] > 575 or m[-1] < 955 or len(g) < 60:
                continue
            c = g["c"].to_numpy()
            p = [g["o"].to_numpy()[0]]
            for b in BOUNDS[1:]:
                j = np.searchsorted(m, b) - 1  # last bar strictly before boundary
                p.append(c[j])
            out.append((sym, date, *p))
        print(sym, flush=True)
    cols = ["symbol", "date"] + [f"p{i}" for i in range(len(BOUNDS))]
    pd.DataFrame(out, columns=cols).to_pickle(HH)


def stats(x: pd.Series) -> tuple[float, float, float]:
    x = x.dropna()
    if len(x) < 30 or x.std() == 0:
        return np.nan, np.nan, np.nan
    return x.mean() * 1e4, x.mean() / x.std() * np.sqrt(len(x)), x.mean() / x.std() * np.sqrt(252)


def report(name: str, ret: pd.Series, costs=(0, 2, 6)) -> None:
    print(f"\n== {name}")
    for per, sel in (("train", ret.index < SPLIT), ("test", ret.index >= SPLIT)):
        r = ret[sel]
        cells = []
        for c in costs:
            mu, t, sh = stats(r - c / 1e4)
            cells.append(f"{c}bp: {mu:6.2f} (t={t:5.1f}, Sh={sh:5.2f})")
        print(f"  {per:5s} n={len(r):4d}  " + " | ".join(cells))
    yr = (ret - 2 / 1e4).groupby(ret.index.year).sum() * 100
    print("  by year, net 2bp, sum%: " + "  ".join(f"{y}:{v:+.1f}" for y, v in yr.items()))


def ls_book(signal: pd.DataFrame, fwd: pd.DataFrame, long_low: bool) -> pd.Series:
    """Rank across stocks each day; long k, short k; 0.5 gross per side. signal at t, fwd return realised t->t+1 (aligned to t)."""
    s = signal.where(fwd.notna())
    rk = s.rank(axis=1, method="first")
    n = s.notna().sum(axis=1)
    low = rk <= K
    high = rk.gt(n - K, axis=0)
    lng, sht = (low, high) if long_low else (high, low)
    ret = 0.5 * fwd.where(lng).mean(axis=1) - 0.5 * fwd.where(sht).mean(axis=1)
    return ret[n >= 20]


def run() -> None:
    d = pd.read_pickle(DAILY)
    cal = d[d.symbol == "SPY"].sort_values("date")["date"]
    opn = d.pivot(index="date", columns="symbol", values="o930").reindex(cal)
    cls = d.pivot(index="date", columns="symbol", values="c1600").reindex(cal)
    spy = cls["SPY"]
    st = [c for c in cls.columns if c not in ("SPY", "QQQ")]
    opn, cls = opn[st], cls[st]
    ok = (cal.diff().dt.days <= 5).values  # no multi-day holes
    r_id = cls / opn - 1
    r_on = opn / cls.shift(1) - 1
    r_cc = cls / cls.shift(1) - 1
    nxt_on = r_on.shift(-1)       # realised close t -> open t+1, indexed at t
    nxt_cc = r_cc.shift(-1)
    nxt_id = r_id.shift(-1)
    report("1a  fade intraday -> hold overnight", ls_book(r_id, nxt_on, long_low=True))
    report("1b  overnight persistence -> hold overnight", ls_book(r_on, nxt_on, long_low=False))
    # residual
    rs = spy.pct_change()
    beta = r_cc.rolling(60).cov(rs).div(rs.rolling(60).var(), axis=0).shift(1)
    resid = r_cc.sub(beta.mul(rs, axis=0))
    report("2a  residual reversal close->close", ls_book(resid, nxt_cc, long_low=True))
    report("2b  residual reversal, hold next open->close", ls_book(resid, nxt_id, long_low=True))
    # idea 3
    h = pd.read_pickle(HH)
    h = h[h.symbol.isin(st)]
    P = {i: h.pivot(index="date", columns="symbol", values=f"p{i}") for i in range(14)}
    tot = None
    print("\n== 3  time-of-day continuation (gross bps per slot trade, long-short 1.0 gross)")
    print("  slot   train gross (t)      test gross (t)       test net2   test net6")
    rows = []
    for k in range(13):
        r = P[k + 1] / P[k] - 1
        sig = r.rolling(20, min_periods=15).mean().shift(1)  # previous 20 sessions, same slot
        book = ls_book(sig, r, long_low=False)
        tr, te = book[book.index < SPLIT], book[book.index >= SPLIT]
        a, b = stats(tr), stats(te)
        print(f"  {k:2d} {570+30*k//1:4d}  {a[0]:7.2f} ({a[1]:5.1f})   {b[0]:7.2f} ({b[1]:5.1f})   {b[0]-2:7.2f}   {b[0]-6:7.2f}")
        rows.append(book)
    day = pd.concat(rows, axis=1).sum(axis=1, min_count=10)
    for per, sel in (("train", day.index < SPLIT), ("test", day.index >= SPLIT)):
        x = day[sel]
        mu, t, sh = stats(x)
        print(f"  all slots summed/day {per}: gross {mu:6.2f} bps (t={t:4.1f});  net2 {mu-26:6.1f};  net6 {mu-78:6.1f}")



# ---------------------------------------------------------------------------
# Cost-aware variant: costs charged on actual traded notional (turnover), per side.
# Per-side cost c bps; a name held across periods is not re-charged; flat-between
# holds (overnight / intraday-only) pay entry + exit every day (turnover 2.0).
# ---------------------------------------------------------------------------
SIDE_BPS = (0, 1, 2.5, 5)   # 5 bps/side = the live paper sim; 1 ~ liquid mega-cap half-spread


def weights(signal: pd.DataFrame, fwd: pd.DataFrame, long_low: bool) -> pd.DataFrame:
    s = signal.where(fwd.notna())
    rk = s.rank(axis=1, method="first")
    n = s.notna().sum(axis=1)
    low, high = rk <= K, rk.gt(n - K, axis=0)
    lng, sht = (low, high) if long_low else (high, low)
    w = lng.astype(float) * (0.5 / K) - sht.astype(float) * (0.5 / K)
    return w[n >= 20]


def costed(w: pd.DataFrame, fwd: pd.DataFrame, held: bool) -> tuple[pd.Series, pd.Series]:
    """gross return series and per-day turnover (sum |dw|, entry+exit counted)."""
    gross = (w * fwd.reindex(w.index)).sum(axis=1, min_count=1)
    if held:  # carried to next period: only changes trade; first/last day full
        turn = w.diff().abs().sum(axis=1)
        turn.iloc[0] = w.iloc[0].abs().sum()
    else:     # flat between periods
        turn = w.abs().sum(axis=1) * 2
    return gross, turn


def report_c(name: str, gross: pd.Series, turn: pd.Series) -> None:
    print(f"\n== {name}   (avg turnover/day {turn.mean():.2f}x gross)")
    print("  net bps/day (t) at per-side cost:  " + "   ".join(f"{c:>4}bp" for c in SIDE_BPS))
    for per, sel in (("train", gross.index < SPLIT), ("test", gross.index >= SPLIT)):
        cells = []
        for c in SIDE_BPS:
            net = gross[sel] - turn[sel] * c / 1e4
            mu, t, _ = stats(net)
            cells.append(f"{mu:6.2f}({t:4.1f})")
        print(f"  {per:5s}                               " + "  ".join(cells))
    be = gross.mean() / turn.mean() * 1e4
    print(f"  break-even per-side cost (full sample): {be:.2f} bps")


def run_costed() -> None:
    d = pd.read_pickle(DAILY)
    cal = d[d.symbol == "SPY"].sort_values("date")["date"]
    opn = d.pivot(index="date", columns="symbol", values="o930").reindex(cal)
    cls = d.pivot(index="date", columns="symbol", values="c1600").reindex(cal)
    spy = cls["SPY"]
    st = [c for c in cls.columns if c not in ("SPY", "QQQ")]
    opn, cls = opn[st], cls[st]
    r_id, r_on, r_cc = cls / opn - 1, opn / cls.shift(1) - 1, cls / cls.shift(1) - 1
    n_on, n_cc, n_id = r_on.shift(-1), r_cc.shift(-1), r_id.shift(-1)
    for nm, sig, f, low, held in [
        ("1a fade intraday -> overnight", r_id, n_on, True, False),
        ("1b overnight persistence -> overnight", r_on, n_on, False, False),
    ]:
        w = weights(sig, f, low)
        report_c(nm, *costed(w, f, held))
    rs = spy.pct_change()
    beta = r_cc.rolling(60).cov(rs).div(rs.rolling(60).var(), axis=0).shift(1)
    resid = r_cc.sub(beta.mul(rs, axis=0))
    report_c("2a residual reversal close->close (held)", *costed(weights(resid, n_cc, True), n_cc, True))
    report_c("2b residual reversal next open->close", *costed(weights(resid, n_id, True), n_id, False))
    # idea 3: all slots traded, positions carried slot-to-slot when unchanged
    h = pd.read_pickle(HH)
    h = h[h.symbol.isin(st)]
    P = {i: h.pivot(index="date", columns="symbol", values=f"p{i}") for i in range(14)}
    Ws, gross = [], None
    for k in range(13):
        r = P[k + 1] / P[k] - 1
        sig = r.rolling(20, min_periods=15).mean().shift(1)
        w = weights(sig, r, False)
        Ws.append(w)
        g = (w * r.reindex(w.index)).sum(axis=1, min_count=1)
        gross = g if gross is None else gross.add(g, fill_value=0)
    days = Ws[0].index
    for w in Ws[1:]:
        days = days.intersection(w.index)
    zero = pd.DataFrame(0.0, index=days, columns=Ws[0].columns)
    seq = [zero] + [w.reindex(days).fillna(0) for w in Ws] + [zero]
    turn = sum((seq[i + 1] - seq[i]).abs().sum(axis=1) for i in range(len(seq) - 1))
    report_c("3 time-of-day continuation, all 13 slots", gross.reindex(days), turn)
    # idea 3, last slot only (the one that replicated)
    w = Ws[12]
    r = P[13] / P[12] - 1
    report_c("3-last last-half-hour slot only", *costed(w, r, False))


if __name__ == "__main__":
    {"build": build, "run": run, "costed": run_costed}[sys.argv[1]]()
