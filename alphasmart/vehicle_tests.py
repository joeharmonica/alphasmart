#!/usr/bin/env python3
"""
Overnight vs intraday across Alpaca-tradable vehicles.

PRE-REGISTERED SPECS (fixed before results; no parameter search)
 Part 1 (SPY, QQQ; Alpaca 1-min IEX, data/intraday_daily.pkl, 2020-08..now):
   ON   long close(t) -> open(t+1) every day.
   ID   long open(t) -> close(t) every day.
   ONf  ON only when close(t) > its own 200-day mean (otherwise flat).
   BH   buy & hold (reference).
   Costs: per side 0 / 0.5 / 1 / 2 bps; ON and ID pay one round trip (2 sides) per day.
 Part 2 (other ETFs, daily bars Alpaca IEX 2017-01..now): same ON / ID per instrument.
 Part 3 (crypto BTC/USD, ETH/USD; 30-min bars): "US overnight" = 16:00 ET -> 09:30 ET next
   session day, "US day" = 09:30 -> 16:00 ET, on weekdays only; plus weekend (Fri 16:00 -> Mon 09:30).
 Train/test split 2024-01-01.  Break-even per-side cost = mean daily gross / 2.

    venv-company/bin/python vehicle_tests.py spyqqq | etfs | crypto
"""
from __future__ import annotations
import json, os, sys, time, urllib.parse, urllib.request
from pathlib import Path
import numpy as np, pandas as pd

ROOT = Path(__file__).resolve().parent
SPLIT = pd.Timestamp("2024-01-01")
ENV = Path(os.environ.get("ALPHASMART_ENV", "/Users/joepong/alphasmart/alphasmart/.env"))
COSTS = (0, 0.5, 1, 2)


def keys():
    env = dict(os.environ)
    for line in ENV.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1); env.setdefault(k.strip(), v.strip())
    return env["ALPACA_API_KEY"], env.get("ALPACA_SECRET") or env["ALPACA_API_SECRET"]


def api(url: str, params: dict) -> list[dict]:
    k, s = keys()
    out, token = [], None
    while True:
        p = dict(params)
        if token: p["page_token"] = token
        req = urllib.request.Request(f"{url}?{urllib.parse.urlencode(p)}", headers={"APCA-API-KEY-ID": k, "APCA-API-SECRET-KEY": s})
        for a in range(6):
            try:
                data = json.loads(urllib.request.urlopen(req, timeout=40).read()); break
            except Exception:
                time.sleep(3 * 2 ** a)
        else:
            raise RuntimeError("api failed")
        out.append(data); print('page', len(out), flush=True, file=sys.stderr)
        token = data.get("next_page_token")
        if not token: return out


def tstat(x: pd.Series):
    x = x.dropna()
    return (x.mean() * 1e4, x.mean() / x.std() * np.sqrt(len(x)), x.mean() / x.std() * np.sqrt(252)) if len(x) > 30 and x.std() > 0 else (np.nan,) * 3


def line(name: str, r: pd.Series, rts_per_day: float = 1.0) -> None:
    """r: daily gross return series for a strategy paying `rts_per_day` round trips on days it trades (approx: every row)."""
    cells = []
    for per, sel in (("tr", r.index < SPLIT), ("te", r.index >= SPLIT)):
        x = r[sel]
        mu, t, sh = tstat(x)
        cells.append(f"{per}: {mu:6.2f}bp t={t:5.1f} Sh={sh:5.2f}")
    be = r.mean() * 1e4 / 2
    net = " ".join(f"{c}:{(r[r.index >= SPLIT].mean()*1e4 - 2*c):+6.2f}" for c in COSTS)
    print(f"  {name:12s} {cells[0]} | {cells[1]} | test net/side [{net}] | BE/side {be:5.2f}bp")


def spyqqq() -> None:
    d = pd.read_pickle(ROOT / "data" / "intraday_daily.pkl")
    for sym in ("SPY", "QQQ"):
        g = d[d.symbol == sym].sort_values("date").set_index("date")
        c, o = g["c1600"], g["o930"]
        on = (o / c.shift(1) - 1).where(g.index.to_series().diff().dt.days <= 5)
        idr = c / o - 1
        cc = c.pct_change()
        filt = (c > c.rolling(200).mean()).shift(0)  # known at close t, trade overnight t->t+1
        on_next = on.shift(-1)
        onf = on_next.where(filt)       # flat when below 200d
        print(f"\n== {sym}  {g.index[0].date()}..{g.index[-1].date()}  n={len(g)}")
        line("ON", on.dropna()); line("ID", idr.dropna())
        line("ONf (200d)", onf.dropna().rename("x"))
        mu, t, sh = tstat(cc.dropna()); print(f"  BH           all: {mu:6.2f}bp/day t={t:4.1f} Sh={sh:4.2f}   ON share of cum log-return: "
              f"{np.log1p(on.dropna()).sum()/ (np.log1p(on.dropna()).sum()+np.log1p(idr.dropna()).sum()):.0%}")
        yr = pd.DataFrame({"ON": on, "ID": idr}).groupby(on.index.year).sum() * 100
        print("  by year %: " + "  ".join(f"{y}: ON {r.ON:+.1f}/ID {r.ID:+.1f}" for y, r in yr.iterrows()))


