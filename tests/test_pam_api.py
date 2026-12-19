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

# Point the DB at a throwaway file BEFORE web.app opens it at import. Shared by
# every test module (web.app creates the tables once, in the first one).
from core import db as _db  # noqa: E402
if not getattr(_db, "_TEST_DIR", None):
    _db._TEST_DIR = tempfile.mkdtemp()
    _db.DATA_DIR = _db._TEST_DIR
    _db.DB_PATH = os.path.join(_db._TEST_DIR, "infinity.db")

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


def _set_alert_levels(coin, prices):
    """Your levels = active price-alert targets (set from the Movers chart)."""
    with _db._conn() as c:
        c.execute("DELETE FROM price_alerts WHERE coin=?", (coin,))
    for p in prices:
        _db.price_alerts_insert(coin, p, 0.1)


def test_saved_levels_passed_to_detect(binance, monkeypatch):
    seen = []
    from core.price_action import detect as real_detect

    def spy(df, cfg=None, levels=()):
        seen.append(list(levels))
        return real_detect(df, cfg, levels)

    monkeypatch.setattr("core.price_action.detect", spy)
    _set_alert_levels("BTC", [60000, 72000.5])
    try:
        d = webapp._get_pam_data("BTCUSDT")
        assert d["levels"] == [60000.0, 72000.5]
        assert seen[-1] == [60000.0, 72000.5]
        # A level change re-runs detect() on the cached candles without refetching.
        _set_alert_levels("BTC", [65000])
        d = webapp._get_pam_data("BTCUSDT")
        assert d["levels"] == [65000.0] and seen[-1] == [65000.0]
        assert len(binance["calls"]) == 1
    finally:
        _set_alert_levels("BTC", [])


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


def test_too_few_candles_is_insufficient_history(binance):
    binance["rows"] = klines(n=30)
    d = webapp._get_pam_data("NEWUSDT")
    assert d["status"] == "insufficient_history" and d["candles"] == 29   # 30 minus the forming one
    webapp._get_pam_data("NEWUSDT")
    assert len(binance["calls"]) == 1          # cached: a new listing is not refetched every minute


def test_garbage_response_is_error(binance):
    binance["rows"] = [["x"]] * 100
    assert webapp._get_pam_data("BTCUSDT")["status"] == "error"


@pytest.mark.parametrize("bad", ["../etc", "BTC-USDT", "A" * 30, "BT C"])
def test_invalid_symbol(binance, client, bad):
    d = webapp._get_pam_data(bad)
    assert d["status"] == "error" and d["message"] == "invalid symbol"
    assert binance["calls"] == []


# ── Phase 3: cache expiry at the 4H close ────────────────────────────────────

def test_cache_expires_when_next_4h_candle_closes(binance, monkeypatch):
    webapp._get_pam_data("ETHUSDT")
    entry = webapp._pam_cache[("spot", "ETHUSDT")]
    nc = entry["next_close"]
    entry["ts"] = nc - 120                     # fetched 2 min before the close: TTL not the limit
    monkeypatch.setattr(webapp.time, "time", lambda: nc - 1)
    webapp._get_pam_data("ETHUSDT")
    assert len(binance["calls"]) == 1          # still before the close: cached
    monkeypatch.setattr(webapp.time, "time", lambda: nc + 1)
    webapp._get_pam_data("ETHUSDT")
    assert len(binance["calls"]) == 2          # 3 min old, but a new candle closed: refetched


# ── Phase 3: Layer 3 Price Structure vote from PAM ───────────────────────────

def _pam_ok(daily="BULL", vote=1, event="BOS_UP", setups=()):
    return {"status": "ok", "symbol": "BTCUSDT", "setups": list(setups),
            "read": {"daily_state": daily, "h4_state": "BEAR_PENDING", "layer3_vote": vote,
                     "daily_last_event": {"event": event, "time": "2026-12-01T00:00:00+00:00"} if event else None,
                     "last_daily_pivots": [["HL", 90000.0], ["HH", 99000.0]], "nearest_zones": []}}


