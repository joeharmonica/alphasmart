#!/usr/bin/env python3
"""
Intraday strategy tests on Alpaca 1-minute bars (IEX feed, data/alpaca_1m.db).

PRE-REGISTERED SPECS — fixed before any result was viewed, no parameter search:

 A  Intraday momentum (Gao et al. 2018): sign of the first-30-minute return
    (prev close -> 10:00) is traded over the last 30 minutes (15:30 -> 16:00),
    same direction.  One unit per symbol, equal-weighted.
 B  Opening-range breakout: range = high/low of 09:30-10:00.  After 10:00,
    the first 1-min close beyond the range triggers a trade in that direction
    at that close; exit at the 16:00 close.  One trade/day max.
 C  Gap fade (cross-sectional): at the open, long the 5 stocks with the most
    negative overnight gap and short the 5 with the most positive; exit at the
    close.  Half long / half short, 1.0 gross.

Costs (round trip, bps of traded notional): reported at 0 (gross), 2 and 6.
Periods: train 2020-08..2023-12, test 2024-01..now.  Regular hours only.

    venv-company/bin/python intraday_tests.py build    # data/intraday_daily.pkl
    venv-company/bin/python intraday_tests.py run
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "alpaca_1m.db"
CACHE = ROOT / "data" / "intraday_daily.pkl"
TZ = "America/New_York"
SPLIT = pd.Timestamp("2024-01-01")


def symbol_daily(con: sqlite3.Connection, sym: str) -> pd.DataFrame:
    df = pd.read_sql("SELECT ts,o,h,l,c FROM bars WHERE symbol=? ORDER BY ts", con, params=(sym,))
    if df.empty:
        return df
    t = pd.to_datetime(df["ts"], utc=True).dt.tz_convert(TZ)
    df["date"] = t.dt.normalize().dt.tz_localize(None)
    df["m"] = t.dt.hour * 60 + t.dt.minute  # minute of day (ET)
    df = df[(df["m"] >= 570) & (df["m"] < 960)]  # 09:30 <= t < 16:00

    out = []
    for date, g in df.groupby("date", sort=True):
        m = g["m"].to_numpy()
        if m[0] > 575 or m[-1] < 955 or len(g) < 60:  # needs open + close coverage (skips half days / thin days)
            continue
        c, h, l = g["c"].to_numpy(), g["h"].to_numpy(), g["l"].to_numpy()
        orm = m < 600
        if not orm.any():
            continue
        orh, orl = h[orm].max(), l[orm].min()
        c1000 = c[orm][-1]
        pre1530 = m < 930
        c1530 = c[pre1530][-1] if pre1530.any() else np.nan
        # ORB: first close after 10:00 outside the range
        after = ~orm
        dir_, entry = 0, np.nan
        if after.any():
            ca = c[after]
            up = np.flatnonzero(ca > orh)
            dn = np.flatnonzero(ca < orl)
            i_up = up[0] if len(up) else 10**9
            i_dn = dn[0] if len(dn) else 10**9
            if i_up < i_dn:
                dir_, entry = 1, ca[i_up]
            elif i_dn < i_up:
                dir_, entry = -1, ca[i_dn]
        out.append((date, g["o"].iloc[0], c1000, c1530, c[-1], orh, orl, dir_, entry))
    d = pd.DataFrame(out, columns=["date", "o930", "c1000", "c1530", "c1600", "orh", "orl", "orb_dir", "orb_entry"])
    d["prev_close"] = d["c1600"].shift(1)
    # only trust prev_close when the previous row is the previous session (no multi-day gap in our data)
    gap_days = d["date"].diff().dt.days
    d.loc[gap_days > 5, "prev_close"] = np.nan
    d["symbol"] = sym
    return d


def build() -> None:
    con = sqlite3.connect(DB)
    syms = [r[0] for r in con.execute("SELECT DISTINCT symbol FROM bars ORDER BY 1")]
    frames = []
    for i, s in enumerate(syms, 1):
        d = symbol_daily(con, s)
        frames.append(d)
        print(f"[{i}/{len(syms)}] {s}: {len(d)} sessions", flush=True)
    pd.concat(frames, ignore_index=True).to_pickle(CACHE)
    print("wrote", CACHE)


def stats(r: pd.Series) -> dict:
    r = r.dropna()
    if len(r) < 20 or r.std() == 0:
        return {}
    return {"n": len(r), "mean_bps": r.mean() * 1e4, "sharpe": r.mean() / r.std() * np.sqrt(252),
            "t": r.mean() / r.std() * np.sqrt(len(r)), "hit": (r > 0).mean(), "total": (1 + r).prod() - 1}


def strat_returns(daily: pd.DataFrame, universe: list[str]) -> dict[str, pd.Series]:
    d = daily[daily["symbol"].isin(universe)].copy()
    out = {}

    a = d.dropna(subset=["prev_close", "c1000", "c1530", "c1600"]).copy()
    a["r"] = np.sign(a["c1000"] / a["prev_close"] - 1) * (a["c1600"] / a["c1530"] - 1)
    out["A momentum (last 30m)"] = a.groupby("date")["r"].mean()

    b = d[d["orb_dir"] != 0].dropna(subset=["orb_entry", "c1600"]).copy()
    b["r"] = b["orb_dir"] * (b["c1600"] / b["orb_entry"] - 1)
    n_sym = d.groupby("date")["symbol"].nunique()
    out["B opening-range breakout"] = (b.groupby("date")["r"].sum() / n_sym).reindex(n_sym.index).fillna(0.0)
    out["_B_trades_per_day"] = b.groupby("date")["r"].count().reindex(n_sym.index).fillna(0.0)

    c = d.dropna(subset=["prev_close", "o930", "c1600"]).copy()
    c["gap"] = c["o930"] / c["prev_close"] - 1
    c["oc"] = c["c1600"] / c["o930"] - 1
    def fade(g: pd.DataFrame) -> float:
        if len(g) < 20:
            return np.nan
        g = g.sort_values("gap")
        return (g["oc"].iloc[:5].mean() - g["oc"].iloc[-5:].mean()) / 2
    out["C gap fade (xs)"] = c.groupby("date").apply(fade, include_groups=False)
    return out


# cost model: round-trip bps charged on traded notional per day
TRADES_PER_DAY = {"A momentum (last 30m)": 1.0, "B opening-range breakout": None, "C gap fade (xs)": 1.0}


def run() -> None:
    daily = pd.read_pickle(CACHE)
    uni = sorted(s for s in daily["symbol"].unique() if s not in ("SPY", "QQQ"))
    print(f"daily table: {len(daily):,} symbol-sessions, {len(uni)} stocks, "
          f"{daily['date'].min().date()} -> {daily['date'].max().date()}\n")

    sets = {"SPY only": ["SPY"], "QQQ only": ["QQQ"], f"{len(uni)}-stock universe": uni}
    for label, syms in sets.items():
        if not set(syms) <= set(daily["symbol"]):
            continue
        rets = strat_returns(daily, syms)
        tpd = rets.pop("_B_trades_per_day")
        print(f"=== {label} ===")
        print(f"{'strategy':28s} {'period':6s} {'cost':>6s} {'mean bps/d':>11s} {'Sharpe':>7s} {'t-stat':>7s} {'hit%':>6s} {'total':>8s}  n")
        for name, r in rets.items():
            for per, mask in (("train", r.index < SPLIT), ("test", r.index >= SPLIT)):
                rr = r[mask]
                for rt in (0, 2, 6):
                    if name.startswith("B"):
                        cost = tpd[mask] * rt / 1e4 / max(len(syms), 1)
                        cost = cost.reindex(rr.index).fillna(0)
                    else:
                        cost = rt / 1e4 * TRADES_PER_DAY[name]
                    s = stats(rr - cost)
                    if s:
                        print(f"{name:28s} {per:6s} {rt:>4d}bp {s['mean_bps']:11.2f} {s['sharpe']:7.2f} {s['t']:7.2f} {s['hit']*100:6.1f} {s['total']*100:7.1f}%  {s['n']}")
        print()
        if label.endswith("universe") and len(syms) > 5:
            print("--- by year, net of 2bp round trip ---")
            yr = pd.DataFrame({k: (v - (tpd.reindex(v.index).fillna(0) * 2e-4 / len(syms) if k.startswith('B') else 2e-4))
                               .groupby(v.index.year).sum() * 100 for k, v in rets.items()})
            print(yr.round(1).to_string(), "\n(sum of daily returns, % — not compounded)\n")


if __name__ == "__main__":
    {"build": build, "run": run}[sys.argv[1]]()
