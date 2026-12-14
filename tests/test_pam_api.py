"""Tests for the PAM fetcher and GET /api/pam/<symbol> (web/app.py).

Binance is mocked; no network. Run:  python3 -m pytest tests/test_pam_api.py -q
"""
import json
import os
import sys
import tempfile
import time

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

# Point the DB at a throwaway file BEFORE web.app opens it at import.
_tmp = tempfile.mkdtemp()
from core import db as _db  # noqa: E402
_db.DATA_DIR = _tmp
_db.DB_PATH = os.path.join(_tmp, "infinity.db")

from core import level_watcher  # noqa: E402
from web import app as webapp  # noqa: E402
from tests.test_pam import synth  # noqa: E402

H4 = 4 * 3600 * 1000


def klines(n=1000, forming=True):
    """Binance-shaped klines from synthetic data, ending at 'now'. With forming=True the
    last row is the still-open candle (close time in the future)."""
    df = synth(3, bars=n)
    now = int(time.time() * 1000)
    last_open = (now // H4) * H4 if forming else (now // H4 - 1) * H4
    start = last_open - (n - 1) * H4
    rows = []
    for i, (o, h, l, c) in enumerate(df[["open", "high", "low", "close"]].itertuples(index=False)):
        ot = start + i * H4
        rows.append([ot, str(o), str(h), str(l), str(c), "1.0", ot + H4 - 1, "1.0", 1, "0", "0", "0"])
    return rows


class Resp:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error")


@pytest.fixture
def binance(monkeypatch):
    """Mock requests.get; returns a dict holding the calls and the response to serve."""
    state = {"calls": [], "rows": klines(), "status": 200, "exc": None}

    def fake_get(url, params=None, timeout=None):
        state["calls"].append((url, dict(params or {}), timeout))
        if state["exc"]:
            raise state["exc"]
        return Resp(state["rows"], state["status"])

    monkeypatch.setattr(requests, "get", fake_get)
    webapp._pam_cache.clear()
    yield state
    webapp._pam_cache.clear()


@pytest.fixture
def client():
    return webapp.app.test_client()


def test_ok_payload_and_request_params(binance, client):
    r = client.get("/api/pam/btc")
    assert r.status_code == 200
    d = r.get_json()
    assert d["status"] == "ok" and d["symbol"] == "BTCUSDT"
    url, params, timeout = binance["calls"][0]
    assert url.endswith("/api/v3/klines") and "api.binance.com" in url
    assert params == {"symbol": "BTCUSDT", "interval": "4h", "limit": 1000}
    assert timeout == 8
    assert set(d["read"]) >= {"price", "daily_state", "h4_state", "layer3_vote", "last_daily_pivots", "nearest_zones"}
    assert len(d["setups"]) <= 10
    for s in d["setups"]:
        assert s["grade"] in ("A", "B", "C") and s["side"] in ("LONG", "SHORT")


def test_forming_candle_dropped(binance):
    d = webapp._get_pam_data("BTCUSDT")
    assert d["candles"] == 999
    binance["rows"] = klines(forming=False)
    webapp._pam_cache.clear()
    d = webapp._get_pam_data("BTCUSDT")
    assert d["candles"] == 1000


def test_payload_is_strict_json(binance):
    d = webapp._get_pam_data("BTCUSDT")
    json.dumps(d, allow_nan=False)          # raises on NaN/inf or numpy types


def _all_types(v):
    if isinstance(v, dict):
        for x in v.values():
            yield from _all_types(x)
    elif isinstance(v, (list, tuple)):
        for x in v:
            yield from _all_types(x)
    else:
        yield type(v)


def test_only_plain_python_types(binance):
    d = webapp._get_pam_data("BTCUSDT")
    assert set(_all_types(d)) <= {str, int, float, bool, type(None)}


def test_cache_15_min(binance, monkeypatch):
    webapp._get_pam_data("ETHUSDT")
    webapp._get_pam_data("ETHUSDT")
    assert len(binance["calls"]) == 1
    real = time.time
    monkeypatch.setattr(webapp.time, "time", lambda: real() + 15 * 60 + 1)
    webapp._get_pam_data("ETHUSDT")
    assert len(binance["calls"]) == 2


def test_cache_is_per_symbol(binance):
    webapp._get_pam_data("ETHUSDT")
    webapp._get_pam_data("SOLUSDT")
    assert [c[1]["symbol"] for c in binance["calls"]] == ["ETHUSDT", "SOLUSDT"]


def test_saved_levels_passed_to_detect(binance, monkeypatch):
    seen = []
    from core.price_action import detect as real_detect

    def spy(df, cfg=None, levels=()):
        seen.append(list(levels))
        return real_detect(df, cfg, levels)

    monkeypatch.setattr("core.price_action.detect", spy)
    level_watcher.set_coin("BTC", [60000, 72000.5])
    try:
        d = webapp._get_pam_data("BTCUSDT")
        assert d["levels"] == [60000.0, 72000.5]
        assert seen[-1] == [60000.0, 72000.5]
        # A level change re-runs detect() on the cached candles without refetching.
        level_watcher.set_coin("BTC", [65000])
        d = webapp._get_pam_data("BTCUSDT")
        assert d["levels"] == [65000.0] and seen[-1] == [65000.0]
        assert len(binance["calls"]) == 1
    finally:
        level_watcher.set_coin("BTC", [])


def test_no_levels_for_unwatched_coin(binance):
    d = webapp._get_pam_data("DOGEUSDT")
    assert d["status"] == "ok" and d["levels"] == []


@pytest.mark.parametrize("exc", [requests.Timeout("timed out"), requests.ConnectionError("down")])
def test_network_error_payload(binance, client, exc):
    binance["exc"] = exc
    r = client.get("/api/pam/BTCUSDT")
    assert r.status_code == 200
    d = r.get_json()
    assert d["status"] == "error" and d["symbol"] == "BTCUSDT" and d["message"]


def test_http_error_payload_not_cached(binance):
    binance["status"] = 400
    binance["rows"] = {"code": -1121, "msg": "Invalid symbol."}
    assert webapp._get_pam_data("NOPEUSDT")["status"] == "error"
    binance["status"], binance["rows"] = 200, klines()
    assert webapp._get_pam_data("NOPEUSDT")["status"] == "ok"


def test_too_few_candles_is_error(binance):
    binance["rows"] = klines(n=30)
    d = webapp._get_pam_data("NEWUSDT")
    assert d["status"] == "error"


def test_garbage_response_is_error(binance):
    binance["rows"] = [["x"]] * 100
    assert webapp._get_pam_data("BTCUSDT")["status"] == "error"


@pytest.mark.parametrize("bad", ["../etc", "BTC-USDT", "A" * 30, "BT C"])
def test_invalid_symbol(binance, client, bad):
    d = webapp._get_pam_data(bad)
    assert d["status"] == "error" and d["message"] == "invalid symbol"
    assert binance["calls"] == []
