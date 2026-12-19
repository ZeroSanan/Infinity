"""Movers price alerts: alerts set by hand from a coin's chart (spot or futures),
checked every minute, and used as the coin's "your levels" for the Price Action
Model. The old Level Alerts system is gone. Binance is mocked.
Run:  python3 -m pytest tests/test_movers_alerts.py -q
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from core import db as _db, price_alerts  # noqa: E402
from tests.test_pam_api import client, webapp  # noqa: E402,F401


@pytest.fixture(autouse=True)
def clean_alerts():
    with _db._conn() as c:
        c.execute("DELETE FROM price_alerts")
    webapp._sr_mem.clear()
    yield
    with _db._conn() as c:
        c.execute("DELETE FROM price_alerts")
    webapp._sr_mem.clear()


def tk(sym, pct, price=100.0, count=1000):
    return {"symbol": sym, "lastPrice": str(price), "priceChangePercent": str(pct), "quoteVolume": "1e7",
            "highPrice": str(price * 1.05), "lowPrice": str(price * 0.95), "count": count}


# ── storage and checker ────────────────────────────────────────────────────────

def test_market_column_round_trip():
    a = _db.price_alerts_insert("XAUT", 4500, 0.1, market="spot")
    b = _db.price_alerts_insert("BTC", 90000, 1.0, notify_on_touch=True, market="futures")
    assert a["market"] == "spot" and b["market"] == "futures"
    assert sorted(_db.price_alerts_active_keys()) == [("BTC", "futures"), ("XAUT", "spot")]
    assert _db.price_alerts_active_targets("XAUT") == [4500.0]


def test_price_key_and_futures_prices_are_kept_apart():
    assert price_alerts.price_key("BTC") == "BTCUSDT"
    assert price_alerts.price_key("BTC", "futures") == "F:BTCUSDT"
    _db.price_alerts_insert("BTC", 100, 0.1, market="futures")
    sent = []
    # Spot is at the target but futures is not: a futures alert must not fire.
    price_alerts.check_price_alerts({"BTCUSDT": 100.0, "F:BTCUSDT": 90.0}, {}, lambda t: sent.append(t) or True)
    assert sent == []


def test_reaches_alert_says_reached_and_fires_once():
    a = _db.price_alerts_insert("XAUT", 4500, 0.1, note="gold retest", market="spot")
    msgs = []
    notify = lambda t: msgs.append(t) or True
    # wick through the target in the last minute
    price_alerts.check_price_alerts({"XAUTUSDT": 4490.0}, {"XAUTUSDT": (4480.0, 4505.0)}, notify)
    assert len(msgs) == 1 and "reached 4,500" in msgs[0] and "gold retest" in msgs[0]
    assert _db.price_alerts_get(a["id"])["status"] == "triggered"
    price_alerts.check_price_alerts({"XAUTUSDT": 4500.0}, {}, notify)
    assert len(msgs) == 1


def test_futures_label_in_message():
    _db.price_alerts_insert("BTC", 100, 0.1, market="futures")
    msgs = []
    price_alerts.check_price_alerts({"F:BTCUSDT": 100.0}, {}, lambda t: msgs.append(t) or True)
    assert msgs and "BTC (futures)" in msgs[0]


def test_check_job_fetches_each_market(monkeypatch):
    _db.price_alerts_insert("XAUT", 4500, 0.1, market="spot")
    _db.price_alerts_insert("BTC", 100, 0.1, market="futures")
    seen = {}
    monkeypatch.setattr(webapp, "_ticker_prices", lambda syms: seen.setdefault("spot", syms) and {"XAUTUSDT": 4000.0})
    monkeypatch.setattr(webapp, "_futures_prices", lambda syms: seen.setdefault("fut", syms) and {"BTCUSDT": 100.0})
    monkeypatch.setattr(webapp, "_recent_window", lambda key: seen.setdefault("win", []).append(key) or None)
    msgs = []
    monkeypatch.setattr(price_alerts, "send_telegram_message", lambda t: msgs.append(t) or True)
    webapp._check_levels_job()
    assert seen["spot"] == ["XAUTUSDT"] and seen["fut"] == ["BTCUSDT"]
    assert sorted(seen["win"]) == ["F:BTCUSDT", "XAUTUSDT"]
    assert len(msgs) == 1 and "BTC (futures) reached" in msgs[0]


def test_check_job_idle_without_alerts(monkeypatch):
    monkeypatch.setattr(webapp, "_ticker_prices", lambda syms: pytest.fail("no fetch without alerts"))
    webapp._check_levels_job()


# ── API ────────────────────────────────────────────────────────────────────────

def test_create_futures_alert_verifies_on_futures(client, monkeypatch):
    urls = []

    class R:
        status_code = 200
        ok = True
        def json(self): return {"symbol": "BTCUSDT", "price": "95000"}
        def raise_for_status(self): pass
    monkeypatch.setattr("requests.get", lambda url, **kw: urls.append(url) or R())
    r = client.post("/api/price-alerts", json={"coin": "BTC", "target_price": 100000, "alert_pct": 0.1, "market": "futures"})
    assert r.status_code in (200, 201), r.get_json()
    assert "fapi.binance.com" in urls[0]
    rows = client.get("/api/price-alerts").get_json()["alerts"]
    assert rows[0]["market"] == "futures"


def test_create_rejects_bad_market(client):
    r = client.post("/api/price-alerts", json={"coin": "BTC", "target_price": 1, "market": "margin"})
    assert r.status_code == 400


def test_level_routes_are_gone(client):
    assert client.get("/api/levels").status_code == 404


def test_telegram_test_route(client, monkeypatch):
    monkeypatch.setattr(webapp, "telegram_configured", lambda: True)
    monkeypatch.setattr(webapp, "send_telegram_message", lambda t: True)
    assert client.post("/api/telegram/test").get_json()["ok"] is True


def test_quotes_any_coin(client, monkeypatch):
    monkeypatch.setattr(webapp, "_movers_fetch_tickers", lambda m: (
        [tk("XAUTUSDT", 0.6, 4300), tk("SPCXBUSDT", 4.2, 135), tk("DEADUSDT", 0, 1, count=0), tk("BTCUSDC", 1)], 1.0))
    d = client.get("/api/movers/quotes?market=spot").get_json()
    assert d["bases"] == ["SPCXB", "XAUT"]
    q = client.get("/api/movers/quotes?market=spot&symbols=XAUTUSDT,spcxbusdt,NOPEUSDT").get_json()["quotes"]
    assert set(q) == {"XAUTUSDT", "SPCXBUSDT"} and q["SPCXBUSDT"]["name"] == "SpaceX"
    assert q["XAUTUSDT"]["last_price"] == 4300.0


def test_quotes_degrades(client, monkeypatch):
    def boom(m): raise RuntimeError("down")
    monkeypatch.setattr(webapp, "_movers_fetch_tickers", boom)
    r = client.get("/api/movers/quotes?market=futures")
    assert r.status_code == 200 and r.get_json()["status"] == "error"


# ── alerts as "your levels" ────────────────────────────────────────────────────

def test_pam_levels_are_alerts_plus_strong_auto():
    _db.price_alerts_insert("ETH", 3000, 0.1)
    _db.price_alerts_insert("ETH", 2500, 0.1, market="futures")
    webapp._sr_mem["ETH"] = {"updated": "x", "levels": [
        {"price": 3010.0, "strong": True},      # within 0.5 % of 3000: yours wins
        {"price": 3500.0, "strong": True},
        {"price": 2000.0, "strong": False}]}
    assert webapp._pam_levels("ETHUSDT") == (2500.0, 3000.0, 3500.0)
    assert webapp._pam_manual_levels("ETHUSDT") == [2500.0, 3000.0]


def test_triggered_alert_is_no_longer_a_level():
    a = _db.price_alerts_insert("SOL", 200, 0.1)
    _db.price_alerts_update(a["id"], status="triggered")
    assert webapp._pam_levels("SOLUSDT") == ()


def test_sr_job_covers_alert_coins(monkeypatch):
    _db.price_alerts_insert("XAUT", 4500, 0.1)
    done = []
    monkeypatch.setattr(webapp, "_sr_refresh_coin", lambda c: done.append(c) or {"status": "ok", "levels": 0, "strong": 0})
    webapp._sr_refresh_job()
    assert "XAUT" in done and "BTC" in done