ETFS = ["SPY","QQQ","IWM","DIA","XLK","XLF","XLE","XLV","XLY","XLP","XLI","XLU","XLB","SMH","TLT","IEF","HYG","LQD","GLD","SLV","USO","EEM","EFA","VNQ"]


def etfs() -> None:
    rows = []
    for page in api("https://data.alpaca.markets/v2/stocks/bars", {"symbols": ",".join(ETFS), "timeframe": "1Day",
                    "start": "2017-01-01", "feed": "iex", "adjustment": "all", "limit": 10000, "sort": "asc"}):
        for s, bars in page.get("bars", {}).items():
            rows += [(b["t"][:10], s, b["o"], b["c"]) for b in bars]
    df = pd.DataFrame(rows, columns=["date", "s", "o", "c"]); df["date"] = pd.to_datetime(df["date"])
    print(f"fetched {len(df)} daily bars, {df.s.nunique()} symbols, {df.date.min().date()}..{df.date.max().date()}")
    print("\nper-ETF  ON = close->next open, ID = open->close  (bps/day gross; test net at 1 bp/side)")
    print(f"  {'sym':5s} {'n':>5s} | {'ON all':>8s} {'t':>5s} | {'ID all':>8s} {'t':>5s} | {'ON test':>8s} {'t':>5s} | {'ID test':>8s} | ON net@1bp test | BE/side(ON)")
    for s in ETFS:
        g = df[df.s == s].set_index("date").sort_index()
        if len(g) < 300: print(f"  {s}: thin ({len(g)})"); continue
        cal_ok = g.index.to_series().diff().dt.days <= 5
        on = (g.o / g.c.shift(1) - 1).where(cal_ok).dropna(); idr = (g.c / g.o - 1).dropna()
        a, b = tstat(on), tstat(idr)
        ta, tb = tstat(on[on.index >= SPLIT]), tstat(idr[idr.index >= SPLIT])
        print(f"  {s:5s} {len(on):5d} | {a[0]:8.2f} {a[1]:5.1f} | {b[0]:8.2f} {b[1]:5.1f} | {ta[0]:8.2f} {ta[1]:5.1f} | {tb[0]:8.2f} | {ta[0]-2:+8.2f}       | {on.mean()*1e4/2:5.2f}")


def crypto() -> None:
    for sym in ("BTC/USD", "ETH/USD"):
        rows = []
        for page in api("https://data.alpaca.markets/v1beta3/crypto/us/bars", {"symbols": sym, "timeframe": "30Min",
                        "start": "2022-01-01T00:00:00Z", "limit": 10000, "sort": "asc"}):
            rows += [(b["t"], b["o"], b["c"]) for b in page["bars"].get(sym, [])]
        df = pd.DataFrame(rows, columns=["t", "o", "c"])
        t = pd.to_datetime(df.t, utc=True).dt.tz_convert("America/New_York")
        df["m"] = (t.dt.hour * 60 + t.dt.minute).values; df["d"] = t.dt.normalize().dt.tz_localize(None).values
        def px(day, mm, col):  # price at a 30-min bar
            r = df[(df.d == day) & (df.m == mm)]
            return r[col].iloc[0] if len(r) else np.nan
        o930 = df[df.m == 570].set_index("d")["o"]; c1530 = df[df.m == 930].set_index("d")["c"]  # 15:30 bar close = 16:00
        days = o930.index.intersection(c1530.index)
        o930, c1600 = o930.loc[days], c1530.loc[days]
        wk = pd.Series(days.dayofweek, index=days)
        day = (c1600 / o930 - 1)
        on = (o930 / c1600.shift(1) - 1).where(days.to_series().diff().dt.days <= 5)  # weekday overnight (Tue-Fri) and weekend (Mon)
        mon = on.where(wk == 0); other = on.where(wk != 0)
        print(f"\n== {sym}  {days[0].date()}..{days[-1].date()}  n={len(days)} weekdays")
        for nm, x in (("US day 09:30-16:00", day), ("US overnight (Tue-Fri)", other), ("Weekend (Fri->Mon open)", mon)):
            x = x.dropna(); a, b = tstat(x), tstat(x[x.index >= SPLIT])
            print(f"  {nm:24s} all {a[0]:7.2f}bp t={a[1]:5.1f} | test {b[0]:7.2f}bp t={b[1]:5.1f}   n={len(x)}")


if __name__ == "__main__":
    {"spyqqq": spyqqq, "etfs": etfs, "crypto": crypto}[sys.argv[1]]()
