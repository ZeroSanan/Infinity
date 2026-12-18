"""Movers "Stocks & gold" view: tokenized stocks (bStocks) and gold instead of crypto.
Binance is mocked. Run:  python3 -m pytest tests/test_movers_stocks.py -q
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from core import mover_events as me  # noqa: E402
from tests.test_pam_api import client, webapp  # noqa: E402,F401


def tk(sym, pct, vol=10e6, price=100.0):
    return {"symbol": sym, "lastPrice": str(price), "priceChangePercent": str(pct), "quoteVolume": str(vol),
            "highPrice": str(price * 1.05), "lowPrice": str(price * 0.95), "count": 1000}


TICKERS = [tk("BTCUSDT", 2.0, 2e9), tk("PEPEUSDT", 30.0, 5e8), tk("SPCXBUSDT", 4.2, 16e6, 135),
           tk("ANTBUSDT", -3.1, 0.4e6, 90), tk("XAUTUSDT", 0.6, 30e6, 4300), tk("TSLABUSDT", -1.0, 2e6),
           tk("USDCUSDT", 0.01, 1e9), tk("NEWXBUSDT", 9.0, 1e6)]


@pytest.fixture
def tickers(monkeypatch):
    monkeypatch.setattr(webapp, "_movers_fetch_tickers", lambda market: (TICKERS, 1_700_000_000.0))


def test_stock_base():
    assert me.stock_base("SPCXBUSDT") == "SPCXB" and me.stock_base("ANTBUSDT") == "ANTB"
    assert me.stock_base("XAUTUSDT") == "XAUT"
    assert me.stock_base("BTCUSDT") is None and me.stock_base("SPCXBUSDC") is None


def test_spacex_anthropic_stay_out_of_crypto_lists_but_gold_stays_in():
    assert me.eligible_base("SPCXBUSDT") is None and me.eligible_base("ANTBUSDT") is None
    assert me.eligible_base("XAUTUSDT") == "XAUT"


def test_extra_stock_bases_from_env(monkeypatch):
    monkeypatch.setenv("MOVERS_STOCK_BASES", "newxb, ")
    assert me.stock_base("NEWXBUSDT") == "NEWXB"
    assert me.eligible_base("NEWXBUSDT") is None


def test_stocks_universe(tickers):
    d = webapp._get_movers_data("spot", min_vol=0, universe="stocks")
    assert d["status"] == "ok" and d["universe_kind"] == "stocks"
    up = [r["base"] for r in d["gainers"]]
    down = [r["base"] for r in d["losers"]]
    assert up == ["SPCXB", "XAUT"] and down == ["ANTB", "TSLAB"]
    names = {r["base"]: r["name"] for r in d["gainers"] + d["losers"]}
    assert names["SPCXB"] == "SpaceX" and names["ANTB"] == "Anthropic" and names["XAUT"] == "Gold"


def test_crypto_universe_unchanged(tickers):
    d = webapp._get_movers_data("spot", min_vol=0)
    bases = {r["base"] for r in d["gainers"] + d["losers"]}
    assert {"BTC", "PEPE", "XAUT"} <= bases
    assert not bases & {"SPCXB", "ANTB", "TSLAB", "USDC"}
    assert all(r["name"] is None for r in d["gainers"] + d["losers"])


def test_route_universe_param(tickers, client):
    d = client.get("/api/movers?market=spot&min_vol=0&universe=stocks").get_json()
    assert d["status"] == "ok" and d["gainers"][0]["base"] == "SPCXB"
    bad = client.get("/api/movers?universe=forex").get_json()
    assert bad["status"] == "error"
