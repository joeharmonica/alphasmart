"""
AlphaSmart Trader — QQQ IBS mean-reversion paper sleeve (sim, broker-less).

IBS (Internal Bar Strength) = (close - low) / (high - low): where the close sits in the
day's range, 0 = closed at the low, 1 = closed at the high.

Rule (research: alt_strategies.py S5, ibs_overnight_combo.py; 1,370 trades since 1998,
avg +25 bp, t=4.6, test 2015+ Sharpe ~1.0):
    if QQQ IBS < 0.2 at today's close -> be long 100% QQQ into the next close
    otherwise                          -> flat (cash)
    Consecutive trigger days hold without trading.

Fills (simulated; never touches the Alpaca trading account): at the official close
(SIP daily bar) x (1 +/- COST_BPS).  Live trading would compute IBS a few minutes before
the close and send a market-on-close order; the sim uses the final close (slightly
optimistic).  A zero-cost gross shadow runs alongside.

Idle cash earns CASH_APY, accrued per calendar day while flat (models Alpaca's High-Yield
Cash program on uninvested balances: 3.56% APY advertised Sept 2026, variable, only for
non-pattern-day-trader accounts; IBS holds overnight so it never day-trades).  Update
CASH_APY when Alpaca changes the rate.

State: reports/paper_trade/state/ibs_qqq.{json,equity.jsonl,trades.jsonl}

    python -m src.trader.ibs_runner run [--backfill-from YYYY-MM-DD]
    python -m src.trader.ibs_runner status

Run after the US close (05:30 HK Tue-Sat).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import pandas as pd

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
from src.trader.overnight_runner import BASE, _keys  # noqa: E402

import urllib.parse, urllib.request  # noqa: E402

STATE_ROOT = Path(os.environ.get("OVERNIGHT_STATE_ROOT", _ROOT.parent / "reports" / "paper_trade" / "state"))
CHANNEL = "ibs_qqq"
SYMBOL = "QQQ"
THRESH = 0.2
INITIAL_CASH = 100_000.0
COST_BPS = 1.0
CASH_APY = 0.0356


def fetch_ohlc(start: str) -> pd.DataFrame:
    k, s = _keys()
    rows, token = [], None
    while True:
        p = {"symbols": SYMBOL, "timeframe": "1Day", "start": start, "feed": "sip",
             "adjustment": "all", "limit": 10000, "sort": "asc"}
        if token:
            p["page_token"] = token
        req = urllib.request.Request(f"{BASE}?{urllib.parse.urlencode(p)}",
                                     headers={"APCA-API-KEY-ID": k, "APCA-API-SECRET-KEY": s})
        data = json.loads(urllib.request.urlopen(req, timeout=30).read())
        rows += [(b["t"][:10], b["h"], b["l"], b["c"]) for b in data.get("bars", {}).get(SYMBOL, [])]
        token = data.get("next_page_token")
        if not token:
            break
    df = pd.DataFrame(rows, columns=["date", "h", "l", "c"])
    df["date"] = pd.to_datetime(df["date"])
    return df.set_index("date")


@dataclass
class Acct:
    equity: float = INITIAL_CASH
    gross_equity: float = INITIAL_CASH
    long: bool = False
    entry_px: Optional[float] = None
    last_session: Optional[str] = None
    inception_session: Optional[str] = None
    sessions: int = 0
    trades: int = 0
    interest: float = 0.0               # cumulative cash interest credited (net account)


def _p(sfx: str) -> Path:
    return STATE_ROOT / f"{CHANNEL}{sfx}"


def load() -> Acct:
    return Acct(**json.loads(_p(".json").read_text())) if _p(".json").exists() else Acct()


def _append(sfx: str, rec: dict) -> None:
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    with _p(sfx).open("a") as fh:
        fh.write(json.dumps(rec) + "\n")


def cmd_run(args: argparse.Namespace) -> int:
    a = load()
    start = args.backfill_from or a.last_session or (datetime.now(timezone.utc) - timedelta(days=10)).strftime("%Y-%m-%d")
    df = fetch_ohlc((pd.Timestamp(start) - timedelta(days=7)).strftime("%Y-%m-%d"))
    # only completed sessions: drop today's bar if the US session may still be open
    now_et = pd.Timestamp.now(tz="America/New_York")
    if len(df) and df.index[-1].date() == now_et.date() and now_et.hour < 16:
        df = df.iloc[:-1]
    if args.backfill_from:
        todo = [d for d in df.index if d >= pd.Timestamp(args.backfill_from)]
    elif a.last_session:
        todo = [d for d in df.index if d > pd.Timestamp(a.last_session)]
    else:
        todo = list(df.index[-1:])
    if not todo:
        print("no new sessions")
        return 0
    k = COST_BPS / 1e4
    prev_c = None
    for d in todo:
        i = df.index.get_loc(d)
        c, h, l = (float(df.at[d, x]) for x in ("c", "h", "l"))
        prev_c = float(df["c"].iloc[i - 1]) if i > 0 else None
        # 1. mark the open position from previous close to today's close
        pnl_n = pnl_g = 0.0
        if not a.long and a.last_session:
            days = (d - pd.Timestamp(a.last_session)).days
            f = (1 + CASH_APY) ** (days / 365) - 1
            a.interest += a.equity * f
            a.equity *= 1 + f
            a.gross_equity *= 1 + f
        if a.long and prev_c:
            r = c / prev_c - 1
            pnl_n, pnl_g = a.equity * r, a.gross_equity * r
            a.equity += pnl_n
            a.gross_equity += pnl_g
        # 2. today's IBS decides tomorrow's position; trade at today's close only on a change
        ibs = (c - l) / (h - l) if h > l else 0.5
        want = bool(ibs < THRESH)
        action = "hold" if want == a.long else ("buy" if want else "sell")
        if action != "hold":
            a.equity -= a.equity * k
            a.trades += 1
            _append(".trades.jsonl", {"session": str(d.date()), "action": action, "px": round(c, 4),
                                      "ibs": round(ibs, 3), "cost_bps": COST_BPS})
        a.long = want
        a.entry_px = c if (want and action == "buy") else (a.entry_px if want else None)
        a.last_session = str(d.date())
        a.inception_session = a.inception_session or a.last_session
        a.sessions += 1
        _append(".equity.jsonl", {"session": a.last_session, "equity": round(a.equity, 2),
                                  "gross_equity": round(a.gross_equity, 2), "ibs": round(ibs, 3),
                                  "position": "long" if a.long else "cash", "action": action})
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    _p(".json").write_text(json.dumps(asdict(a), indent=2))
    print(f"processed {len(todo)} session(s) -> {a.last_session}  net ${a.equity:,.0f}  gross ${a.gross_equity:,.0f}  "
          f"position {'LONG QQQ' if a.long else 'cash'}  trades {a.trades}")
    return 0


def cmd_status(_a: argparse.Namespace) -> int:
    a = load()
    if not a.sessions:
        print("IBS sleeve: no sessions yet")
        return 0
    print(f"inception {a.inception_session}  last {a.last_session}  sessions {a.sessions}  trades {a.trades}")
    print(f"net   ${a.equity:,.2f} ({a.equity / INITIAL_CASH - 1:+.2%})")
    print(f"gross ${a.gross_equity:,.2f} ({a.gross_equity / INITIAL_CASH - 1:+.2%})")
    print(f"cash interest earned ${a.interest:,.2f} at {CASH_APY:.2%} APY")
    print(f"position: {'LONG QQQ since close ' + str(a.entry_px) if a.long else 'cash'}")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(prog="trader.ibs_runner")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--backfill-from", default=None)
    r.set_defaults(fn=cmd_run)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    args = ap.parse_args()
    raise SystemExit(args.fn(args))


if __name__ == "__main__":
    main()
