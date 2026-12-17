"""
AlphaSmart Trader — QQQ overnight-only paper account (sim, broker-less).

Holds 100% QQQ strictly overnight (SPY dropped 2026-12-17: its overnight edge was
~0 out of sample 2000-2020; QQQ positive in every period, strategy_retest.py T3): buy the prior close, sell the
next open, flat intraday.  Research (vehicle_tests.py): overnight carried
83-90% of SPY/QQQ cumulative return; break-even ~2.1-2.7 bps per side.

Fills: buy prior close x (1 + COST_BPS), sell next open x (1 - COST_BPS), COST_BPS=1
(liquid-ETF limit/auction execution).  A zero-cost gross shadow runs alongside.
Prices: Alpaca SIP (consolidated) daily bars; free plan serves SIP older than 15 min.
IEX first prints overstated the overnight edge (see strategy_retest.py T3).  Never touches the Alpaca trading account.

State: reports/paper_trade/state/overnight_etf.{json,equity.jsonl,trades.jsonl}

    python -m src.trader.overnight_etf_runner run [--backfill-from YYYY-MM-DD]
    python -m src.trader.overnight_etf_runner status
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
from src.trader.overnight_runner import fetch_daily  # noqa: E402

STATE_ROOT = Path(os.environ.get("OVERNIGHT_STATE_ROOT", _ROOT.parent / "reports" / "paper_trade" / "state"))
CHANNEL = "overnight_etf"
SYMBOLS = ["QQQ"]
INITIAL_CASH = 100_000.0
COST_BPS = 1.0


@dataclass
class Acct:
    equity: float = INITIAL_CASH
    gross_equity: float = INITIAL_CASH
    last_session: Optional[str] = None
    inception_session: Optional[str] = None
    sessions: int = 0


def _p(suffix: str) -> Path:
    return STATE_ROOT / f"{CHANNEL}{suffix}"


def load() -> Acct:
    return Acct(**json.loads(_p(".json").read_text())) if _p(".json").exists() else Acct()


def _append(suffix: str, rec: dict) -> None:
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    with _p(suffix).open("a") as fh:
        fh.write(json.dumps(rec) + "\n")


def cmd_run(args: argparse.Namespace) -> int:
    a = load()
    start = (datetime.now(timezone.utc) - timedelta(days=30 if not args.backfill_from else 4000)).strftime("%Y-%m-%d")
    if args.backfill_from:
        start = args.backfill_from
        start = (pd.Timestamp(start) - timedelta(days=7)).strftime("%Y-%m-%d")
    df = fetch_daily(SYMBOLS, start, feed="sip")  # consolidated open = auction price (MOO-like)
    close = df.pivot(index="date", columns="symbol", values="c").sort_index()
    opn = df.pivot(index="date", columns="symbol", values="o").sort_index()
    dates = list(close.index)
    if args.backfill_from:
        todo = [d for d in dates[1:] if d >= pd.Timestamp(args.backfill_from)]
    elif a.last_session:
        todo = [d for d in dates[1:] if d > pd.Timestamp(a.last_session)]
    else:
        todo = dates[-1:] if len(dates) > 1 else []
    if not todo:
        print("no new sessions")
        return 0
    c = COST_BPS / 1e4
    for d in todo:
        prev = dates[dates.index(d) - 1]
        legs, pn, pg = [], 0.0, 0.0
        for s in SYMBOLS:
            pc, o = close.loc[prev, s], opn.loc[d, s]
            if pd.isna(pc) or pd.isna(o):
                legs.append({"symbol": s, "skipped": "missing price"})
                continue
            pn += a.equity / len(SYMBOLS) * ((o * (1 - c)) / (pc * (1 + c)) - 1)
            pg += a.gross_equity / len(SYMBOLS) * (o / pc - 1)
            legs.append({"symbol": s, "buy_px": round(pc, 4), "sell_px": round(o, 4),
                         "ret_gross_bps": round((o / pc - 1) * 1e4, 1)})
        a.equity += pn
        a.gross_equity += pg
        a.last_session = str(d.date())
        a.inception_session = a.inception_session or a.last_session
        a.sessions += 1
        _append(".trades.jsonl", {"session": a.last_session, "buy_at_close_of": str(prev.date()), "legs": legs})
        _append(".equity.jsonl", {"session": a.last_session, "equity": round(a.equity, 2),
                                  "gross_equity": round(a.gross_equity, 2),
                                  "pnl_net": round(pn, 2), "pnl_gross": round(pg, 2)})
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    _p(".json").write_text(json.dumps(asdict(a), indent=2))
    print(f"processed {len(todo)} session(s) -> {a.last_session}  net ${a.equity:,.0f}  gross ${a.gross_equity:,.0f}")
    return 0


def cmd_status(_a: argparse.Namespace) -> int:
    a = load()
    if not a.sessions:
        print("overnight ETF account: no sessions yet")
        return 0
    print(f"inception {a.inception_session}  last {a.last_session}  sessions {a.sessions}")
    print(f"net   ${a.equity:,.2f} ({a.equity / INITIAL_CASH - 1:+.2%})")
    print(f"gross ${a.gross_equity:,.2f} ({a.gross_equity / INITIAL_CASH - 1:+.2%})  cost drag ${a.gross_equity - a.equity:,.2f}")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(prog="trader.overnight_etf_runner")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--backfill-from", default=None)
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("status")
    s.set_defaults(fn=cmd_status)
    args = ap.parse_args()
    raise SystemExit(args.fn(args))


if __name__ == "__main__":
    main()
