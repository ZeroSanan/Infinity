"""Tests for the Movers fetcher and /api/movers (web/app.py).

Binance is mocked — no network. Run:  python3 tests/test_movers.py
"""
import os, sys, tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

# Point the DB at a throwaway file BEFORE web.app opens it at import.
_tmp = tempfile.mkdtemp()
from core import db as _db
_db.DATA_DIR = _tmp
_db.DB_PATH  = os.path.join(_tmp, "infinity.db")

import requests
from web import app as webapp

_fails: list = []
_count = 0


def check(label, cond):
    global _count
    _count += 1
    if not cond:
        _fails.append(label)
    print(f"{'PASS' if cond else 'FAIL'}  {label}")


def t(sym, pct, vol=10_000_000, last=1.0, high=1.2, low=0.8, count=1000):
    return {"symbol": sym, "priceChangePercent": str(pct), "lastPrice": str(last),
            "quoteVolume": str(vol), "highPrice": str(high), "lowPrice": str(low),
            "count": count}


TICKERS = [
    t("BTCUSDT", 2.5, vol=2e9, last=100, high=110, low=90),
    t("ETHUSDT", -1.25, vol=1e9),
    t("AAAUSDT", 30.0),
    t("BBBUSDT", -20.0),
    t("CCCUSDT", 12.0),
    t("DDDUSDT", -8.0),
    t("THINUSDT", 90.0, vol=1_000_000),          # below default min_vol
    t("USDCUSDT", 0.5),                           # stablecoin
    t("FDUSDUSDT", -0.4),                         # stablecoin
    t("EURUSDT", 1.1),                            # fiat
    t("BTCUPUSDT", 50.0),                         # leveraged token
    t("ETHDOWNUSDT", -50.0),                      # leveraged token
    t("JUPUSDT", 7.0),                            # real coin ending in UP
    t("SYRUPUSDT", 6.0),                          # real coin ending in UP
    t("DEADUSDT", 80.0, count=0),                 # halted (spot)
    t("ZEROUSDT", 70.0, last=0),                  # no price (spot)
    t("ETHBTC", 99.0),                            # not a USDT pair
    t("FLATUSDT", 0.0),                           # neither gainer nor loser
    t("PINUSDT", 3.0, high=1.0, low=1.0),         # zero range
]

calls = []


class FakeResp:
    def __init__(self, payload, status=200):
        self._p, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Client Error")

    def json(self):
        return self._p


mode = {"fail": False}


def fake_get(url, params=None, timeout=None):
    calls.append((url, params, timeout))
    if mode["fail"]:
        return FakeResp({"code": 0, "msg": "restricted location"}, 451)
    return FakeResp(TICKERS)


requests.get = fake_get

# ── Spot, defaults ────────────────────────────────────────────────────────────
d = webapp._get_movers_data("spot")
check("status ok", d["status"] == "ok")
check("market echoed", d["market"] == "spot")
check("updated_at is epoch ms", isinstance(d["updated_at"], int) and d["updated_at"] > 1e12)
g = [r["symbol"] for r in d["gainers"]]
l = [r["symbol"] for r in d["losers"]]
check("gainers sorted desc", g == ["AAAUSDT", "CCCUSDT", "JUPUSDT", "SYRUPUSDT", "PINUSDT", "BTCUSDT"])
check("losers sorted asc", l == ["BBBUSDT", "DDDUSDT", "ETHUSDT"])
allsyms = set(g) | set(l)
for bad in ["THINUSDT", "USDCUSDT", "FDUSDUSDT", "EURUSDT", "BTCUPUSDT",
            "ETHDOWNUSDT", "DEADUSDT", "ZEROUSDT", "ETHBTC", "FLATUSDT"]:
    check(f"{bad} excluded", bad not in allsyms)
btc = next(r for r in d["gainers"] if r["symbol"] == "BTCUSDT")
check("row fields", set(btc) >= {"symbol", "base", "last_price", "change_pct",
                                 "quote_volume", "high", "low", "range_pos"})
check("base asset", btc["base"] == "BTC")
check("range_pos midpoint", btc["range_pos"] == 50.0)
pin = next(r for r in d["gainers"] if r["symbol"] == "PINUSDT")
check("zero range → range_pos None", pin["range_pos"] is None)
check("one HTTP call, 8s timeout, no symbol param",
      len(calls) == 1 and calls[0][1] is None and calls[0][2] == 8
      and calls[0][0].endswith("/api/v3/ticker/24hr"))

# ── Cache: different params reuse the same fetch ─────────────────────────────
d2 = webapp._get_movers_data("spot", limit=2, min_vol=500_000)
check("cached: no second call", len(calls) == 1)
check("limit applies", len(d2["gainers"]) == 2 and len(d2["losers"]) == 2)
check("lower min_vol admits THIN", d2["gainers"][0]["symbol"] == "THINUSDT")

# ── Futures: separate cache + endpoint; no trading filter ────────────────────
f = webapp._get_movers_data("futures")
check("futures fetched separately", len(calls) == 2 and "/fapi/v1/ticker/24hr" in calls[1][0])
check("futures keeps count=0 row", "DEADUSDT" in [r["symbol"] for r in f["gainers"]])

# ── Cache expiry ──────────────────────────────────────────────────────────────
webapp._movers_cache["spot"]["ts"] -= webapp._MOVERS_TTL + 1
webapp._get_movers_data("spot")
check("refetch after TTL", len(calls) == 3)

# ── Failure degrades to an error payload ─────────────────────────────────────
webapp._movers_cache.clear()
mode["fail"] = True
e = webapp._get_movers_data("spot")
check("error status", e["status"] == "error" and "message" in e)
mode["fail"] = False
check("bad market rejected", webapp._get_movers_data("margin")["status"] == "error")

# ── Route ─────────────────────────────────────────────────────────────────────
client = webapp.app.test_client()
r = client.get("/api/movers?market=futures&limit=999&min_vol=abc")
j = r.get_json()
check("route 200", r.status_code == 200 and j["status"] == "ok")
check("limit clamped to 50", j["limit"] == 50)
check("bad min_vol → default", j["min_vol"] == 5_000_000)
mode["fail"] = True
webapp._movers_cache.clear()
r = client.get("/api/movers?market=spot")
check("route error is HTTP 200", r.status_code == 200 and r.get_json()["status"] == "error")

print(f"\n{_count - len(_fails)}/{_count} passed")
sys.exit(1 if _fails else 0)
