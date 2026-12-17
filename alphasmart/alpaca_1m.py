#!/usr/bin/env python3
"""
Alpaca 1-minute bar history -> local SQLite (data/alpaca_1m.db).

Free IEX feed: prices are IEX-only, volume is a fraction of consolidated volume.
Resumable: each symbol continues from its last stored bar.

    venv-company/bin/python alpaca_1m.py                 # universe + SPY/QQQ
    venv-company/bin/python alpaca_1m.py AAPL MSFT       # specific symbols
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import sqlite3
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "alpaca_1m.db"
ENV = Path(os.environ.get("ALPHASMART_ENV", "/Users/joepong/alphasmart/alphasmart/.env"))
START = "2020-07-27T00:00:00Z"  # first date the free IEX feed serves 1-minute bars
BASE = "https://data.alpaca.markets/v2/stocks/bars"
MIN_INTERVAL = 60 / 190  # stay under the 200 req/min account limit

sys.path.insert(0, str(ROOT))
from company_bridge import UNIVERSE  # noqa: E402  (same 57 names as src/trader/universe.py)

MARKET_SYMBOLS = ["SPY", "QQQ"]


def load_keys() -> tuple[str, str]:
    env = dict(os.environ)
    if ENV.exists():
        for line in ENV.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip())
    return env["ALPACA_API_KEY"], env.get("ALPACA_SECRET") or env["ALPACA_API_SECRET"]


KEY, SECRET = load_keys()
_last = [0.0]


def get(params: dict) -> dict:
    wait = MIN_INTERVAL - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    url = f"{BASE}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"APCA-API-KEY-ID": KEY, "APCA-API-SECRET-KEY": SECRET})
    for attempt in range(8):
        _last[0] = time.time()
        try:
            return json.loads(urllib.request.urlopen(req, timeout=30).read())
        except urllib.error.HTTPError as e:
            if e.code == 429:
                reset = int(e.headers.get("X-Ratelimit-Reset", "0") or 0)
                time.sleep(max(5, min(65, reset - time.time() + 1)) if reset else 30)
                continue
            if e.code >= 500:
                time.sleep(5 * (attempt + 1))
                continue
            raise RuntimeError(f"HTTP {e.code}: {e.read()[:200]!r}")
        except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError,
                http.client.HTTPException, ssl.SSLError, OSError):
            # transient network failure (timeout, reset, dropped connection)
            time.sleep(min(60, 3 * 2 ** attempt))
            continue
    raise RuntimeError("gave up after retries")


def connect() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB, timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("""CREATE TABLE IF NOT EXISTS bars (
        symbol TEXT NOT NULL, ts TEXT NOT NULL,
        o REAL, h REAL, l REAL, c REAL, v INTEGER, n INTEGER, vw REAL,
        PRIMARY KEY (symbol, ts))""")
    return con


def fetch_symbol(con: sqlite3.Connection, sym: str, end: str) -> int:
    last = con.execute("SELECT MAX(ts) FROM bars WHERE symbol=?", (sym,)).fetchone()[0]
    start = START if not last else (datetime.fromisoformat(last) + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    total, token = 0, None
    while True:
        params = {"symbols": sym, "timeframe": "1Min", "start": start, "end": end,
                  "feed": "iex", "limit": 10000, "adjustment": "split", "sort": "asc"}
        if token:
            params["page_token"] = token
        data = get(params)
        rows = data.get("bars", {}).get(sym, [])
        if rows:
            con.executemany(
                "INSERT OR REPLACE INTO bars VALUES (?,?,?,?,?,?,?,?,?)",
                [(sym, r["t"], r["o"], r["h"], r["l"], r["c"], r["v"], r.get("n"), r.get("vw")) for r in rows])
            con.commit()
            total += len(rows)
        token = data.get("next_page_token")
        if not token:
            break
    return total


def main(argv: list[str]) -> int:
    syms = [s.upper() for s in argv] or sorted(set(UNIVERSE) | set(MARKET_SYMBOLS))
    end = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    con = connect()
    t0 = time.time()
    for i, sym in enumerate(syms, 1):
        try:
            n = fetch_symbol(con, sym, end)
            print(f"[{i}/{len(syms)}] {sym}: +{n} bars ({time.time()-t0:.0f}s)", flush=True)
        except Exception as exc:
            print(f"[{i}/{len(syms)}] {sym}: ERROR {exc}", flush=True)
    span = con.execute("SELECT COUNT(DISTINCT symbol), COUNT(*), MIN(ts), MAX(ts) FROM bars").fetchone()
    print(f"done: {span[0]} symbols, {span[1]:,} bars, {span[2]} -> {span[3]}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
