#!/usr/bin/env python3
"""
Backfill Mover Events from 12 months of Binance 1h klines.
==========================================================
For every *current* eligible USDT pair (same filters as /api/movers), pulls 1h
klines for the window, detects ≥ MOVER_THRESHOLD_PCT rolling-24h moves with
the same 24h cooldown as the live job, and fills outcomes straight from the
same candles. Rows are stored with source='backfill'. Horizons that have not
elapsed yet are left for the live outcome job to fill.

Resumable: each finished symbol is recorded in mover_backfill_progress and
skipped on the next run. A symbol that fails part-way is not marked, so a
re-run picks it up again. INSERT OR IGNORE + the cooldown check keep re-runs
from duplicating events.

Usage (from the repo root, ideally with the app's venv):
    python3 scripts/backfill_movers.py                      # both markets, 12 months
    python3 scripts/backfill_movers.py --market futures --months 6
    python3 scripts/backfill_movers.py --symbols PEPEUSDT,WIFUSDT
    python3 scripts/backfill_movers.py --reset              # forget progress, redo all

Cost: ~9 kline requests per symbol per year (spot weight 2, futures weight 5),
plus 2 funding-history requests per futures symbol that has events. With the
default 0.25 s pause that stays well under Binance's per-minute weight limits;
a 418/429 makes the script sleep for Retry-After and retry.

SURVIVORSHIP BIAS: only pairs that are listed *today* are scanned. Coins that
pumped or dumped and were later delisted are missing, and those are exactly
the ones most likely to have kept falling. Treat backfill stats as optimistic
for losers and for "gains hold" — and prefer live events as they accumulate.
"""
from __future__ import annotations

import argparse
import os
import sys
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, ".env"))

from core import db as _db  # noqa: E402
from core import mover_events as me  # noqa: E402

TICKER_URL = {"spot": f"{me.SPOT}/api/v3/ticker/24hr", "futures": f"{me.FAPI}/fapi/v1/ticker/24hr"}


def log(msg: str) -> None:
    print(f"{time.strftime('%H:%M:%S')}  {msg}", flush=True)


def with_retry(fn, what: str, attempts: int = 4):
    """Run fn(); sleep through rate limits, back off on transient errors.
    PermanentDataError propagates immediately."""
    delay = 2.0
    for n in range(1, attempts + 1):
        try:
            return fn()
        except me.RateLimited as exc:
            log(f"   rate limited on {what}; sleeping {exc.retry_after:.0f}s")
            time.sleep(exc.retry_after)
        except me.PermanentDataError:
            raise
        except Exception as exc:
            if n == attempts:
                raise
            log(f"   {what} failed ({exc}); retry {n}/{attempts - 1} in {delay:.0f}s")
            time.sleep(delay)
            delay *= 2
    raise RuntimeError(f"{what}: still rate limited after {attempts} attempts")


def current_symbols(market: str) -> list:
    import requests
    resp = requests.get(TICKER_URL[market], timeout=8)
    me._check(resp)
    out = []
    for t in resp.json():
        sym = str(t.get("symbol", ""))
        if me.eligible_base(sym) is None:
            continue
        if market == "spot" and (int(t.get("count", 0)) <= 0 or float(t.get("lastPrice", 0)) <= 0):
            continue
        out.append(sym)
    return sorted(out)


def funding_history(symbol: str, start_ms: int, end_ms: int, sleep: float) -> list:
    """[(fundingTime_ms, rate)] oldest first."""
    import requests
    out, cur = [], start_ms
    while cur < end_ms:
        resp = requests.get(f"{me.FAPI}/fapi/v1/fundingRate", params={
            "symbol": symbol, "startTime": cur, "endTime": end_ms, "limit": 1000}, timeout=8)
        me._check(resp)
        rows = resp.json()
        if not isinstance(rows, list) or not rows:
            break
        out.extend((int(r["fundingTime"]), float(r["fundingRate"])) for r in rows)
        if len(rows) < 1000:
            break
        cur = int(rows[-1]["fundingTime"]) + 1
        time.sleep(sleep)
    return out


def funding_at(history: list, ts: int):
    """Last settled funding rate at or before ts (None if none)."""
    rate = None
    for t, r in history:
        if t > ts:
            break
        rate = r
    return rate


