"""Upcoming events list (FOMC, FRED release dates, earnings, your own events).
Network is mocked. Run: python3 -m pytest tests/test_events.py -q"""
import os
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from core import db as _db, events as ev  # noqa: E402
from tests.test_pam_api import client, webapp  # noqa: E402,F401


def test_fomc_times_are_14_et_in_utc():
    e = {x["at"]: x for x in ev.fomc_events()}
    assert "2027-01-27T19:00:00Z" in e                 # 14:00 EST = 19:00 UTC
    assert "2027-06-09T18:00:00Z" in e                 # 14:00 EDT = 18:00 UTC
    assert e["2027-10-27T18:00:00Z"]["impact"] == "low"
    assert not any(x["at"].startswith("2027-12-08") for x in e.values())   # moved to 17 Nov


def test_fred_events_830_et():
    out = ev.fred_events({10: ["2027-01-13"], 50: ["2027-07-02"]})
    by = {x["title"]: x["at"] for x in out}
    assert by["US CPI (inflation)"] == "2027-01-13T13:30:00Z"
    assert by["US jobs report (NFP)"] == "2027-07-02T12:30:00Z"


def test_earnings_filtered_to_tokenized_stocks():
    out = ev.earnings_events([{"symbol": "TSLA", "date": "2027-01-27", "hour": "amc"},
                              {"symbol": "XYZ", "date": "2027-01-27", "hour": "bmo"},
                              {"symbol": "AAPL", "date": "2027-01-28", "hour": ""}])
    assert [x["title"] for x in out] == ["Tesla earnings", "Apple earnings"]
    assert out[0]["coin"] == "TSLAB" and out[0]["time_known"] and not out[1]["time_known"]


def test_upcoming_window_order_and_dedup():
    now = datetime(2027, 1, 20, tzinfo=timezone.utc)
    evs = ev.fomc_events() + ev.fomc_events() + ev.fred_events({10: ["2027-01-13", "2027-02-10"]})
    up = ev.upcoming(evs, now, days=30)
    assert [x["title"] for x in up] == ["FOMC rate decision", "US CPI (inflation)"]
    assert up[0]["in_hours"] == pytest.approx(7 * 24 + 19)


def test_api_lists_and_manual_add_delete(client, monkeypatch):
    webapp._events_cache.clear()
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
    monkeypatch.setenv("FRED_API_KEY", "x" * 32)

    class R:
        def __init__(self, j): self._j = j
        def json(self): return self._j
        def raise_for_status(self): pass
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    monkeypatch.setattr("requests.get", lambda url, **k: R({"release_dates": [{"date": today}, {"date": "2000-01-01"}]}))
    r = client.post("/api/events", json={"title": "SpaceX FDA-style decision", "date": today, "time": "23:59", "coin": "spcxb", "impact": "high"})
    assert r.status_code == 201
    eid = r.get_json()["event"]["id"]
    d = client.get("/api/events?days=21").get_json()
    assert d["status"] == "ok" and d["sources"]["earnings"]["status"] == "no_key"
    titles = [e["title"] for e in d["events"]]
    assert "SpaceX FDA-style decision" in titles and "US CPI (inflation)" in titles
    man = [e for e in d["events"] if e["kind"] == "manual"][0]
    assert man["coin"] == "SPCXB" and man["at"].endswith("T23:59:00Z")
    assert client.delete(f"/api/events/{eid}").status_code == 200
    assert client.delete(f"/api/events/{eid}").status_code == 404


def test_api_validation(client):
    assert client.post("/api/events", json={"date": "2027-01-01"}).status_code == 400
    assert client.post("/api/events", json={"title": "x", "date": "01/02/2027"}).status_code == 400
    assert client.post("/api/events", json={"title": "x", "date": "2027-01-01", "impact": "huge"}).status_code == 400


def test_fred_failure_degrades(client, monkeypatch):
    webapp._events_cache.clear()
    monkeypatch.setenv("FRED_API_KEY", "x" * 32)
    def boom(*a, **k): raise RuntimeError("proxy")
    monkeypatch.setattr("requests.get", boom)
    d = client.get("/api/events").get_json()
    assert d["status"] == "ok" and d["sources"]["fred"]["status"] == "error"
