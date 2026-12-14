"""Tests for core/mover_events.py, its DB helpers, and /api/movers/stats|events.

Binance is mocked — no network. Run:  python3 tests/test_mover_events.py
"""
import os, sys, tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

_tmp = tempfile.mkdtemp()
from core import db as _db
_db.DATA_DIR = _tmp
_db.DB_PATH  = os.path.join(_tmp, "infinity.db")
_db.init_db()

from core import mover_events as me

H = me.HOUR_MS
_fails: list = []
_count = 0


def check(label, cond):
    global _count
    _count += 1
    if not cond:
        _fails.append(label)
    print(f"{'PASS' if cond else 'FAIL'}  {label}")


def approx(a, b, tol=1e-6):
    return a is not None and abs(a - b) < tol


def reset_db():
    with _db._conn() as c:
        c.execute("DELETE FROM mover_outcomes"); c.execute("DELETE FROM mover_events")


T0 = 1_760_000_000_000 // H * H          # an exact hour boundary


def candle(t, o, h, l, c, qv=1_000_000):
    return (t, o, h, l, c, qv)


def raw(cs):
    """Parsed candles → Binance kline arrays."""
    return [[t, str(o), str(h), str(l), str(c), "0", t + H - 1, str(qv), 0, "0", "0", "0"]
            for (t, o, h, l, c, qv) in cs]


