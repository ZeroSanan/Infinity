"""
Mover Events
============
Records every big 24h gainer / loser on Binance and, later, what price did
afterwards — so mean reversion after large moves can be measured rather than
assumed.

  detection   live: every 15 min from the cached all-symbols 24hr ticker
              backfill: scripts/backfill_movers.py, from 12 months of 1h klines
  outcomes    1h / 4h / 24h / 3d / 7d after detection: price, return, and the
              highest high / lowest low reached on the way (from 1h klines)
  stats       per horizon and per bucket (move size, volume ratio, funding)

Storage: SQLite tables mover_events / mover_outcomes (core/db.py).

Time conventions
----------------
All timestamps are UTC epoch milliseconds.

Outcome windows start at the *anchor*: the first hour boundary at or after
detected_at. Backfill events are detected at an hourly close, so for them the
anchor IS detected_at. A live event detected at 12:47 is anchored at 13:00;
its 24h outcome is the close of the 1h candle ending 13:00 the next day, and
max_up / max_down cover 13:00 → horizon. The 13 minutes between detection and
anchor are not in the range. The anchor is never *before* detection, which
would let pre-detection highs leak into "what happened afterwards".

Returns are always measured from price_at_detection.

Volume ratio
------------
vol_ratio_7d = 24h quote volume / average daily quote volume of the 7 days
*before* that 24h window. The baseline excludes the move itself, so a 10x
spike reads as 10x, not ~2.4x. Needs ≥ 3 days of baseline candles, else NULL.
"""
from __future__ import annotations

import math
import os
import time
from typing import Callable, Iterable, Optional

from core import db as _db

SPOT = "https://api.binance.com"
FAPI = "https://fapi.binance.com"

HOUR_MS = 3_600_000
DAY_MS = 24 * HOUR_MS
COOLDOWN_MS = DAY_MS            # ≤ 1 event per symbol+market+direction per 24h
OUTCOME_GRACE_MS = 60_000       # wait this long after a candle closes before trusting it

HORIZONS = (("1h", 1), ("4h", 4), ("24h", 24), ("3d", 72), ("7d", 168))
HORIZON_HOURS = dict(HORIZONS)
MAX_HORIZON_H = max(HORIZON_HOURS.values())

KLINE_URL = {"spot": f"{SPOT}/api/v3/klines", "futures": f"{FAPI}/fapi/v1/klines"}
# Futures klines weight: limit < 100 → 1, < 500 → 2, ≤ 1000 → 5, > 1000 → 10.
# Spot klines are weight 2 at any limit. 1000 is a good page size on both.
KLINE_PAGE = 1000

DEFAULT_THRESHOLD_PCT = 25.0
DEFAULT_MIN_VOL = 5_000_000.0


def threshold_pct() -> float:
    try:
        return float(os.getenv("MOVER_THRESHOLD_PCT", DEFAULT_THRESHOLD_PCT))
    except ValueError:
        return DEFAULT_THRESHOLD_PCT


def min_quote_vol() -> float:
    try:
        return float(os.getenv("MOVER_MIN_VOL", DEFAULT_MIN_VOL))
    except ValueError:
        return DEFAULT_MIN_VOL


# ── Symbol eligibility (shared with /api/movers) ──────────────────────────────

# Base assets that are fiat or USD-pegged: their "move" vs USDT is peg noise.
STABLE_BASES = {
    "USDC", "FDUSD", "TUSD", "DAI", "USDP", "BUSD", "USDS", "USDE", "PYUSD",
    "USD1", "RLUSD", "BFUSD", "XUSD", "USDD", "UST", "SUSD", "GUSD", "LUSD",
    "EUR", "EURI", "AEUR", "GBP", "AUD", "TRY", "BRL",
}
# Binance leveraged tokens are <ROOT><SUFFIX>USDT, e.g. BTCUP, ETHDOWN. The
# root is always ≥ 3 chars, which keeps genuine coins like JUP out of the net;
# real coins that still collide are listed explicitly.
LEVERAGED_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")
NOT_LEVERAGED = {"SYRUP"}