@pytest.mark.parametrize("daily,vote,color", [("BULL", 1, "green"), ("BEAR", -1, "red"),
                                              ("BULL_PENDING", 0, "yellow"), ("RANGE", 0, "grey")])
def test_layer3_structure_vote(monkeypatch, daily, vote, color):
    monkeypatch.setattr(webapp, "_get_pam_data", lambda s: _pam_ok(daily, vote, "BOS_UP"))
    d = webapp._layer3_price_structure("BTCUSDT")
    assert d["signal"] == vote and d["color"] == color
    assert d["label"] == f"Daily {daily} — last BOS_UP"
    assert d["h4_state"] == "BEAR_PENDING" and d["pivots"]


def test_layer3_structure_label_without_event(monkeypatch):
    monkeypatch.setattr(webapp, "_get_pam_data", lambda s: _pam_ok("RANGE", 0, None))
    assert webapp._layer3_price_structure("BTCUSDT")["label"] == "Daily RANGE"


def test_layer3_structure_error_drops_out_of_verdict(monkeypatch):
    monkeypatch.setattr(webapp, "_get_pam_data",
                        lambda s: {"status": "error", "symbol": s, "message": "boom"})
    d = webapp._layer3_price_structure("BTCUSDT")
    assert d == {"error": "boom"}
    v = webapp._layer3_verdict_calc({"signal": 1}, None, {"signal": 1}, {"signal": 0})
    assert v["total"] == 3 and v["code"] == "LONG"


def test_layer3_verdict_thresholds_unchanged():
    calc = lambda *sig: webapp._layer3_verdict_calc(*[{"signal": x} for x in sig])["code"]
    assert calc(1, 1, 0, 0) == "LONG" and calc(-1, -1, 0, 0) == "SHORT"
    assert calc(1, 0, 0, 0) == "WEAK_LONG" and calc(-1, 0, 0, 0) == "WEAK_SHORT"
    assert calc(1, -1, 0, 0) == "NEUTRAL"


def test_layer3_payload_uses_pam(binance, monkeypatch):
    monkeypatch.setattr(webapp, "_get_pam_data", lambda s: _pam_ok("BEAR", -1, "BOS_DN"))
    monkeypatch.setattr(webapp, "_layer3_order_book", lambda s: {"signal": 0, "label": "x", "color": "grey"})
    binance["rows"] = klines(n=21)
    webapp._layer3_cache.clear()
    d = webapp._get_layer3_data("BTCUSDT")
    webapp._layer3_cache.clear()
    assert d["price_structure"]["signal"] == -1 and d["price_structure"]["source"] == "pam"
    assert d["verdict"]["total"] == 4


# ── Phase 3: Telegram job ─────────────────────────────────────────────────────

def _bar(hours_ago):
    """ISO open time of the 4H bar that closed `hours_ago` hours ago."""
    from datetime import datetime, timezone
    return datetime.fromtimestamp(time.time() - (hours_ago + 4) * 3600, timezone.utc).isoformat()


def _sig(side="LONG", status="SIGNAL", hours_ago=0.05, **kw):
    s = {"time": _bar(hours_ago), "side": side, "status": status, "score": 72.4, "grade": "A",
         "entry": 90000.0, "stop": 88000.0, "tp": 99000.0, "stop_pct": 2.22, "R": 4.5,
         "tp_source": "nearest_level", "reasons": "", "in_zone": True, "fresh_zone": True,
         "discount": False, "at_level": False, "sweep": True}
    s.update(kw)
    return s


@pytest.fixture
def job(monkeypatch):
    with _db._conn() as c:
        c.execute("DELETE FROM pam_signals")
    _db.signal_config_set("telegram_enabled", True)
    state = {"setups": {}, "sent": [], "ok": True, "errors": set()}

    def fake_pam(symbol):
        if symbol in state["errors"]:
            raise RuntimeError("boom")
        return _pam_ok(setups=state["setups"].get(symbol, []))

    def fake_send(text, parse_mode="Markdown"):
        state["sent"].append(text)
        return state["ok"]

    monkeypatch.setattr(webapp, "_get_pam_data", fake_pam)
    monkeypatch.setattr(webapp, "send_telegram_message", fake_send)
    yield state
    _db.signal_config_set("telegram_enabled", True)