def backfill_symbol(market: str, symbol: str, start_ms: int, now_ms: int,
                    threshold: float, min_vol: float, sleep: float) -> int:
    end_ms = now_ms // me.HOUR_MS * me.HOUR_MS          # last fully closed hour
    candles = with_retry(lambda: me.fetch_klines(
        market, symbol, start_ms - 8 * me.DAY_MS, end_ms, sleep=sleep), f"{symbol} klines")
    events = me.detect_from_klines(candles, threshold, min_vol, start_ms=start_ms)
    if not events:
        return 0

    funding = []
    if market == "futures":
        try:
            funding = with_retry(lambda: funding_history(
                symbol, start_ms - me.DAY_MS, end_ms, sleep), f"{symbol} funding")
        except Exception as exc:
            log(f"   funding history unavailable for {symbol}: {exc}")

    stored = 0
    for ev in events:
        if _db.mover_event_near(symbol, market, ev["direction"], ev["detected_at"], me.COOLDOWN_MS):
            continue                                    # a live (or earlier) event already covers it
        after = candles[ev["index"] + 1: ev["index"] + 1 + me.MAX_HORIZON_H]
        outcomes = [me.compute_outcome(after, ev["price_at_detection"], ev["detected_at"], h, now_ms)
                    for h in me.due_horizons(ev["detected_at"], (), now_ms)]
        row = {
            "symbol": symbol, "market": market, "detected_at": ev["detected_at"],
            "direction": ev["direction"], "change_24h_pct": ev["change_24h_pct"],
            "price_at_detection": ev["price_at_detection"],
            "quote_volume_24h": ev["quote_volume_24h"], "vol_ratio_7d": ev["vol_ratio_7d"],
            "funding_rate": funding_at(funding, ev["detected_at"]) if funding else None,
            "oi_change_24h_pct": None,                  # Binance keeps only 30 days of OI history
            "source": "backfill",
        }
        if _db.mover_event_insert(row, outcomes):
            stored += 1
    return stored


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--market", choices=("spot", "futures", "both"), default="both")
    ap.add_argument("--months", type=float, default=12)
    ap.add_argument("--symbols", help="comma-separated subset, e.g. PEPEUSDT,WIFUSDT")
    ap.add_argument("--sleep", type=float, default=0.25, help="pause between requests (s)")
    ap.add_argument("--reset", action="store_true", help="forget progress and rescan everything")
    args = ap.parse_args()

    _db.init_db()
    markets = ("spot", "futures") if args.market == "both" else (args.market,)
    if args.reset:
        for m in markets:
            _db.mover_backfill_reset(m)
        log("progress reset")

    threshold, min_vol = me.threshold_pct(), me.min_quote_vol()
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - int(args.months * 30.4375 * me.DAY_MS)
    log(f"threshold ±{threshold}%  min 24h volume ${min_vol:,.0f}  window {args.months} months")

    totals = {"events": 0, "symbols": 0, "skipped": 0, "failed": []}
    t0 = time.time()
    for market in markets:
        try:
            symbols = with_retry(lambda: current_symbols(market), f"{market} symbol list")
        except Exception as exc:
            log(f"❌ {market}: cannot list symbols: {exc}")
            continue
        if args.symbols:
            wanted = {s.strip().upper() for s in args.symbols.split(",") if s.strip()}
            symbols = [s for s in symbols if s in wanted]
        log(f"{market}: {len(symbols)} symbols")
        for i, sym in enumerate(symbols, 1):
            if _db.mover_backfill_done(sym, market):
                totals["skipped"] += 1
                continue
            try:
                n = backfill_symbol(market, sym, start_ms, now_ms, threshold, min_vol, args.sleep)
            except me.PermanentDataError as exc:
                log(f"[{i}/{len(symbols)}] {market} {sym}: no data ({exc}) — marked done")
                _db.mover_backfill_mark(sym, market, 0, now_ms)
                continue
            except Exception as exc:
                log(f"[{i}/{len(symbols)}] {market} {sym}: FAILED ({exc}) — will retry on next run")
                totals["failed"].append(f"{market}:{sym}")
                continue
            _db.mover_backfill_mark(sym, market, n, now_ms)
            totals["events"] += n
            totals["symbols"] += 1
            log(f"[{i}/{len(symbols)}] {market} {sym}: {n} events  "
                f"(total {totals['events']}, {time.time() - t0:.0f}s)")
            time.sleep(args.sleep)

    log("─" * 60)
    log(f"done: {totals['symbols']} symbols scanned, {totals['skipped']} already done, "
        f"{totals['events']} events stored")
    if totals["failed"]:
        log(f"failed ({len(totals['failed'])}), re-run to retry: {', '.join(totals['failed'])}")
    log("⚠️  SURVIVORSHIP BIAS: only currently listed pairs were scanned. Coins that moved "
        "and were later delisted are missing — backfill stats likely understate how often "
        "losers kept falling. Weight live events more as they accumulate.")
    return 1 if totals["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