# Tokenized US stocks / ETFs on Binance spot ("bStocks"): the stock ticker plus
# a "B" suffix, e.g. SOXS → SOXSB. Their moves are equity moves (and some are
# 3x ETFs), not crypto. Binance publishes no machine-readable flag for them, so
# this is a list; the roster grows, so extra bases can be added without a code
# change via MOVERS_EXCLUDE_BASES=ABCB,XYZB in .env.
TOKENIZED_EQUITY_BASES = {
    # launch set + confirmed additions
    "TSLAB", "NVDAB", "MUB", "SNDKB", "CRCLB", "AAPLB", "AMZNB", "SOXSB", "SOXLB",
    # other widely traded US names / ETFs likely to be tokenized
    "MSFTB", "GOOGLB", "GOOGB", "METAB", "NFLXB", "AMDB", "AVGOB", "TSMB", "INTCB",
    "COINB", "MSTRB", "HOODB", "PLTRB", "ORCLB", "UBERB", "SHOPB", "BABAB",
    "SPYB", "QQQB", "IWMB", "DIAB", "GLDB", "SLVB", "TQQQB", "SQQQB", "TSLLB", "NVDLB",
    # newly public companies (2026): SpaceX bStock (listed 2026-06-12), Anthropic (2026-11-19)
    "SPCXB", "ANTB",
}

# Display names for the Movers "Stocks" view; a base without a name shows its ticker.
STOCK_NAMES = {
    "SPCXB": "SpaceX", "ANTB": "Anthropic", "TSLAB": "Tesla", "NVDAB": "Nvidia", "MUB": "Micron",
    "SNDKB": "SanDisk", "CRCLB": "Circle", "AAPLB": "Apple", "AMZNB": "Amazon", "MSFTB": "Microsoft",
    "GOOGLB": "Alphabet", "GOOGB": "Alphabet", "METAB": "Meta", "NFLXB": "Netflix", "AMDB": "AMD",
    "AVGOB": "Broadcom", "TSMB": "TSMC", "INTCB": "Intel", "COINB": "Coinbase", "MSTRB": "Strategy",
    "HOODB": "Robinhood", "PLTRB": "Palantir", "ORCLB": "Oracle", "UBERB": "Uber", "SHOPB": "Shopify",
    "BABAB": "Alibaba", "SPYB": "S&P 500 ETF", "QQQB": "Nasdaq-100 ETF", "IWMB": "Russell 2000 ETF",
    "DIAB": "Dow ETF", "GLDB": "Gold ETF", "SLVB": "Silver ETF", "TQQQB": "Nasdaq 3x", "SQQQB": "Nasdaq −3x",
    "SOXSB": "Semis −3x", "SOXLB": "Semis 3x", "TSLLB": "Tesla 2x", "NVDLB": "Nvidia 2x",
    "XAUT": "Gold",
}
# Shown in the "Stocks" view next to the tokenized stocks (gold is crypto-native, so it
# also stays in the normal crypto lists).
GOLD_BASES = {"XAUT"}


def _extra_excluded() -> set:
    return {b.strip().upper() for b in os.getenv("MOVERS_EXCLUDE_BASES", "").split(",") if b.strip()}


def _extra_stocks() -> set:
    """Tokenized stocks Binance lists after this file was written: MOVERS_STOCK_BASES=XYZB,ABCB.
    They are shown in the Stocks view and kept out of the crypto lists."""
    return {b.strip().upper() for b in os.getenv("MOVERS_STOCK_BASES", "").split(",") if b.strip()}


def stock_base(symbol: str) -> Optional[str]:
    """Base asset if `symbol` is a USDT pair of a tokenized stock/ETF or of gold, else None."""
    if not symbol.endswith("USDT"):
        return None
    base = symbol[:-4]
    if base in TOKENIZED_EQUITY_BASES or base in GOLD_BASES or base in _extra_stocks():
        return base
    return None


def is_leveraged(base: str) -> bool:
    if base in NOT_LEVERAGED:
        return False
    return any(base.endswith(sfx) and len(base) - len(sfx) >= 3 for sfx in LEVERAGED_SUFFIXES)