def test_job_sends_new_signal_once(job):
    job["setups"]["BTCUSDT"] = [_sig(), _sig(status="REJECTED", reasons="R=1.20")]
    webapp._pam_signals_job()
    webapp._pam_signals_job()
    assert len(job["sent"]) == 1
    rows = _db.pam_signals_recent()
    assert len(rows) == 1 and rows[0]["symbol"] == "BTCUSDT" and rows[0]["side"] == "LONG"
    assert rows[0]["grade"] == "A" and rows[0]["r"] == 4.5 and rows[0]["sent"] == 1


def test_job_key_is_symbol_bar_side(job):
    t = _bar(0.05)
    job["setups"]["BTCUSDT"] = [_sig(time=t), _sig(side="SHORT", time=t, entry=1, stop=2, tp=0.5)]
    job["setups"]["ETHUSDT"] = [_sig(time=t)]
    webapp._pam_signals_job()
    assert len(job["sent"]) == 3 and len(_db.pam_signals_recent()) == 3


def test_job_skips_stale_signals(job):
    job["setups"]["BTCUSDT"] = [_sig(hours_ago=13), _sig(hours_ago=11, side="SHORT")]
    webapp._pam_signals_job()
    assert len(job["sent"]) == 1 and "SHORT" in job["sent"][0]


def test_job_failed_send_is_retried(job):
    job["setups"]["BTCUSDT"] = [_sig()]
    job["ok"] = False
    webapp._pam_signals_job()
    assert _db.pam_signals_recent() == []
    job["ok"] = True
    webapp._pam_signals_job()
    assert len(job["sent"]) == 2 and len(_db.pam_signals_recent()) == 1


def test_job_telegram_disabled_records_without_sending(job):
    _db.signal_config_set("telegram_enabled", False)
    job["setups"]["BTCUSDT"] = [_sig()]
    webapp._pam_signals_job()
    assert job["sent"] == []
    rows = _db.pam_signals_recent()
    assert len(rows) == 1 and rows[0]["sent"] == 0
    _db.signal_config_set("telegram_enabled", True)
    webapp._pam_signals_job()
    assert job["sent"] == []                   # not sent late when switched back on


def test_job_one_coin_failing_does_not_stop_others(job):
    job["errors"].add("BTCUSDT")
    job["setups"]["ETHUSDT"] = [_sig()]
    webapp._pam_signals_job()
    assert len(job["sent"]) == 1


def test_job_scheduled_after_each_4h_close():
    j = webapp._signal_scheduler.get_job("pam_signals")
    fields = {f.name: str(f) for f in j.trigger.fields}
    assert fields["hour"] == "*/4" and fields["minute"] == "2"


def test_message_contents():
    text = webapp._format_pam_signal("BTCUSDT", _sig())
    for part in ("BTC LONG", "Grade A", "Entry: $90,000", "Stop: $88,000", "−2.22%",
                 "TP: $99,000", "nearest level", "R: 4.5", "Step 4", "Step 7", "✓ zone (fresh)", "✗ discount"):
        assert part in text, part
    assert "_" not in text                     # legacy Markdown: underscores would break it
    short = webapp._format_pam_signal("ZECUSDT", _sig(side="SHORT", entry=400.5, stop=410.25, tp=360.0, stop_pct=2.43))
    assert "ZEC SHORT" in short and "$400.50" in short and "+2.43%" in short and "premium" in short


def test_signals_route(job, client):
    job["setups"]["BTCUSDT"] = [_sig()]
    job["setups"]["ETHUSDT"] = [_sig()]
    webapp._pam_signals_job()
    assert len(client.get("/api/pam/signals").get_json()) == 2
    rows = client.get("/api/pam/signals?symbol=eth").get_json()
    assert len(rows) == 1 and rows[0]["symbol"] == "ETHUSDT"


