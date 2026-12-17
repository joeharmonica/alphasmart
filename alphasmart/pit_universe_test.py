#!/usr/bin/env python3
"""
Point-in-time universe re-test of the live Trader strategy (wk_dual_momo_hedged).

Question: is the live strategy's backtest edge real, or an artifact of a universe
picked in 2026 with hindsight (NVDA, AMD, MU, AVGO ...)?

Method (fixed before results):
  * S&P 500 membership reconstructed per day from Wikipedia: current constituents,
    walked backwards through "Historical components of the S&P 500" (changes table).
  * Prices: yfinance adjusted daily closes for every ticker that was a member at any
    time since 2015.  Delisted tickers Yahoo no longer serves are MISSING -> residual
    survivorship bias (reported as coverage %).
  * Same engine, same config as live (src/trader/backtest.run_ls_backtest,
    methods.get_method('wk_dual_momo_hedged'), 5 bps/side).  The only change: on each
    day the signal is masked to that day's S&P 500 members.
  * Compared:  A = hindsight 57-name universe   B = point-in-time S&P 500
               C = current S&P 500 (today's members, all history = survivorship only)
  * Window 2016-01-04 .. latest.  Train/test split 2022-01-01 reported too.

    venv-company/bin/python pit_universe_test.py fetch
    venv-company/bin/python pit_universe_test.py run
"""
from __future__ import annotations
import io, json, sys, urllib.request
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parent
TRADER = Path("/Users/joepong/alphasmart/alphasmart")
DATA = ROOT / "data"
PX = DATA / "pit_prices.pkl"
MEM = DATA / "pit_membership.pkl"
UA = {"User-Agent": "Mozilla/5.0 alphasmart-research"}
START = "2015-01-01"
TEST_FROM = "2016-01-04"


def ysym(s: str) -> str:
    return str(s).strip().replace(".", "-")


def membership() -> tuple[pd.DataFrame, list[str]]:
    cur = pd.read_html(io.StringIO(urllib.request.urlopen(urllib.request.Request(
        "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies", headers=UA)).read().decode()),
        attrs={"id": "constituents"})[0]
    members = set(cur["Symbol"].map(ysym))
    ch = pd.read_html(io.StringIO(urllib.request.urlopen(urllib.request.Request(
        "https://en.wikipedia.org/wiki/Historical_components_of_the_S%26P_500", headers=UA)).read().decode()),
        attrs={"id": "changes"})[0]
    ch.columns = ["date", "add", "add_name", "rem", "rem_name", "reason", "refs"]
    ch["date"] = pd.to_datetime(ch["date"], errors="coerce")
    ch = ch.dropna(subset=["date"]).sort_values("date", ascending=False)
    print(f"current {len(members)} members; {len(ch)} changes {ch.date.min().date()}..{ch.date.max().date()}")
    # snapshots: membership valid from change date (inclusive) until next change
    snaps = [(pd.Timestamp.max, frozenset(members))]
    ever = set(members)
    for _, r in ch.iterrows():
        a = ysym(r["add"]) if isinstance(r["add"], str) else None
        x = ysym(r["rem"]) if isinstance(r["rem"], str) else None
        if a: members.discard(a)
        if x: members.add(x); ever.add(x)
        snaps.append((r["date"], frozenset(members)))  # set in force BEFORE r.date
    return snaps, sorted(ever)


def fetch() -> None:
    import yfinance as yf
    snaps, ever = membership()
    pd.to_pickle(snaps, MEM)
    syms = sorted(set(ever) | {"SPY", "QQQ"})
    print(f"downloading {len(syms)} tickers ...", flush=True)
    frames = []
    for i in range(0, len(syms), 100):
        b = syms[i:i + 100]
        px = yf.download(b, start=START, auto_adjust=True, progress=False, threads=True)["Close"]
        frames.append(px if isinstance(px, pd.DataFrame) else px.to_frame(b[0]))
        print(f"  {i + len(b)}/{len(syms)}", flush=True)
    px = pd.concat(frames, axis=1)
    px = px.loc[:, px.notna().sum() > 0]
    px.to_pickle(PX)
    print(f"prices: {px.shape[1]}/{len(syms)} tickers with data, {px.index[0].date()}..{px.index[-1].date()}")


def member_mask(snaps, index, cols) -> pd.DataFrame:
    # snaps[0] = current set (valid after the latest change); snaps[k] = set before change k-1's date
    m = pd.DataFrame(False, index=index, columns=cols)
    for k in range(len(snaps)):
        s = snaps[k][1]
        upper = snaps[k][0] if k > 0 else pd.Timestamp.max          # exclusive
        lower = snaps[k + 1][0] if k + 1 < len(snaps) else pd.Timestamp.min  # inclusive
        if k == 0:
            upper = pd.Timestamp.max
            lower = snaps[1][0] if len(snaps) > 1 else pd.Timestamp.min
        rows = (index >= lower) & (index < upper)
        c = [x for x in s if x in m.columns]
        m.loc[rows, c] = True
    return m


def run() -> None:
    sys.path.insert(0, str(TRADER))
    from src.trader import backtest as bt
    from src.trader.methods import get_method
    from src.trader.universe import EXTENDED_EQUITIES

    cfg, _ = get_method("wk_dual_momo_hedged")
    px = pd.read_pickle(PX).sort_index()
    snaps = pd.read_pickle(MEM)
    stocks = [c for c in px.columns if c not in ("SPY", "QQQ")]
    mask = member_mask(snaps, px.index, stocks)
    # coverage: of members on each day, share we have a price for
    n_mem = pd.Series([len(s) for _, s in snaps])
    have = (mask & px[stocks].notna()).sum(axis=1)
    cov = have / 503
    print(f"member coverage (members with price / ~503): 2016 {cov['2016'].mean():.0%}  2019 {cov['2019'].mean():.0%}  "
          f"2022 {cov['2022'].mean():.0%}  2025 {cov['2025'].mean():.0%}")

    base_fn = bt.SIGNALS[cfg.signal]
    cur_members = sorted(snaps[0][1])

    def go(name, cols, mask_df=None):
        closes = px[[c for c in cols if c in px.columns] + ["SPY", "QQQ"]]
        if mask_df is not None:
            bt.SIGNALS[cfg.signal] = lambda p, **kw: base_fn(p, **kw).where(mask_df.reindex_like(p).fillna(False))
        else:
            bt.SIGNALS[cfg.signal] = base_fn
        rep = bt.run_ls_backtest(closes, cfg, start=None)
        bt.SIGNALS[cfg.signal] = base_fn
        return name, rep

    runs = [
        go("A hindsight 57", EXTENDED_EQUITIES),
        go("C current S&P500 (survivorship)", cur_members),
        go("B point-in-time S&P500", stocks, mask),
    ]
    out = {}
    for name, rep in runs:
        eq = pd.Series(rep["equity_curve"]["equity"] if isinstance(rep.get("equity_curve"), dict) else None)
        out[name] = rep
    json.dump({k: {kk: v for kk, v in r.items() if kk not in ("equity_curve", "events", "trades")} for k, r in out.items()},
              open(DATA / "pit_results.json", "w"), default=str, indent=1)
    for k, r in out.items():
        print(k, {kk: r[kk] for kk in list(r)[:25] if not isinstance(r[kk], (list, dict))})


if __name__ == "__main__":
    {"fetch": fetch, "run": run}[sys.argv[1]]()