def eligible_base(symbol: str) -> Optional[str]:
    """Base asset if `symbol` is a USDT pair that is not a stablecoin,
    leveraged token or tokenized stock/ETF, else None."""
    if not symbol.endswith("USDT"):
        return None
    base = symbol[:-4]
    if (not base or base in STABLE_BASES or base in TOKENIZED_EQUITY_BASES
            or is_leveraged(base) or base in _extra_excluded() or base in _extra_stocks()):
        return None
    return base


# ── HTTP (thin; injectable `get` for tests) ───────────────────────────────────

class PermanentDataError(Exception):
    """Binance says the symbol does not exist (delisted / renamed)."""


class RateLimited(Exception):
    def __init__(self, retry_after: float):
        super().__init__(f"rate limited, retry after {retry_after}s")
        self.retry_after = retry_after


def _default_get():
    import requests
    return requests.get


def _check(resp) -> None:
    if resp.status_code in (418, 429):
        try:
            ra = float(resp.headers.get("Retry-After", 60))
        except (TypeError, ValueError):
            ra = 60.0
        raise RateLimited(ra)
    if resp.status_code == 400:
        try:
            msg = resp.json().get("msg", "bad request")
        except Exception:
            msg = "bad request"
        raise PermanentDataError(msg)
    resp.raise_for_status()


def parse_kline(k) -> tuple:
    """(open_time_ms, open, high, low, close, quote_volume)"""
    return (int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[7]))


def fetch_klines(market: str, symbol: str, start_ms: int, end_ms: int,
                 get: Optional[Callable] = None, sleep: float = 0.0) -> list:
    """Parsed 1h klines with open_time in [start_ms, end_ms), paging as needed.
    Raises PermanentDataError (HTTP 400), RateLimited (418/429), or the
    underlying error for anything transient."""
    get = get or _default_get()
    out: list = []
    cur = start_ms
    while cur < end_ms:
        resp = get(KLINE_URL[market], params={
            "symbol": symbol, "interval": "1h", "startTime": cur,
            "endTime": end_ms - 1, "limit": KLINE_PAGE,
        }, timeout=8)
        _check(resp)
        rows = resp.json()
        if not isinstance(rows, list):
            raise ValueError("unexpected klines response")
        if not rows:
            break
        out.extend(parse_kline(k) for k in rows if int(k[0]) < end_ms)
        nxt = int(rows[-1][0]) + HOUR_MS
        if len(rows) < KLINE_PAGE or nxt <= cur:
            break
        cur = nxt
        if sleep:
            time.sleep(sleep)
    return out


def fetch_funding_rate(symbol: str, get: Optional[Callable] = None) -> Optional[float]:
    """Current funding rate (raw fraction) from /fapi/v1/premiumIndex."""
    get = get or _default_get()
    resp = get(f"{FAPI}/fapi/v1/premiumIndex", params={"symbol": symbol}, timeout=8)
    _check(resp)
    return float(resp.json()["lastFundingRate"])


def fetch_oi_change_24h(symbol: str, get: Optional[Callable] = None) -> Optional[float]:
    """24h % change in open interest, in contracts (sumOpenInterest), not USD:
    the USD value of OI rises with price by itself, which after a 30% move
    would swamp the signal we want (new positions opened vs closed)."""
    get = get or _default_get()
    resp = get(f"{FAPI}/futures/data/openInterestHist",
               params={"symbol": symbol, "period": "1h", "limit": 25}, timeout=8)
    _check(resp)
    rows = resp.json()
    if not isinstance(rows, list) or len(rows) < 2:
        return None
    first, last = float(rows[0]["sumOpenInterest"]), float(rows[-1]["sumOpenInterest"])
    if first <= 0:
        return None
    return round((last / first - 1) * 100, 3)


# ── Pure helpers ──────────────────────────────────────────────────────────────