# ── Movers × PAM (Phase 2 of the Movers task) ────────────────────────────────

class BinanceByUrl:
    """Mock that serves per-symbol klines and can fail chosen symbols."""
    def __init__(self):
        self.calls, self.rows, self.fail = [], {}, set()

    def __call__(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {})))
        sym = (params or {}).get("symbol")
        if sym in self.fail:
            raise requests.ConnectionError(f"{sym} down")
        return Resp(self.rows.get(sym) or klines())


@pytest.fixture
def bmock(monkeypatch):
    m = BinanceByUrl()
    monkeypatch.setattr(requests, "get", m)
    webapp._pam_cache.clear()
    yield m
    webapp._pam_cache.clear()


def test_movers_pam_batch_isolates_failures(bmock, client):
    bmock.fail.add("BBBUSDT")
    bmock.rows["NEWUSDT"] = klines(n=30)
    d = client.get("/api/movers/pam?market=spot&symbols=AAAUSDT,BBBUSDT,NEWUSDT").get_json()
    assert set(d) == {"AAAUSDT", "BBBUSDT", "NEWUSDT"}
    a = d["AAAUSDT"]
    assert a["status"] == "ok" and a["daily_state"] in ("BULL", "BULL_PENDING", "RANGE", "BEAR_PENDING", "BEAR")
    for side in ("bull", "bear"):
        assert set(a[side]) == {"status", "distance_pct", "R", "viable", "reason"}
        assert a[side]["status"] in ("ACTIVE", "ARMED", "WAITING", "NO_TRADE", "BLOCKED")
        assert isinstance(a[side]["reason"], str)
    assert a["lead"] in ("bull", "bear", None)
    assert d["BBBUSDT"]["status"] == "error" and "down" in d["BBBUSDT"]["message"]
    assert d["NEWUSDT"]["status"] == "insufficient_history"
    json.dumps(d, allow_nan=False)


def test_movers_pam_new_listing_30_candles(bmock):
    bmock.rows["NEWUSDT"] = klines(n=30)
    d = webapp._pam_compact("NEWUSDT")
    assert d["status"] == "insufficient_history" and d["candles"] == 29


def test_movers_pam_futures_url(bmock, client):
    client.get("/api/movers/pam?market=futures&symbols=AAAUSDT")
    url, params = bmock.calls[0]
    assert url == "https://fapi.binance.com/fapi/v1/klines"
    assert params == {"symbol": "AAAUSDT", "interval": "4h", "limit": 1000}
    client.get("/api/movers/pam?market=spot&symbols=AAAUSDT")
    assert bmock.calls[1][0] == "https://api.binance.com/api/v3/klines"
    assert set(webapp._pam_cache) == {("futures", "AAAUSDT"), ("spot", "AAAUSDT")}


def test_movers_pam_shares_cache_and_cap(bmock, client):
    client.get("/api/movers/pam?symbols=AAAUSDT,aaausdt")          # dedupe, case-insensitive
    client.get("/api/movers/pam?symbols=AAAUSDT")
    webapp._get_pam_data("AAAUSDT")                                # full read reuses the candles
    assert len(bmock.calls) == 1
    syms = ",".join(f"C{i:02d}USDT" for i in range(51))
    r = client.get(f"/api/movers/pam?symbols={syms}")
    assert r.status_code == 400 and "50" in r.get_json()["message"]
    assert len(bmock.calls) == 1                                   # nothing fetched for a rejected batch
    syms50 = ",".join(f"C{i:02d}USDT" for i in range(50))
    assert len(client.get(f"/api/movers/pam?symbols={syms50}").get_json()) == 50


@pytest.mark.parametrize("qs", ["symbols=", "market=margin&symbols=AAAUSDT"])
def test_movers_pam_bad_requests(bmock, client, qs):
    r = client.get(f"/api/movers/pam?{qs}")
    assert r.status_code == 400 and r.get_json()["status"] == "error"


