"""Movers 'Top 25' (market cap) and 'Stocks & gold' (every stock) one-list views.
Binance and CoinGecko are mocked. Run: python3 -m pytest tests/test_movers_top.py -q"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from tests.test_pam_api import client, webapp  # noqa: E402,F401
from tests.test_movers_alerts import tk  # noqa: E402


def _tickers():
    rows = [tk(f"C{i}USDT", (i % 7) - 3, 10 + i) for i in range(40)]
    rows += [tk("BTCUSDT", 1.5, 90000), tk("ETHUSDT", -2, 3000), tk("WBTCUSDT", 1.4, 90000),
             tk("XAUTUSDT", 0.0, 4300), tk("USDCUSDT", 0, 1), tk("SPCXBUSDT", 0.0, 135, count=50),
             tk("ANTBUSDT", 3.0, 410), tk("TSLABUSDT", -1.2, 250)]
    return rows, 1.0


def _fresh(monkeypatch, bases=None, fail=False):
    webapp._top_mcap_cache.update(bases=None, ts=0.0)
    monkeypatch.setattr(webapp, "_movers_fetch_tickers", lambda m: _tickers())

    class R:
        def raise_for_status(self):
            if fail:
                raise RuntimeError("429")
        def json(self):
            return [{"symbol": b.lower()} for b in bases or []]
    monkeypatch.setattr("requests.get", lambda *a, **k: R())


def test_top25_is_market_cap_order_and_skips_wrapped_gold_stables(monkeypatch):
    order = ["BTC", "ETH", "USDT", "WBTC", "XAUT", "USDC", "NOPE"] + [f"C{i}" for i in range(39, -1, -1)]
    _fresh(monkeypatch, order)
    d = webapp._get_movers_data("spot", universe="top")
    assert d["status"] == "ok" and d["rank_source"] == "market_cap"
    bases = [r["base"] for r in d["all"]]
    assert len(bases) == 25 and bases[:3] == ["BTC", "ETH", "C39"]
    assert not {"WBTC", "XAUT", "USDC", "USDT", "NOPE"} & set(bases)
    assert [r["rank"] for r in d["all"]] == list(range(1, 26))



def test_top25_falls_back_to_volume(monkeypatch):
    _fresh(monkeypatch, fail=True)
    d = webapp._get_movers_data("spot", min_vol=0, universe="top")
    assert d["rank_source"] == "volume" and len(d["all"]) == 25


def test_all_stocks_listed_including_flat(monkeypatch):
    _fresh(monkeypatch, [])
    d = webapp._get_movers_data("spot", min_vol=0, universe="stocks")
    bases = [r["base"] for r in d["all"]]
    assert set(bases) == {"SPCXB", "ANTB", "TSLAB", "XAUT"}
    assert bases[0] == "ANTB" and bases[-1] == "TSLAB"      # by 24h %, flat ones included


def test_route_accepts_top(client, monkeypatch):
    _fresh(monkeypatch, ["BTC"])
    j = client.get("/api/movers?market=spot&min_vol=0&universe=top").get_json()
    assert j["status"] == "ok" and j["universe_kind"] == "top" and j["all"][0]["base"] == "BTC"
    assert client.get("/api/movers?universe=nope").get_json()["status"] == "error"
