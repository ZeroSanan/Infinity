"""Chart drawings (zones, levels, trend lines, notes) and the Journal.
Binance is mocked. Run: python3 -m pytest tests/test_drawings.py -q"""
import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from core import db as _db  # noqa: E402
from tests.test_pam_api import client, webapp  # noqa: E402,F401

H4 = 4 * 3600 * 1000


@pytest.fixture(autouse=True)
def clean():
    with _db._conn() as c:
        c.execute("DELETE FROM drawings")
    yield


def frame(start_ms, closes):
    idx = pd.to_datetime([start_ms + i * H4 for i in range(len(closes))], unit="ms", utc=True)
    return pd.DataFrame({"open": closes, "high": [c * 1.01 for c in closes], "low": [c * 0.99 for c in closes],
                         "close": closes}, index=idx)


def test_crud_and_validation(client):
    r = client.post("/api/drawings", json={"symbol": "BTCUSDT", "market": "spot", "kind": "zone", "p1": 100, "p2": 95,
                                           "t1": 1_700_000_000_000, "text": "4H demand", "price_at": 110})
    assert r.status_code == 201
    did = r.get_json()["drawing"]["id"]
    assert client.post("/api/drawings", json={"symbol": "BTCUSDT", "kind": "trend", "p1": 1, "p2": 2, "t1": 1}).status_code == 400
    assert client.post("/api/drawings", json={"symbol": "btc", "kind": "level", "p1": 1, "t1": 1}).status_code == 400
    assert client.post("/api/drawings", json={"symbol": "BTCUSDT", "kind": "zone", "p1": 1, "t1": 1}).status_code == 400
    rows = client.get("/api/drawings?symbol=BTCUSDT&market=spot").get_json()["drawings"]
    assert len(rows) == 1 and rows[0]["text"] == "4H demand" and rows[0]["status"] == "open"
    assert client.get("/api/drawings?symbol=BTCUSDT&market=futures").get_json()["drawings"] == []
    r = client.put(f"/api/drawings/{did}", json={"status": "right"})
    assert r.get_json()["drawing"]["status"] == "right" and r.get_json()["drawing"]["reviewed_at"]
    assert client.put(f"/api/drawings/{did}", json={"status": "maybe"}).status_code == 400
    assert client.delete(f"/api/drawings/{did}").status_code == 200
    assert client.delete(f"/api/drawings/{did}").status_code == 404


def test_outcome_zone_level_trend_note():
    t0 = 1_700_000_000_000
    df = frame(t0, [110, 108, 104, 99, 101, 112])        # dips to ~98 then rallies
    base = dict(created_ms=t0 + H4 // 2, price_at=110.0, t1=t0)
    z = webapp._drawing_outcome(dict(base, kind="zone", p1=100, p2=95), df)
    assert z["touched"] and z["candles"] == 6 and z["max_down_pct"] < -9 and z["now_pct"] == pytest.approx(1.82, abs=0.01)
    assert not webapp._drawing_outcome(dict(base, kind="level", p1=90), df)["touched"]
    tr = webapp._drawing_outcome(dict(base, kind="trend", p1=100, p2=101, t2=t0 + 5 * H4), df)
    assert tr["touched"]
    assert webapp._drawing_outcome(dict(base, kind="note", p1=110, dir="up"), df)["went_your_way"]
    assert not webapp._drawing_outcome(dict(base, kind="note", p1=110, dir="down"), df)["went_your_way"]
    assert webapp._drawing_outcome(dict(base, created_ms=t0 + 99 * H4, kind="level", p1=100), df) == {"candles": 0}


def test_journal(client, monkeypatch):
    t0 = 1_700_000_000_000
    import time as _t
    now = int(_t.time() * 1000)
    df = frame(now - 8 * H4, [100] * 9 + [120])      # the last candle opens after the drawing
    df.iloc[-1, df.columns.get_loc("low")] = 100.0          # the last 4H candle runs 100 -> 121
    monkeypatch.setattr(webapp, "_pam_frame", lambda sym, market: {"df": df})
    a = client.post("/api/drawings", json={"symbol": "ETHUSDT", "kind": "level", "p1": 115, "t1": t0, "price_at": 100}).get_json()["drawing"]
    client.post("/api/drawings", json={"symbol": "SOLUSDT", "kind": "note", "p1": 50, "t1": t0, "dir": "down", "price_at": 100})
    client.put(f"/api/drawings/{a['id']}", json={"status": "right"})
    j = client.get("/api/drawings/journal?days=30").get_json()
    assert j["stats"] == {"total": 2, "open": 1, "right": 1, "wrong": 0, "right_pct": 100.0}
    eth = [r for r in j["drawings"] if r["symbol"] == "ETHUSDT"][0]
    assert eth["outcome"]["touched"] is True
    only = client.get("/api/drawings/journal?status=right").get_json()["drawings"]
    assert [r["symbol"] for r in only] == ["ETHUSDT"]