def anchor_ms(detected_at: int) -> int:
    """First hour boundary at or after detected_at."""
    return -(-detected_at // HOUR_MS) * HOUR_MS


def horizon_end_ms(detected_at: int, hours: int) -> int:
    return anchor_ms(detected_at) + hours * HOUR_MS


def due_horizons(detected_at: int, have: Iterable[str], now_ms: int) -> list:
    have = set(have)
    return [h for h, hrs in HORIZONS
            if h not in have and horizon_end_ms(detected_at, hrs) + OUTCOME_GRACE_MS <= now_ms]


def vol_ratio(qv_24h: float, baseline_qvs: list) -> Optional[float]:
    """qv_24h / average daily quote volume over the baseline hourly candles."""
    if len(baseline_qvs) < 72:
        return None
    avg_daily = sum(baseline_qvs) / len(baseline_qvs) * 24
    if avg_daily <= 0:
        return None
    return round(qv_24h / avg_daily, 3)


def compute_outcome(candles: list, price_at_detection: float, detected_at: int,
                    horizon: str, now_ms: int) -> dict:
    """One outcome row from parsed 1h candles (any superset of the window).
    If the window has no candle closing at the horizon, the row is NULL with a
    note — the pair was delisted or halted, and it is never retried."""
    hours = HORIZON_HOURS[horizon]
    start = anchor_ms(detected_at)
    end = start + hours * HOUR_MS
    window = [c for c in candles if start <= c[0] < end]
    row = {"horizon": horizon, "filled_at": now_ms, "price_at_horizon": None,
           "return_pct": None, "max_up_pct": None, "max_down_pct": None, "note": None}
    if not window:
        row["note"] = "no kline data in window (delisted or halted)"
        return row
    if window[-1][0] != end - HOUR_MS:
        row["note"] = "no kline at horizon (delisted or halted)"
        return row
    p0 = price_at_detection
    px = window[-1][4]
    row.update(
        price_at_horizon=px,
        return_pct=round((px / p0 - 1) * 100, 4),
        max_up_pct=round((max(c[2] for c in window) / p0 - 1) * 100, 4),
        max_down_pct=round((min(c[3] for c in window) / p0 - 1) * 100, 4),
    )
    return row


def detect_from_ticker(market: str, tickers: list, threshold: float, min_vol: float) -> list:
    """Candidate events from a 24hr ticker list (same filters as /api/movers)."""
    out = []
    for t in tickers:
        symbol = str(t.get("symbol", ""))
        if eligible_base(symbol) is None:
            continue
        try:
            last = float(t["lastPrice"])
            pct = float(t["priceChangePercent"])
            qv = float(t["quoteVolume"])
            count = int(t.get("count", 0))
        except (KeyError, TypeError, ValueError):
            continue
        if last <= 0 or (market == "spot" and count <= 0):
            continue
        if qv < min_vol or abs(pct) < threshold:
            continue
        out.append({"symbol": symbol, "direction": "gain" if pct > 0 else "loss",
                    "change_24h_pct": round(pct, 3), "price_at_detection": last,
                    "quote_volume_24h": qv})
    return out


def detect_from_klines(candles: list, threshold: float, min_vol: float,
                       start_ms: int = 0) -> list:
    """Backfill detection on parsed 1h candles (oldest first). At each hourly
    close, the rolling 24h change is close / open-24h-ago − 1 — the same
    definition as Binance's priceChangePercent. Applies the 24h cooldown per
    direction. Only events with detected_at ≥ start_ms are returned (earlier
    candles serve as volume-ratio baseline)."""
    events = []
    last_by_dir: dict = {}
    for i in range(23, len(candles)):
        first, cur = candles[i - 23], candles[i]
        if cur[0] - first[0] != 23 * HOUR_MS or first[1] <= 0:
            continue                                    # gap in data → no clean 24h window
        detected_at = cur[0] + HOUR_MS
        if detected_at < start_ms:
            continue
        pct = (cur[4] / first[1] - 1) * 100
        if abs(pct) < threshold:
            continue
        qv24 = sum(c[5] for c in candles[i - 23:i + 1])
        if qv24 < min_vol:
            continue
        direction = "gain" if pct > 0 else "loss"
        prev = last_by_dir.get(direction)
        if prev is not None and detected_at - prev < COOLDOWN_MS:
            continue
        last_by_dir[direction] = detected_at
        baseline = [c[5] for c in candles[max(0, i - 191):i - 23]
                    if c[0] >= first[0] - 7 * DAY_MS]
        events.append({
            "index": i, "detected_at": detected_at, "direction": direction,
            "change_24h_pct": round(pct, 3), "price_at_detection": cur[4],
            "quote_volume_24h": qv24, "vol_ratio_7d": vol_ratio(qv24, baseline),
        })
    return events


# ── Live jobs ─────────────────────────────────────────────────────────────────

def record_live_events(market: str, tickers: list, now_ms: int,
                       get: Optional[Callable] = None, log: Callable = print) -> list:
    """Detect and store live events for one market. Returns inserted ids.
    Every enrichment (volume ratio, funding, OI) degrades to NULL on error;
    the event itself is still recorded."""
    get = get or _default_get()
    ids = []
    for cand in detect_from_ticker(market, tickers, threshold_pct(), min_quote_vol()):
        sym, direction = cand["symbol"], cand["direction"]
        if _db.mover_event_near(sym, market, direction, now_ms, COOLDOWN_MS):
            continue
        ev = dict(cand, market=market, detected_at=now_ms, source="live",
                  vol_ratio_7d=None, funding_rate=None, oi_change_24h_pct=None)
        try:
            base_end = (now_ms - DAY_MS) // HOUR_MS * HOUR_MS
            base = fetch_klines(market, sym, base_end - 7 * DAY_MS, base_end, get=get)
            ev["vol_ratio_7d"] = vol_ratio(cand["quote_volume_24h"], [c[5] for c in base])
        except Exception as exc:
            log(f"⚠️  Mover events: vol ratio {sym} ({market}) failed: {exc}")
        if market == "futures":
            try:
                ev["funding_rate"] = fetch_funding_rate(sym, get=get)
            except Exception as exc:
                log(f"⚠️  Mover events: funding {sym} failed: {exc}")
            try:
                ev["oi_change_24h_pct"] = fetch_oi_change_24h(sym, get=get)
            except Exception as exc:
                log(f"⚠️  Mover events: OI {sym} failed: {exc}")
        new_id = _db.mover_event_insert(ev)
        if new_id:
            ids.append(new_id)
            log(f"📈 Mover event: {sym} {market} {direction} {cand['change_24h_pct']:+.1f}%")
    return ids


def fill_outcomes(now_ms: int, get: Optional[Callable] = None, max_fills: int = 100,
                  sleep: float = 0.2, log: Callable = print) -> dict:
    """Fill every due (event, horizon) with no outcome row yet, oldest first.

    One kline request per event covers all of its due horizons. Klines are
    fetched by time range, so a missed run or downtime is caught up on the
    next one. A transient error leaves the rows missing (retried next run);
    a 400 (unknown symbol) or a window with no candle at the horizon stores a
    NULL row with a note, which is never retried."""
    get = get or _default_get()
    summary = {"filled": 0, "null": 0, "errors": 0, "requests": 0, "rate_limited": False}
    for ev in _db.mover_events_incomplete(len(HORIZONS)):
        if summary["filled"] >= max_fills:
            break
        due = due_horizons(ev["detected_at"], ev["have"], now_ms)
        if not due:
            continue
        hours = max(HORIZON_HOURS[h] for h in due)
        start = anchor_ms(ev["detected_at"])
        try:
            if summary["requests"] and sleep:
                time.sleep(sleep)
            summary["requests"] += 1
            candles = fetch_klines(ev["market"], ev["symbol"], start,
                                   start + hours * HOUR_MS, get=get, sleep=sleep)
        except RateLimited as exc:
            log(f"⚠️  Mover outcomes: {exc}; stopping this run")
            summary["rate_limited"] = True
            break
        except PermanentDataError as exc:
            rows = [{"horizon": h, "filled_at": now_ms, "note": f"binance: {exc}"} for h in due]
            _db.mover_outcomes_insert(ev["id"], rows)
            summary["null"] += len(rows); summary["filled"] += len(rows)
            continue
        except Exception as exc:
            summary["errors"] += 1
            log(f"⚠️  Mover outcomes: {ev['symbol']} ({ev['market']}) failed: {exc}")
            continue
        rows = [compute_outcome(candles, ev["price_at_detection"], ev["detected_at"], h, now_ms)
                for h in due]
        _db.mover_outcomes_insert(ev["id"], rows)
        summary["filled"] += len(rows)
        summary["null"] += sum(1 for r in rows if r["return_pct"] is None)
    return summary


# ── Stats ─────────────────────────────────────────────────────────────────────

MOVE_BUCKETS = (("<25%", 0, 25), ("25–40%", 25, 40), ("40–60%", 40, 60), ("60%+", 60, math.inf))
VOL_BUCKETS = (("<3x", 0, 3), ("3–10x", 3, 10), ("10x+", 10, math.inf))
# Same neutral band as Layer 2's funding card (±0.01% per 8h).
FUNDING_NEUTRAL = 0.0001


def _percentile(sorted_vals: list, q: float) -> Optional[float]:
    if not sorted_vals:
        return None
    k = (len(sorted_vals) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def summarize(outcomes: list, direction: str) -> dict:
    """Stats for one horizon over outcome rows (NULL / pending rows excluded).
    'Reversed' = return in the opposite direction of the move."""
    rets = sorted(o["return_pct"] for o in outcomes if o and o.get("return_pct") is not None)
    ups = [o["max_up_pct"] for o in outcomes if o and o.get("max_up_pct") is not None]
    downs = [o["max_down_pct"] for o in outcomes if o and o.get("max_down_pct") is not None]
    n = len(rets)
    if not n:
        return {"n": 0}
    reversed_n = sum(1 for r in rets if (r < 0 if direction == "gain" else r > 0))
    r2 = lambda v: None if v is None else round(v, 2)
    return {
        "n": n,
        "reversed_pct": round(reversed_n / n * 100, 1),
        "median": r2(_percentile(rets, 0.5)),
        "mean": r2(sum(rets) / n),
        "p25": r2(_percentile(rets, 0.25)),
        "p75": r2(_percentile(rets, 0.75)),
        "avg_max_up": r2(sum(ups) / len(ups)) if ups else None,
        "avg_max_down": r2(sum(downs) / len(downs)) if downs else None,
    }


def _by_horizon(events: list, direction: str) -> dict:
    return {h: summarize([e["outcomes"].get(h) for e in events], direction) for h, _ in HORIZONS}


def _bucketed(events: list, direction: str, key: Callable, buckets) -> list:
    out = []
    for label, lo, hi in buckets:
        members = [e for e in events if key(e) is not None and lo <= key(e) < hi]
        if members or label != "<25%":
            out.append({"label": label, "events": len(members),
                        "horizons": _by_horizon(members, direction)})
    unknown = [e for e in events if key(e) is None]
    if unknown:
        out.append({"label": "unknown", "events": len(unknown),
                    "horizons": _by_horizon(unknown, direction)})
    return out


def funding_bucket(rate: Optional[float]) -> Optional[str]:
    if rate is None:
        return None
    if rate < -FUNDING_NEUTRAL:
        return "negative"
    if rate >= FUNDING_NEUTRAL:
        return "positive"
    return "neutral"


def build_stats(events: list, direction: str, include_funding: bool) -> dict:
    result = {
        "events": len(events),
        "overall": _by_horizon(events, direction),
        "buckets": {
            "move_size": _bucketed(events, direction, lambda e: abs(e["change_24h_pct"]), MOVE_BUCKETS),
            "vol_ratio": _bucketed(events, direction, lambda e: e.get("vol_ratio_7d"), VOL_BUCKETS),
        },
    }
    if include_funding:
        groups = []
        for label in ("negative", "neutral", "positive", None):
            members = [e for e in events if funding_bucket(e.get("funding_rate")) == label]
            if label is None and not members:
                continue
            groups.append({"label": label or "unknown", "events": len(members),
                           "horizons": _by_horizon(members, direction)})
        result["buckets"]["funding"] = groups
    return result
