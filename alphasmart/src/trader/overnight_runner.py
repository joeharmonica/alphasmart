"""
AlphaSmart Trader — overnight-only paper account (sim, broker-less).

Same signal and stock selection as the live book (wk_dual_momo_hedged long
side: dual-momentum top-5, re-selected every 21 trading days) but held ONLY
overnight: buy the prior close, sell the next open, flat intraday.

Why: research (overnight_vs_intraday.py) showed the top-5 book's return is
~all overnight (+30% CAGR) with ~0 intraday.  Daily round trips cost
2 x COST_BPS x 2 sides per day, so the gross edge (~11 bps/day) is eaten by
costs unless real fills are better than the sim assumes.  This account
measures that drag forward in time, alongside a zero-cost "gross" shadow.

Fills (all simulated; never touches the Alpaca trading account):
    buy  at prior-session close x (1 + COST_BPS)
    sell at this session's first IEX print (daily-bar open) x (1 - COST_BPS)
Prices: Alpaca market-data API, free IEX feed, split-adjusted daily bars.

State (reports/paper_trade/state/, separate channel from the live book):
    overnight_trader.json         account + selection
    overnight_trader.equity.jsonl one record per session
    overnight_trader.trades.jsonl per-name legs

    python -m src.trader.overnight_runner run [--backfill-from YYYY-MM-DD]
    python -m src.trader.overnight_runner status

Run after the US open (>= 09:35 ET), e.g. 23:00 HK weekdays.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import pandas as pd

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))

from src.trader.backtest import score_dual_momentum  # noqa: E402
from src.trader.universe import EXTENDED_EQUITIES  # noqa: E402

STATE_ROOT = Path(os.environ.get("OVERNIGHT_STATE_ROOT", _ROOT.parent / "reports" / "paper_trade" / "state"))
CHANNEL = "overnight_trader"
INITIAL_CASH = 100_000.0
COST_BPS = 5.0
TOP_K = 5
RESELECT_DAYS = 21
HISTORY_DAYS = 420  # calendar days of daily bars (>= 126 trading days warm-up)
BASE = "https://data.alpaca.markets/v2/stocks/bars"
ENV = _ROOT / ".env"


def _keys() -> tuple[str, str]:
    env = dict(os.environ)
    if ENV.exists():
        for line in ENV.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip())
    return env["ALPACA_API_KEY"], env.get("ALPACA_SECRET") or env["ALPACA_API_SECRET"]


def fetch_daily(symbols: list[str], start: str, feed: str = "iex") -> pd.DataFrame:
    """Long frame: date, symbol, o, c (split-adjusted daily bars; feed iex or sip)."""
    key, secret = _keys()
    rows, token = [], None
    while True:
        params = {"symbols": ",".join(symbols), "timeframe": "1Day", "start": start,
                  "feed": feed, "adjustment": "split", "limit": 10000, "sort": "asc"}
        if token:
            params["page_token"] = token
        req = urllib.request.Request(f"{BASE}?{urllib.parse.urlencode(params)}",
                                     headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})
        for attempt in range(6):
            try:
                data = json.loads(urllib.request.urlopen(req, timeout=30).read())
                break
            except (urllib.error.URLError, TimeoutError, OSError):
                time.sleep(3 * 2 ** attempt)
        else:
            raise RuntimeError("Alpaca data API unreachable")
        for sym, bars in data.get("bars", {}).items():
            for b in bars:
                rows.append((b["t"][:10], sym, b["o"], b["c"]))
        token = data.get("next_page_token")
        if not token:
            break
    df = pd.DataFrame(rows, columns=["date", "symbol", "o", "c"])
    df["date"] = pd.to_datetime(df["date"])
    return df


@dataclass
class OvernightAccount:
    equity: float = INITIAL_CASH          # net of costs
    gross_equity: float = INITIAL_CASH    # same trades, zero cost (shadow)
    selection: list[str] = field(default_factory=list)
    last_select_date: Optional[str] = None
    last_session: Optional[str] = None
    inception_session: Optional[str] = None
    sessions: int = 0


def _path(suffix: str) -> Path:
    return STATE_ROOT / f"{CHANNEL}{suffix}"


def load() -> OvernightAccount:
    p = _path(".json")
    return OvernightAccount(**json.loads(p.read_text())) if p.exists() else OvernightAccount()


def save(a: OvernightAccount) -> None:
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    _path(".json").write_text(json.dumps(asdict(a), indent=2))


def _append(suffix: str, rec: dict) -> None:
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    with _path(suffix).open("a") as fh:
        fh.write(json.dumps(rec) + "\n")


def cmd_run(args: argparse.Namespace) -> int:
    acct = load()
    today = pd.Timestamp(datetime.now(timezone.utc).date())
    start = (today - timedelta(days=HISTORY_DAYS)).strftime("%Y-%m-%d")
    df = fetch_daily(EXTENDED_EQUITIES, start)
    close = df.pivot(index="date", columns="symbol", values="c").sort_index()
    opn = df.pivot(index="date", columns="symbol", values="o").sort_index()
    if len(close) < 130:
        print(f"not enough history ({len(close)} bars)")
        return 1
    dates = list(close.index)
    floor = args.backfill_from or acct.last_session
    if not acct.last_session and not args.backfill_from:
        # fresh account, no backfill: begin with the latest completed open
        floor = str(dates[-2].date())
    todo = [d for d in dates[1:] if d > pd.Timestamp(floor)] if floor else []
    if args.backfill_from:
        todo = [d for d in dates[1:] if d >= pd.Timestamp(args.backfill_from)]
    if not todo:
        print("no new sessions to process")
        return 0
    score = score_dual_momentum(close)
    done = 0
    for d in todo:
        i = dates.index(d)
        prev = dates[i - 1]
        # 1. (re)select using information through prev close only
        stale = (acct.last_select_date is None or
                 (i - dates.index(pd.Timestamp(acct.last_select_date))) >= RESELECT_DAYS
                 if acct.last_select_date and pd.Timestamp(acct.last_select_date) in close.index else True)
        if stale or not acct.selection:
            s = score.loc[prev].dropna()
            s = s[[c for c in s.index if pd.notna(close.loc[prev, c]) and pd.notna(opn.loc[d].get(c))]]
            acct.selection = list(s.nlargest(TOP_K).index)
            acct.last_select_date = str(prev.date())
        # 2. overnight round trip prev close -> d open
        legs, pnl_net, pnl_gross = [], 0.0, 0.0
        per = acct.equity / TOP_K
        per_g = acct.gross_equity / TOP_K
        c = COST_BPS / 1e4
        for sym in acct.selection:
            pc, o = close.loc[prev, sym], opn.loc[d, sym]
            if pd.isna(pc) or pd.isna(o):
                legs.append({"symbol": sym, "skipped": "missing price"})
                continue
            buy, sell = pc * (1 + c), o * (1 - c)
            r_net, r_gross = sell / buy - 1, o / pc - 1
            pnl_net += per * r_net
            pnl_gross += per_g * r_gross
            legs.append({"symbol": sym, "buy_px": round(pc, 4), "sell_px": round(o, 4),
                         "ret_gross_bps": round(r_gross * 1e4, 1), "ret_net_bps": round(r_net * 1e4, 1)})
        acct.equity += pnl_net
        acct.gross_equity += pnl_gross
        acct.last_session = str(d.date())
        acct.inception_session = acct.inception_session or str(d.date())
        acct.sessions += 1
        _append(".trades.jsonl", {"session": acct.last_session, "buy_at_close_of": str(prev.date()), "legs": legs})
        _append(".equity.jsonl", {"session": acct.last_session, "equity": round(acct.equity, 2),
                                  "gross_equity": round(acct.gross_equity, 2),
                                  "pnl_net": round(pnl_net, 2), "pnl_gross": round(pnl_gross, 2),
                                  "selection": acct.selection})
        done += 1
    save(acct)
    print(f"processed {done} session(s) -> {acct.last_session}  net ${acct.equity:,.0f}  gross ${acct.gross_equity:,.0f}")
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    a = load()
    if not a.sessions:
        print("overnight account: no sessions yet")
        return 0
    print(f"inception {a.inception_session}  last {a.last_session}  sessions {a.sessions}")
    print(f"net   ${a.equity:,.2f} ({a.equity / INITIAL_CASH - 1:+.2%})")
    print(f"gross ${a.gross_equity:,.2f} ({a.gross_equity / INITIAL_CASH - 1:+.2%})  "
          f"cost drag ${a.gross_equity - a.equity:,.2f}")
    print(f"selection {a.selection} (picked {a.last_select_date})")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(prog="trader.overnight_runner")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--backfill-from", default=None, help="replay sessions from this date (validation)")
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("status")
    s.set_defaults(fn=cmd_status)
    args = ap.parse_args()
    raise SystemExit(args.fn(args))


if __name__ == "__main__":
    main()