def test_movers_pam_passes_saved_levels_only_when_watched(bmock, monkeypatch):
    seen = {}
    from core import price_action
    real = price_action.scenarios
    monkeypatch.setattr(price_action, "scenarios",
                        lambda df, cfg=None, levels=(), setups=None: seen.setdefault("x", []).append(list(levels)) or real(df, cfg, levels, setups))
    _set_alert_levels("AAA", [1.5, 2.5])
    try:
        webapp._pam_compact("AAAUSDT")
        webapp._pam_compact("ZZZUSDT")
    finally:
        _set_alert_levels("AAA", [])
    assert seen["x"] == [[1.5, 2.5], []]



# NO_TRADE: at the area but the trade fails the risk rules (MIRA/USDT case)

def _scen(status, **kw):
    s = dict(status=status, daily_state="BEAR", price=0.0246, area=None, trigger=None, entry=None,
             stop=None, tp=None, tp_source=None, stop_pct=None, R=None, viable=None,
             distance_pct=None, flip_level=None, note="", reason="")
    s.update(kw)
    return s


def _fake_scenarios(bull, bear, lead):
    return lambda df, cfg=None, levels=(), setups=None: dict(bull=bull, bear=bear, lead=lead)


def test_movers_pam_compact_no_trade_side(bmock, client, monkeypatch):
    from core import price_action
    bear = _scen("NO_TRADE", trigger=0.0246, entry=0.0246, stop=0.05675, tp=0.02488 - 0.001,
                 stop_pct=130.7, R=0.0, viable=False, reason="stop 130.7% (needs 2–5%)",
                 note="at the area, but the trade fails the risk rules")
    monkeypatch.setattr(price_action, "scenarios", _fake_scenarios(_scen("BLOCKED"), bear, None))
    d = client.get("/api/movers/pam?symbols=MIRAUSDT").get_json()["MIRAUSDT"]
    assert d["status"] == "ok" and d["lead"] is None
    assert d["bear"] == {"status": "NO_TRADE", "distance_pct": None, "R": 0.0, "viable": False,
                         "reason": "stop 130.7% (needs 2–5%)"}
    assert d["bull"]["status"] == "BLOCKED" and d["bull"]["reason"] == ""
    json.dumps(d, allow_nan=False)


def test_movers_pam_compact_reason_for_waiting_and_missing_reason(bmock, monkeypatch):
    from core import price_action
    bull = _scen("WAITING", distance_pct=7.5, R=1.2, viable=False, reason="reward 1.2R (needs 3R)")
    bear = _scen("NO_TRADE", viable=False)
    bear.pop("reason")                                   # older engine output: never None in the API
    monkeypatch.setattr(price_action, "scenarios", _fake_scenarios(bull, bear, "bull"))
    d = webapp._pam_compact("AAAUSDT")
    assert d["lead"] == "bull"
    assert d["bull"]["reason"] == "reward 1.2R (needs 3R)" and d["bull"]["distance_pct"] == 7.5
    assert d["bear"]["status"] == "NO_TRADE" and d["bear"]["reason"] == ""


def test_movers_pam_detail_no_trade_scenario(bmock, client, monkeypatch):
    from core import price_action
    bear = _scen("NO_TRADE", trigger=0.0246, entry=0.0246, stop=0.05675, tp=0.0238,
                 stop_pct=130.7, R=0.0, viable=False, reason="stop 130.7% (needs 2–5%)")
    monkeypatch.setattr(price_action, "scenarios", _fake_scenarios(_scen("BLOCKED"), bear, None))
    d = client.get("/api/movers/pam/AAAUSDT?market=spot").get_json()
    sc = d["chart"]["scenarios"]
    assert d["status"] == "ok" and sc["lead"] is None
    assert sc["bear"]["status"] == "NO_TRADE" and sc["bear"]["reason"].startswith("stop 130.7%")
    json.dumps(d, allow_nan=False)


def test_real_engine_lead_never_no_trade(bmock):
    d = webapp._pam_compact("AAAUSDT")
    assert d["status"] == "ok"
    if d["lead"]:
        assert d[d["lead"]]["status"] not in ("NO_TRADE", "BLOCKED")
    for side in ("bull", "bear"):
        if d[side]["status"] == "NO_TRADE":
            assert d[side]["reason"] and d[side]["viable"] is False