class Resp:
    def __init__(self, payload, status=200, headers=None):
        self._p, self.status_code, self.headers = payload, status, headers or {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._p


# ── Eligibility (shared with /api/movers) ─────────────────────────────────────
check("BTCUSDT eligible", me.eligible_base("BTCUSDT") == "BTC")
check("USDCUSDT stable", me.eligible_base("USDCUSDT") is None)
check("BTCUPUSDT leveraged", me.eligible_base("BTCUPUSDT") is None)
check("JUPUSDT kept", me.eligible_base("JUPUSDT") == "JUP")
check("ETHBTC not USDT", me.eligible_base("ETHBTC") is None)
check("SOXSB tokenized ETF excluded", me.eligible_base("SOXSBUSDT") is None)
check("TSLAB tokenized stock excluded", me.eligible_base("TSLABUSDT") is None)
check("BNB (ends in B) kept", me.eligible_base("BNBUSDT") == "BNB")
os.environ["MOVERS_EXCLUDE_BASES"] = "newb, XYZB"
check("MOVERS_EXCLUDE_BASES env adds exclusions", me.eligible_base("NEWBUSDT") is None and me.eligible_base("XYZBUSDT") is None)
del os.environ["MOVERS_EXCLUDE_BASES"]

# ── Anchor / due horizons ─────────────────────────────────────────────────────
check("anchor on the hour is itself", me.anchor_ms(T0) == T0)
check("anchor rounds up", me.anchor_ms(T0 + 47 * 60_000) == T0 + H)
check("nothing due immediately", me.due_horizons(T0, (), T0 + H) == [])
check("1h due after close + grace", me.due_horizons(T0, (), T0 + H + 60_000) == ["1h"])
check("have excludes", me.due_horizons(T0, ("1h",), T0 + 5 * H) == ["4h"])
check("all due after 7d", len(me.due_horizons(T0, (), T0 + 200 * H)) == 5)

# ── vol_ratio ─────────────────────────────────────────────────────────────────
check("vol_ratio 10x", me.vol_ratio(240.0, [1.0] * 168) == 10.0)
check("vol_ratio needs 3 days", me.vol_ratio(240.0, [1.0] * 71) is None)

# ── compute_outcome ───────────────────────────────────────────────────────────
cs = [candle(T0 + i * H, 100, 100 + i, 100 - i, 100 + i / 2) for i in range(10)]
o = me.compute_outcome(cs, 100.0, T0, "4h", T0 + 99 * H)
check("4h price = close of candle ending at horizon", o["price_at_horizon"] == 101.5)
check("4h return", approx(o["return_pct"], 1.5))
check("4h max_up = highest high in window", approx(o["max_up_pct"], 3.0))
check("4h max_down = lowest low in window", approx(o["max_down_pct"], -3.0))
o = me.compute_outcome(cs, 100.0, T0 + 30 * 60_000, "1h", T0 + 99 * H)
check("live anchor: 1h uses candle starting at next hour", o["price_at_horizon"] == 100.5)
o = me.compute_outcome(cs[:3], 100.0, T0, "4h", T0 + 99 * H)
check("missing horizon candle → NULL with note", o["return_pct"] is None and "delisted" in o["note"])
o = me.compute_outcome([], 100.0, T0, "1h", T0 + 99 * H)
check("no data → NULL with note", o["price_at_horizon"] is None and o["note"])

# ── detect_from_ticker ────────────────────────────────────────────────────────
def tk(sym, pct, vol=1e7, last=1.0, count=10):
    return {"symbol": sym, "priceChangePercent": str(pct), "lastPrice": str(last),
            "quoteVolume": str(vol), "count": count}

tickers = [tk("AAAUSDT", 30), tk("BBBUSDT", -26), tk("CCCUSDT", 24.9), tk("THINUSDT", 80, vol=1e6),
           tk("USDCUSDT", 30), tk("BTCUPUSDT", 40), tk("HALTUSDT", 50, count=0)]
c = me.detect_from_ticker("spot", tickers, 25, 5e6)
check("ticker detection: threshold, volume, filters",
      sorted((x["symbol"], x["direction"]) for x in c) == [("AAAUSDT", "gain"), ("BBBUSDT", "loss")])
c = me.detect_from_ticker("futures", tickers, 25, 5e6)
check("futures ignores trade count", "HALTUSDT" in [x["symbol"] for x in c])

# ── detect_from_klines (backfill) ─────────────────────────────────────────────
series = [candle(T0 + i * H, 100, 101, 99, 100, 1e6) for i in range(200)]
# pump: from candle 180 price jumps to 130 and stays → 24h change ≥ 25% for many hours
for i in range(180, 200):
    t = T0 + i * H
    series[i] = candle(t, 130, 131, 129, 130, 1e7)
ev = me.detect_from_klines(series, 25, 5e6)
check("one event despite many qualifying hours (cooldown)", len(ev) == 1)
e0 = ev[0]
check("detected at first qualifying hourly close", e0["detected_at"] == T0 + 181 * H)
check("change is close / open-24h-ago", approx(e0["change_24h_pct"], 30.0))
# qv24 = 1 candle of 1e7 + 23 of 1e6 → no, candles 157..180: 179-157 → 23 at 1e6, 180 at 1e7
check("qv24 summed over 24 candles", approx(e0["quote_volume_24h"], 23e6 + 1e7))
check("vol ratio vs prior 7 days", e0["vol_ratio_7d"] is not None and e0["vol_ratio_7d"] > 1)
late = me.detect_from_klines(series, 25, 5e6, start_ms=T0 + 190 * H)
check("start_ms excludes earlier events", len(late) == 1 and late[0]["detected_at"] == T0 + 190 * H)
gap = series[:170] + series[171:]
check("gap inside 24h window → skipped",
      all(e["detected_at"] != T0 + 181 * H for e in me.detect_from_klines(gap, 25, 5e6)))

# ── record_live_events (+ cooldown, futures extras, degrade) ──────────────────
reset_db()
calls = []


def live_get(url, params=None, timeout=None):
    calls.append(url)
    if "premiumIndex" in url:
        return Resp({"lastFundingRate": "0.00025"})
    if "openInterestHist" in url:
        return Resp([{"sumOpenInterest": "100"}] + [{"sumOpenInterest": "0"}] * 23 + [{"sumOpenInterest": "150"}])
    if "klines" in url:
        return Resp(raw([candle(params["startTime"] + i * H, 1, 1, 1, 1, 1e6) for i in range(168)]))
    raise AssertionError(url)


now = T0 + 500 * H + 17 * 60_000
logs = []
ids = me.record_live_events("futures", [tk("AAAUSDT", 30, vol=2.4e7)], now, get=live_get, log=logs.append)
check("live event stored", len(ids) == 1)
row = _db.mover_events_query(direction="gain")[0]
check("funding stored raw", approx(row["funding_rate"], 0.00025))
check("OI change from contracts", approx(row["oi_change_24h_pct"], 50.0))
check("vol ratio 1x baseline", approx(row["vol_ratio_7d"], 1.0))
check("source live, detected_at = now", row["source"] == "live" and row["detected_at"] == now)
ids = me.record_live_events("futures", [tk("AAAUSDT", 35, vol=2.4e7)], now + 15 * 60_000, get=live_get, log=logs.append)
check("cooldown blocks same symbol+direction within 24h", ids == [])
ids = me.record_live_events("futures", [tk("AAAUSDT", -30, vol=2.4e7)], now + 15 * 60_000, get=live_get, log=logs.append)
check("opposite direction is a separate event", len(ids) == 1)
ids = me.record_live_events("futures", [tk("AAAUSDT", 30, vol=2.4e7)], now + 25 * H, get=live_get, log=logs.append)
check("allowed again after 24h", len(ids) == 1)


def broken_get(url, params=None, timeout=None):
    raise ConnectionError("down")


ids = me.record_live_events("futures", [tk("ZZZUSDT", 40)], now, get=broken_get, log=logs.append)
z = [e for e in _db.mover_events_query(direction="gain") if e["symbol"] == "ZZZUSDT"][0]
check("enrichment failures degrade to NULL, event still stored",
      len(ids) == 1 and z["vol_ratio_7d"] is None and z["funding_rate"] is None)

# ── fill_outcomes ─────────────────────────────────────────────────────────────
reset_db()
det = T0 + 10 * 60_000                       # live, anchored at T0 + 1h
e_ok = _db.mover_event_insert({"symbol": "OKUSDT", "market": "spot", "detected_at": det,
    "direction": "gain", "change_24h_pct": 30, "price_at_detection": 100.0,
    "quote_volume_24h": 1e7, "source": "live"})
e_gone = _db.mover_event_insert({"symbol": "GONEUSDT", "market": "futures", "detected_at": det,
    "direction": "loss", "change_24h_pct": -30, "price_at_detection": 1.0,
    "quote_volume_24h": 1e7, "source": "live"})
e_flaky = _db.mover_event_insert({"symbol": "FLAKYUSDT", "market": "spot", "detected_at": det,
    "direction": "gain", "change_24h_pct": 30, "price_at_detection": 1.0,
    "quote_volume_24h": 1e7, "source": "live"})
fcalls = []


def fill_get(url, params=None, timeout=None):
    fcalls.append((url, params))
    sym = params["symbol"]
    if sym == "GONEUSDT":
        return Resp({"code": -1121, "msg": "Invalid symbol."}, 400)
    if sym == "FLAKYUSDT":
        raise ConnectionError("timeout")
    start, end = params["startTime"], params["endTime"] + 1
    n = (end - start) // H
    return Resp(raw([candle(start + i * H, 100, 110, 90, 95 + i, 1e6) for i in range(n)]))


now = T0 + H + 5 * H + 120_000               # anchor + 5h + 2 min → 1h and 4h due
s = me.fill_outcomes(now, get=fill_get, sleep=0, log=logs.append)
ok = _db.mover_events_query(direction="gain", source="live")
okev = [e for e in ok if e["symbol"] == "OKUSDT"][0]
check("1h and 4h filled, rest pending", sorted(okev["outcomes"]) == ["1h", "4h"])
check("klines fetched from anchor", [p for u, p in fcalls if p["symbol"] == "OKUSDT"][0]["startTime"] == T0 + H)
check("4h return from detection price", approx(okev["outcomes"]["4h"]["return_pct"], -2.0))
gone = _db.mover_events_query(direction="loss")[0]
check("invalid symbol → NULL rows with note", all(o["return_pct"] is None and o["note"] for o in gone["outcomes"].values())
      and len(gone["outcomes"]) == 2)
flaky = [e for e in ok if e["symbol"] == "FLAKYUSDT"][0]
check("transient error → nothing stored (retried later)", flaky["outcomes"] == {} and s["errors"] == 1)
fcalls.clear()
me.fill_outcomes(now, get=fill_get, sleep=0, log=logs.append)
check("NULL rows are not retried", not any(p["symbol"] == "GONEUSDT" for u, p in fcalls))
fcalls.clear()
me.fill_outcomes(T0 + H + 200 * H, get=fill_get, sleep=0, log=logs.append)   # long downtime
okev = [e for e in _db.mover_events_query(direction="gain") if e["symbol"] == "OKUSDT"][0]
check("self-heals after downtime: all 5 horizons", len(okev["outcomes"]) == 5)
check("one request covers all due horizons",
      len([1 for u, p in fcalls if p["symbol"] == "OKUSDT"]) == 1)
check("7d max_up from window", approx(okev["outcomes"]["7d"]["max_up_pct"], 10.0))


def rl_get(url, params=None, timeout=None):
    return Resp({}, 429, {"Retry-After": "7"})


reset_db()
for k in range(3):
    _db.mover_event_insert({"symbol": f"R{k}USDT", "market": "spot", "detected_at": T0 + k,
        "direction": "gain", "change_24h_pct": 30, "price_at_detection": 1.0,
        "quote_volume_24h": 1e7, "source": "live"})
s = me.fill_outcomes(T0 + 300 * H, get=rl_get, sleep=0, log=logs.append)
check("rate limit stops the run", s["rate_limited"] and s["requests"] == 1)
reset_db()
for k in range(30):
    _db.mover_event_insert({"symbol": f"M{k}USDT", "market": "spot", "detected_at": T0 + k,
        "direction": "gain", "change_24h_pct": 30, "price_at_detection": 1.0,
        "quote_volume_24h": 1e7, "source": "live"})
s = me.fill_outcomes(T0 + 300 * H, get=fill_get, sleep=0, max_fills=100, log=logs.append)
check("max_fills caps a run (~100)", 100 <= s["filled"] < 105)

# ── Stats ─────────────────────────────────────────────────────────────────────
check("percentile interpolation", me._percentile([1, 2, 3, 4], 0.25) == 1.75)
outs = [{"return_pct": r, "max_up_pct": 5, "max_down_pct": -5} for r in (-10, -5, 0, 5, 10)]
sm = me.summarize(outs + [None, {"return_pct": None}], "gain")
check("summary n ignores pending/NULL", sm["n"] == 5)
check("gain: reversed = negative returns", sm["reversed_pct"] == 40.0)
check("median / mean / p25 / p75", sm["median"] == 0 and sm["mean"] == 0 and sm["p25"] == -5 and sm["p75"] == 5)
check("loss: reversed = positive returns", me.summarize(outs, "loss")["reversed_pct"] == 40.0)
check("empty summary", me.summarize([], "gain") == {"n": 0})
check("funding buckets", [me.funding_bucket(x) for x in (-0.001, 0, 0.0001, None)]
      == ["negative", "neutral", "positive", None])

evs = [{"change_24h_pct": 30, "vol_ratio_7d": 2, "funding_rate": -0.001, "outcomes": {"24h": {"return_pct": -3}}},
       {"change_24h_pct": 45, "vol_ratio_7d": 12, "funding_rate": 0.0005, "outcomes": {"24h": {"return_pct": 4}}},
       {"change_24h_pct": 70, "vol_ratio_7d": None, "funding_rate": None, "outcomes": {}}]
st = me.build_stats(evs, "gain", include_funding=True)
ms = {b["label"]: b for b in st["buckets"]["move_size"]}
check("move buckets", ms["25–40%"]["events"] == 1 and ms["40–60%"]["events"] == 1 and ms["60%+"]["events"] == 1
      and "<25%" not in ms)
vb = {b["label"]: b["events"] for b in st["buckets"]["vol_ratio"]}
check("vol buckets incl. unknown", vb == {"<3x": 1, "3–10x": 0, "10x+": 1, "unknown": 1})
fb = {b["label"]: b["events"] for b in st["buckets"]["funding"]}
check("funding buckets incl. unknown", fb == {"negative": 1, "neutral": 0, "positive": 1, "unknown": 1})
check("overall 24h", st["overall"]["24h"]["n"] == 2 and st["overall"]["24h"]["reversed_pct"] == 50.0)
check("spot: no funding buckets", "funding" not in me.build_stats(evs, "gain", False)["buckets"])

# ── Routes ────────────────────────────────────────────────────────────────────
import requests
requests.get = lambda *a, **k: (_ for _ in ()).throw(ConnectionError("offline"))
from web import app as webapp
webapp._signal_scheduler.shutdown(wait=False)
reset_db()
for k, (pct, mkt, vr) in enumerate([(30, "futures", 2), (50, "futures", 15), (-40, "futures", 5), (28, "spot", None)]):
    eid = _db.mover_event_insert({"symbol": f"E{k}USDT", "market": mkt, "detected_at": T0 + k * H,
        "direction": "gain" if pct > 0 else "loss", "change_24h_pct": pct, "price_at_detection": 1.0,
        "quote_volume_24h": 1e7, "vol_ratio_7d": vr, "source": "backfill"})
    _db.mover_outcomes_insert(eid, [{"horizon": "1h", "return_pct": -1.0, "price_at_horizon": 0.99,
                                     "max_up_pct": 1, "max_down_pct": -2, "filled_at": T0}])
cl = webapp.app.test_client()
j = cl.get("/api/movers/stats?direction=gain&market=futures&min_change=25&min_vol_ratio=0").get_json()
check("stats route ok", j["status"] == "ok" and j["events"] == 2)
check("stats has funding buckets for futures", "funding" in j["buckets"])
check("stats 1h reversed 100%", j["overall"]["1h"]["reversed_pct"] == 100.0)
j = cl.get("/api/movers/stats?direction=gain&market=futures&min_change=40").get_json()
check("min_change filter", j["events"] == 1)
j = cl.get("/api/movers/stats?direction=gain&market=futures&min_vol_ratio=10").get_json()
check("min_vol_ratio filter", j["events"] == 1)
j = cl.get("/api/movers/stats?direction=gain&market=all&min_change=abc").get_json()
check("market=all + bad number → defaults", j["events"] == 3 and j["filters"]["min_change"] == me.threshold_pct())
j = cl.get("/api/movers/stats?direction=gain&market=spot").get_json()
check("spot: no funding buckets in route", "funding" not in j["buckets"])
j = cl.get("/api/movers/events?direction=gain&market=all&limit=50").get_json()
check("events route newest first with outcomes",
      j["status"] == "ok" and [e["symbol"] for e in j["events"]] == ["E3USDT", "E1USDT", "E0USDT"]
      and "1h" in j["events"][0]["outcomes"])

print(f"\n{_count - len(_fails)}/{_count} passed")
sys.exit(1 if _fails else 0)
