"""
AlphaSmart Trader — TQQQ IBS paper account (sim, broker-less; never places orders).

IBS = (price - day low) / (day high - day low), measured on QQQ.
    IBS < 0.2 -> hold TQQQ from this close to the next; otherwise cash.
Research: tqqq_test.py / tqqq_signals.py (2015-26 ~31%/yr, max drawdown 43%; 79% since 2000).

Two steps, mirroring how it would be traded live (market-on-close cutoff 15:50 ET):
    signal  run 15:45-15:49 ET: IBS from IEX 1-min QQQ bars through 15:44.
    run     run after the close: fill at TQQQ's official close (SIP) x (1 +/- 2bp),
            0.28bp fee on sells, idle cash earns CASH_APY.
A session with no recorded signal (Mac asleep, early-close day) keeps the previous
position and is logged as "missed".

State: reports/paper_trade/state/tqqq_ibs.{json,equity.jsonl,trades.jsonl,signals.jsonl}
    python -m src.trader.tqqq_ibs_runner signal|run|status
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
from src.trader.overnight_runner import BASE, _keys  # noqa: E402

STATE_ROOT = Path(os.environ.get("OVERNIGHT_STATE_ROOT", _ROOT.parent / "reports" / "paper_trade" / "state"))
CHANNEL = "tqqq_ibs"
ET = ZoneInfo("America/New_York")
THRESH, COST_BPS, FEE_BPS, CASH_APY, INITIAL_CASH = 0.2, 2.0, 0.28, 0.0356, 100_000.0


def _p(sfx: str) -> Path:
    return STATE_ROOT / f"{CHANNEL}{sfx}"


def _append(sfx: str, rec: dict) -> None:
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    with _p(sfx).open("a") as fh:
        fh.write(json.dumps(rec) + "\n")


def _bars(symbol: str, **params) -> list[dict]:
    k, s = _keys()
    out, token = [], None
    while True:
        p = {"symbols": symbol, "limit": 10000, "sort": "asc", **params}
        if token:
            p["page_token"] = token
        req = urllib.request.Request(f"{BASE}?{urllib.parse.urlencode(p)}",
                                     headers={"APCA-API-KEY-ID": k, "APCA-API-SECRET-KEY": s})
        data = json.loads(urllib.request.urlopen(req, timeout=30).read())
        out += data.get("bars", {}).get(symbol, [])
        token = data.get("next_page_token")
        if not token:
            return out


def intraday_ibs(day) -> Optional[dict]:
    """IBS from QQQ 1-min bars 09:30..15:44 ET; None if the session is missing or closed early."""
    utc = lambda h, m: datetime(day.year, day.month, day.day, h, m, tzinfo=ET).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    b = _bars("QQQ", timeframe="1Min", start=utc(9, 30), end=utc(15, 44), feed="iex")
    if len(b) < 200:
        return None
    last = datetime.fromisoformat(b[-1]["t"].replace("Z", "+00:00")).astimezone(ET)
    if (last.hour, last.minute) < (15, 30):
        return None
    hi, lo, c = max(x["h"] for x in b), min(x["l"] for x in b), b[-1]["c"]
    ibs = (c - lo) / (hi - lo) if hi > lo else 0.5
    return {"session": str(day), "ibs": round(ibs, 3), "want_long": bool(ibs < THRESH), "qqq": c}


def cmd_signal(args: argparse.Namespace) -> int:
    now = datetime.now(ET)
    if args.dry_date:
        day = datetime.strptime(args.dry_date, "%Y-%m-%d").date()
        print(intraday_ibs(day) or "no full session")
        return 0
    if not (now.weekday() < 5 and now.hour == 15 and 45 <= now.minute < 50):
        print(f"{now:%F %H:%M} ET is outside the 15:45-15:49 signal window; nothing recorded")
        return 0
    sig = intraday_ibs(now.date())
    if not sig:
        print(f"{now:%F}: no full session (holiday or early close)")
        return 0
    sig["recorded_et"] = f"{now:%F %H:%M:%S}"
    _append(".signals.jsonl", sig)
    print(f"signal {sig['session']}: IBS {sig['ibs']} -> {'TQQQ' if sig['want_long'] else 'cash'}")
    return 0


@dataclass
class Acct:
    equity: float = INITIAL_CASH
    long: bool = False
    last_session: Optional[str] = None
    inception_session: Optional[str] = None
    sessions: int = 0
    trades: int = 0
    interest: float = 0.0
    missed: int = 0


def load() -> Acct:
    return Acct(**json.loads(_p(".json").read_text())) if _p(".json").exists() else Acct()


def cmd_run(_args: argparse.Namespace) -> int:
    a = load()
    now = datetime.now(ET)
    start = a.last_session or str((now - timedelta(days=10)).date())
    start = str(datetime.strptime(start, "%Y-%m-%d").date() - timedelta(days=7))
    rows = [(x["t"][:10], float(x["c"])) for x in _bars("TQQQ", timeframe="1Day", start=start, feed="sip", adjustment="all")]
    if rows and rows[-1][0] == str(now.date()) and (now.hour, now.minute) < (16, 16):
        rows.pop()
    if not rows:
        print("no data")
        return 1
    signals = {}
    if _p(".signals.jsonl").exists():
        for line in _p(".signals.jsonl").read_text().splitlines():
            s = json.loads(line)
            signals[s["session"]] = s
    if not a.last_session:  # first run: open the account in cash at the latest close
        a.last_session = a.inception_session = rows[-1][0]
        _append(".equity.jsonl", {"session": a.last_session, "equity": a.equity, "position": "cash", "action": "inception"})
    done = 0
    for i, (day, c) in enumerate(rows):
        if day <= a.last_session or i == 0:
            continue
        if a.long:
            a.equity *= c / rows[i - 1][1]
        else:
            gap = (datetime.fromisoformat(day) - datetime.fromisoformat(a.last_session)).days
            gain = a.equity * ((1 + CASH_APY) ** (gap / 365) - 1)
            a.interest += gain
            a.equity += gain
        sig = signals.get(day)
        action, want = "hold", a.long
        if sig is None:
            a.missed += 1
            action = "missed"
        else:
            want = sig["want_long"]
            if want != a.long:
                action = "buy" if want else "sell"
                bps = COST_BPS + (FEE_BPS if action == "sell" else 0.0)
                a.equity -= a.equity * bps / 1e4
                a.trades += 1
                _append(".trades.jsonl", {"session": day, "action": action, "tqqq_close": c, "ibs": sig["ibs"], "cost_bps": bps})
        a.long = want
        a.last_session = day
        a.sessions += 1
        done += 1
        _append(".equity.jsonl", {"session": day, "equity": round(a.equity, 2), "ibs": sig and sig["ibs"],
                                  "position": "TQQQ" if a.long else "cash", "action": action})
    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    _p(".json").write_text(json.dumps(asdict(a), indent=2))
    print(f"processed {done} -> {a.last_session}  equity ${a.equity:,.0f}  {'TQQQ' if a.long else 'cash'}  trades {a.trades}  missed {a.missed}")
    return 0


def cmd_status(_args: argparse.Namespace) -> int:
    a = load()
    print(f"inception {a.inception_session}  last {a.last_session}  sessions {a.sessions}  trades {a.trades}  missed {a.missed}")
    print(f"equity ${a.equity:,.2f} ({a.equity / INITIAL_CASH - 1:+.2%})  interest ${a.interest:,.2f}  position {'TQQQ' if a.long else 'cash'}")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(prog="trader.tqqq_ibs_runner")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("signal")
    s.add_argument("--dry-date", default=None, help="print the 15:44 signal for a past date, record nothing")
    s.set_defaults(fn=cmd_signal)
    sub.add_parser("run").set_defaults(fn=cmd_run)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    args = ap.parse_args()
    raise SystemExit(args.fn(args))


if __name__ == "__main__":
    main()