# history block

def _mover_event(change, market="futures", outcomes=None, ts=[0]):
    ts[0] += 1
    ev = {"symbol": f"X{ts[0]}USDT", "market": market, "detected_at": 1_700_000_000_000 + ts[0],
          "direction": "gain" if change > 0 else "loss", "change_24h_pct": change,
          "price_at_detection": 1.0, "quote_volume_24h": 1e7, "vol_ratio_7d": None,
          "funding_rate": None, "oi_change_24h_pct": None, "source": "live"}
    outs = [{"horizon": h, "price_at_horizon": 1 + r / 100, "return_pct": r, "max_up_pct": max(r, 0),
             "max_down_pct": min(r, 0), "note": None, "filled_at": 1} for h, r in (outcomes or {}).items()]
    _db.mover_event_insert(ev, outs)


@pytest.fixture
def events_db():
    with _db._conn() as c:
        c.execute("DELETE FROM mover_outcomes"); c.execute("DELETE FROM mover_events")
    yield
    with _db._conn() as c:
        c.execute("DELETE FROM mover_outcomes"); c.execute("DELETE FROM mover_events")


def test_history_bucket_choice(events_db):
    for _ in range(12):
        _mover_event(30, outcomes={"4h": -1.0, "24h": -4.0, "3d": 2.0})      # 25–40% gains
    _mover_event(45, outcomes={"24h": 9.0})                                   # other bucket
    _mover_event(-30, outcomes={"24h": 5.0})                                  # other direction
    _mover_event(30, market="spot", outcomes={"24h": 9.0})                    # other market
    h = webapp._movers_pam_history("futures", 31.2)
    assert h["bucket"] == "25–40%" and h["direction"] == "gain" and h["events"] == 12
    d24 = h["horizons"]["24h"]
    assert d24["n"] == 12 and d24["reversed_pct"] == 100.0 and d24["median"] == -4.0
    assert set(d24) == {"n", "reversed_pct", "median", "p25", "p75", "small_sample"}
    assert h["small_sample"] is False and h["horizons"]["3d"]["reversed_pct"] == 0.0
    loss = webapp._movers_pam_history("futures", -27)
    assert loss["direction"] == "loss" and loss["events"] == 1 and loss["small_sample"] is True
    assert loss["horizons"]["24h"]["reversed_pct"] == 100.0                 # a loss followed by a rise
    assert webapp._movers_pam_history("futures", 75)["bucket"] == "60%+"
    assert webapp._movers_pam_history("futures", 12)["bucket"] == "<25%"


def test_movers_pam_detail(bmock, client, events_db):
    for _ in range(3):
        _mover_event(50, market="spot", outcomes={"24h": -2.0})
    d = client.get("/api/movers/pam/AAAUSDT?market=spot&change_pct=48.5").get_json()
    assert d["status"] == "ok" and d["market"] == "spot"
    c = d["chart"]
    assert len(c["candles"]) == 120 and set(c["scenarios"]) == {"bull", "bear", "lead"}
    assert {"pivots", "events", "zones", "daily_state", "h4_state"} <= set(c)
    assert d["history"]["bucket"] == "40–60%" and d["history"]["events"] == 3
    assert d["history"]["small_sample"] is True
    json.dumps(d, allow_nan=False)
    assert set(_all_types(d)) <= {str, int, float, bool, type(None)}
    nohist = client.get("/api/movers/pam/AAAUSDT?market=spot").get_json()
    assert nohist["history"] is None and len(bmock.calls) == 1             # chart cached


def test_movers_pam_detail_errors_are_payloads(bmock, client):
    bmock.fail.add("BBBUSDT")
    d = client.get("/api/movers/pam/BBBUSDT?market=futures&change_pct=30").get_json()
    assert d["status"] == "error" and "history" in d
    assert client.get("/api/movers/pam/BBB-USDT").get_json()["status"] == "error"
