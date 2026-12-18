"""Paper trading: storage, routes and the tracking job (Binance mocked)."""
import csv
import io
import os
import sys
import tempfile

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from core import db as _db  # noqa: E402
if not getattr(_db, "_TEST_DIR", None):
    _db._TEST_DIR = tempfile.mkdtemp()
    _db.DATA_DIR = _db._TEST_DIR
    _db.DB_PATH = os.path.join(_db._TEST_DIR, "infinity.db")

from web import app as webapp  # noqa: E402
from tests.test_pam_api import klines as h4_klines  # noqa: E402

MIN = 60_000
T0 = 1_765_000_020_000            # a click 20 s into a minute (UTC ms)
M0 = (T0 // MIN) * MIN            # open time of the click's minute (skipped by the engine)


class Resp:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error")


class FakeBinance:
    """Ticker prices and 1m candles per (market, symbol); 4H candles for PAM."""

    def __init__(self):
        self.price = {}                 # (market, symbol) -> float
        self.m1 = {}                    # (market, symbol) -> [[t, o, h, l, c], ...]
        self.fail = set()               # symbols whose 1m klines fail
        self.calls = []

    def __call__(self, url, params=None, timeout=None, **kw):
        p = dict(params or {})
        self.calls.append((url, p))
        market = "futures" if "fapi" in url else "spot"
        sym = p.get("symbol")
        if url.endswith("/ticker/price"):
            if "symbols" in p:          # batched spot call
                import json
                return Resp([{"symbol": s, "price": str(self.price[("spot", s)])}
                             for s in json.loads(p["symbols"]) if ("spot", s) in self.price])
            if (market, sym) not in self.price:
                return Resp({"code": -1121, "msg": "Invalid symbol."}, 400)
            return Resp({"symbol": sym, "price": str(self.price[(market, sym)])})
        if url.endswith("/klines") and p.get("interval") == "1m":
            if sym in self.fail:
                raise requests.ConnectionError("down")
            rows = [r for r in self.m1.get((market, sym), []) if r[0] >= p.get("startTime", 0)]
            rows = rows[:p.get("limit", 500)]
            return Resp([[t, str(o), str(h), str(l), str(c), "1", t + MIN - 1] for t, o, h, l, c in rows])
        if url.endswith("/klines"):
            return Resp(h4_klines())
        return Resp({}, 404)

    def flat(self, market, sym, start, n, price, hi=None, lo=None):
        """n quiet candles from `start` at `price` (optionally one range)."""
        self.m1.setdefault((market, sym), []).extend(
            [[start + i * MIN, price, hi or price, lo or price, price] for i in range(n)])


@pytest.fixture
def bn(monkeypatch):
    b = FakeBinance()
    monkeypatch.setattr(requests, "get", b)
    webapp._pam_cache.clear()
    webapp._paper_price_cache.clear()
    yield b
    webapp._pam_cache.clear()


@pytest.fixture
def clock(monkeypatch):
    c = {"now": T0}
    monkeypatch.setattr(webapp, "_paper_now_ms", lambda: c["now"])
    return c


@pytest.fixture
def tg(monkeypatch):
    sent = []
    monkeypatch.setattr(webapp, "send_telegram_message", lambda text, parse_mode="Markdown": sent.append((text, parse_mode)) or True)
    return sent


@pytest.fixture(autouse=True)
def clean_db():
    _db.init_db()
    with _db._conn() as c:
        c.execute("DELETE FROM paper_events")
        c.execute("DELETE FROM paper_trades")
        c.execute("DELETE FROM paper_config")
    yield


@pytest.fixture
def client():
    return webapp.app.test_client()


def order(client, **kw):
    body = dict(symbol="AAA", market="spot", side="buy", order_type="market", stop=96, tp=112, risk_usd=20)
    body.update(kw)
    return client.post("/api/paper/orders", json=body)


# ── placing orders ─────────────────────────────────────────────────────────────

def test_market_order_fills_now_with_snapshot(bn, clock, tg, client):
    bn.price[("spot", "AAAUSDT")] = 100.0
    r = order(client, note="first")
    assert r.status_code == 201
    t = r.get_json()["trade"]
    assert t["status"] == "open" and t["entry"] == 100.0 and t["filled_ms"] == T0 and t["last_ms"] == T0
    assert t["side"] == "LONG" and t["symbol"] == "AAAUSDT" and t["run_id"] == 1 and t["note"] == "first"
    assert t["initial_stop"] == 96 and t["risk_per_unit"] == 4.0
    assert t["position_usd"] == 500 and t["leverage"] == 5          # $20 / 4 % = $500 → 5x on $100
    snap = t["snapshot"]
    assert snap["price"] == 100.0 and snap["scenario_status"] in ("ACTIVE", "ARMED", "WAITING", "NO_TRADE", "BLOCKED")
    assert set(snap["scenario"]) == {"status", "viable", "reason", "R", "area"}
    assert snap["daily_state"] and "lead" in snap and "sr_above" in snap and "sr_below" in snap
    assert "layers" not in snap                                       # not a dashboard coin
    ev = client.get(f"/api/paper/trades/{t['id']}").get_json()["trade"]["events"]
    assert [e["type"] for e in ev] == ["placed", "fill"]
    assert tg == [("🧪 PAPER AAA LONG filled at $100.00 (stop $96.00, target $112.00)", None)]


def test_snapshot_has_layers_for_dashboard_coin(bn, clock, client):
    bn.price[("spot", "BTCUSDT")] = 100.0
    t = order(client, symbol="BTC").get_json()["trade"]
    assert set(t["snapshot"]["layers"]) == {"l1_verdict", "l2_verdict", "l3_verdict", "master"}
    assert "tier" in t["snapshot"]


def test_snapshot_survives_pam_failure(bn, clock, client, monkeypatch):
    bn.price[("spot", "AAAUSDT")] = 100.0
    monkeypatch.setattr(webapp, "_pam_chart", lambda s, m: {"status": "error", "message": "boom"})
    t = order(client).get_json()["trade"]
    assert t["snapshot"]["scenario_status"] is None and t["snapshot"]["pam"] == "error"


def test_limit_order_pending_and_futures_ticker(bn, clock, client):
    bn.price[("futures", "AAAUSDT")] = 100.0
    r = order(client, market="futures", side="sell", order_type="limit", entry=104, stop=108, tp=92)
    assert r.status_code == 201
    t = r.get_json()["trade"]
    assert t["status"] == "pending" and t["limit_price"] == 104 and t["entry"] is None
    assert t["expires_ms"] == T0 + 48 * 3_600_000 and t["side"] == "SHORT"
    assert any("/fapi/v1/ticker/price" in u for u, _ in bn.calls)


@pytest.mark.parametrize("kw, msg", [
    (dict(stop=101), "stop must be below the current price"),           # buy: stop above price
    (dict(tp=99), "target must be above the current price"),
    (dict(side="sell", stop=95, tp=90), "stop must be above the current price"),
    (dict(order_type="limit", entry=98, stop=99), "stop must be below entry for a buy"),
    (dict(order_type="limit"), "entry is required"),
    (dict(side="up"), "side must be"),
    (dict(market="margin"), "market must be"),
    (dict(risk_usd=0), "risk_usd must be a positive number"),
    (dict(stop="x"), "stop must be a number"),
])
def test_bad_orders_are_400(bn, clock, client, kw, msg):
    bn.price[("spot", "AAAUSDT")] = 100.0
    r = order(client, **kw)
    assert r.status_code == 400 and msg in r.get_json()["error"]
    assert _db.paper_trades_query() == []


def test_limit_on_wrong_side_needs_stop_beyond_current_price(bn, clock, client):
    # buy limit above price fills now; its stop must still be below the CURRENT price
    bn.price[("spot", "AAAUSDT")] = 100.0
    r = order(client, order_type="limit", entry=105, stop=101, tp=120)
    assert r.status_code == 400 and "below the current price" in r.get_json()["error"]


def test_no_price_is_502(bn, clock, client):
    r = order(client, symbol="ZZZ")
    assert r.status_code == 502 and "no spot price" in r.get_json()["error"]


def test_preview_and_risk_gate_warnings(bn, clock, client):
    for s in ("BTCUSDT", "ETHUSDT", "ZECUSDT"):
        bn.price[("spot", s)] = 100.0
    assert order(client, symbol="BTC").status_code == 201
    assert order(client, symbol="ETH", stop=97, tp=115).status_code == 201
    r = client.post("/api/paper/preview", json=dict(symbol="ZEC", side="buy", stop=98, tp=110, risk_usd=20))
    d = r.get_json()
    assert r.status_code == 200 and d["fills_now"] and d["stop_pct"] == pytest.approx(2.0)
    assert d["leverage"] == 10 and d["position_usd"] == 1000
    gate = d["gate_warnings"]
    assert "3 open positions or orders (max 2)" in gate
    assert any(w.startswith("open risk $") for w in gate)               # 20 + 20 + 20 > 40
    assert "ZEC risk $20.00 (max $10)" in gate
    z = client.post("/api/paper/preview", json=dict(symbol="ZEC", side="buy", stop=97, tp=110, risk_usd=10)).get_json()
    assert not any(w.startswith("ZEC risk") for w in z["gate_warnings"])     # exactly $10 is allowed
    assert not any("BTC / ETH / SOL" in w for w in gate)                # ZEC is not a major
    assert d["warnings"] == d["size_warnings"] + gate and d["rules_ok"] is False
    assert len(_db.paper_trades_query()) == 2                           # preview saves nothing
    # a third major
    bn.price[("spot", "SOLUSDT")] = 100.0
    g = client.post("/api/paper/preview", json=dict(symbol="SOL", side="buy", stop=96, tp=112, risk_usd=10)).get_json()
    assert "more than one of BTC / ETH / SOL open (BTC, ETH, SOL)" in g["gate_warnings"]


def test_preview_errors_are_400(bn, clock, client):
    bn.price[("spot", "AAAUSDT")] = 100.0
    r = client.post("/api/paper/preview", json=dict(symbol="AAA", side="buy", order_type="limit",
                                                    entry=99, stop=99, tp=110, risk_usd=20))
    assert r.status_code == 400 and "stop must be below entry" in r.get_json()["error"]


def test_circuit_breakers_use_this_runs_results(bn, clock, client):
    bn.price[("spot", "AAAUSDT")] = 100.0
    for i in range(3):                                   # three losers closed today
        t = order(client).get_json()["trade"]
        t.update(status="closed", closed_ms=T0 + i, pnl_usd=-15.0, r_multiple=-0.75, exit_reason="sl")
        _db.paper_trade_save(t)
    g = client.post("/api/paper/preview", json=dict(symbol="AAA", side="buy", stop=96, tp=112, risk_usd=5)).get_json()["gate_warnings"]
    assert "daily circuit breaker: $-45.00 today (limit −$40)" in g
    assert "circuit breaker: 3 losses in a row" in g
    assert not any("weekly" in w for w in g)
    client.post("/api/paper/reset")                      # a new run starts clean
    g = client.post("/api/paper/preview", json=dict(symbol="AAA", side="buy", stop=96, tp=112, risk_usd=5)).get_json()["gate_warnings"]
    assert not any("circuit" in w for w in g)


# ── tracking job ───────────────────────────────────────────────────────────────

def test_job_fills_limit_then_closes_at_tp_with_paginated_klines(bn, clock, tg, client):
    bn.price[("spot", "AAAUSDT")] = 100.0
    t = order(client, order_type="limit", entry=98, stop=94, tp=110).get_json()["trade"]
    assert t["status"] == "pending"
    # 2,500 quiet minutes (server down), the limit fill, then the target
    bn.flat("spot", "AAAUSDT", M0 + MIN, 2500, 100.0)
    fill_t = M0 + 2501 * MIN
    bn.m1[("spot", "AAAUSDT")].append([fill_t, 99.0, 99.5, 97.5, 98.5])
    bn.m1[("spot", "AAAUSDT")].append([fill_t + MIN, 99.0, 111.0, 98.5, 110.5])
    bn.m1[("spot", "AAAUSDT")].append([fill_t + 2 * MIN, 110.0, 110.0, 110.0, 110.0])    # still forming
    clock["now"] = fill_t + 2 * MIN + 30_000
    webapp._paper_job()
    starts = [p["startTime"] for u, p in bn.calls if p.get("interval") == "1m"]
    assert starts == [T0 + 1, M0 + 1000 * MIN + 1, M0 + 2000 * MIN + 1]  # paginated
    t = _db.paper_trade_get(t["id"])
    assert t["status"] == "closed" and t["entry"] == 98 and t["exit_reason"] == "tp" and t["exit_price"] == 110
    assert t["r_multiple"] == pytest.approx(3.0) and t["filled_ms"] == fill_t and t["closed_ms"] == fill_t + MIN
    assert t["last_ms"] == fill_t + MIN                   # the forming candle was not used
    ev = [e["type"] for e in _db.paper_events_get(t["id"])]
    assert ev == ["placed", "fill", "close"]
    assert tg[-1][0] == f"🧪 PAPER AAA LONG closed at TP: +3.0R (+${t['pnl_usd']:,.2f})" and tg[-1][1] is None
    assert tg[0][0].startswith("🧪 PAPER AAA LONG filled at $98.00")


def test_job_stop_wins_when_both_hit(bn, clock, client):
    bn.price[("spot", "AAAUSDT")] = 100.0
    t = order(client).get_json()["trade"]
    bn.m1[("spot", "AAAUSDT")] = [[M0, 100, 100, 100, 100], [M0 + MIN, 100, 113, 95, 100]]
    clock["now"] = M0 + 2 * MIN
    webapp._paper_job()
    t = _db.paper_trade_get(t["id"])
    assert t["exit_reason"] == "sl" and t["r_multiple"] == pytest.approx(-1.0) and t["ambiguous"] is True


def test_job_one_symbol_failing_does_not_stop_others(bn, clock, client, capsys):
    for s in ("AAAUSDT", "BBBUSDT"):
        bn.price[("spot", s)] = 100.0
        order(client, symbol=s)
    bn.fail.add("AAAUSDT")
    bn.m1[("spot", "BBBUSDT")] = [[M0 + MIN, 100, 112.5, 99, 112]]
    clock["now"] = M0 + 3 * MIN
    webapp._paper_job()
    by = {t["symbol"]: t for t in _db.paper_trades_query()}
    assert by["AAAUSDT"]["status"] == "open" and by["BBBUSDT"]["status"] == "closed"
    assert "spot AAAUSDT update failed" in capsys.readouterr().out


def test_job_expires_limit(bn, clock, client):
    _db.paper_config_set("limit_expiry_hours", 1)
    bn.price[("spot", "AAAUSDT")] = 100.0
    t = order(client, order_type="limit", entry=90, stop=86, tp=110).get_json()["trade"]
    bn.flat("spot", "AAAUSDT", M0 + MIN, 70, 100.0)
    clock["now"] = M0 + 80 * MIN
    webapp._paper_job()
    t = _db.paper_trade_get(t["id"])
    assert t["status"] == "expired"
    assert [e["type"] for e in _db.paper_events_get(t["id"])] == ["placed", "expire"]


def test_telegram_off(bn, clock, tg, client):
    client.post("/api/paper/config", json={"telegram": False})
    bn.price[("spot", "AAAUSDT")] = 100.0
    order(client)
    assert tg == []


# ── close / cancel / edit ──────────────────────────────────────────────────────

def test_manual_close_replays_candles_first(bn, clock, tg, client):
    bn.price[("spot", "AAAUSDT")] = 100.0
    a = order(client).get_json()["trade"]
    bn.price[("spot", "AAAUSDT")] = 102.0
    clock["now"] = M0 + 5 * MIN
    r = client.post(f"/api/paper/trades/{a['id']}/close")
    t = r.get_json()["trade"]
    assert r.status_code == 200 and t["exit_reason"] == "manual" and t["exit_price"] == 102.0
    assert t["r_multiple"] == pytest.approx(0.5)
    assert tg[-1][0].startswith("🧪 PAPER AAA LONG closed at manual close: +0.5R")
    # a trade whose stop was already hit is closed by the replay, not at the ticker
    b = order(client).get_json()["trade"]
    bn.m1[("spot", "AAAUSDT")] = [[M0 + 6 * MIN, 101, 101, 95, 96]]
    clock["now"] = M0 + 8 * MIN
    r = client.post(f"/api/paper/trades/{b['id']}/close")
    assert r.status_code == 409 and "closed" in r.get_json()["error"]
    assert _db.paper_trade_get(b["id"])["exit_reason"] == "sl"


def test_cancel_pending_only(bn, clock, client):
    bn.price[("spot", "AAAUSDT")] = 100.0
    p = order(client, order_type="limit", entry=98, stop=94, tp=110).get_json()["trade"]
    o = order(client).get_json()["trade"]
    assert client.post(f"/api/paper/trades/{o['id']}/cancel").status_code == 409
    r = client.post(f"/api/paper/trades/{p['id']}/cancel")
    assert r.status_code == 200 and r.get_json()["trade"]["status"] == "cancelled"
    assert [e["type"] for e in _db.paper_events_get(p["id"])] == ["placed", "cancel"]
    assert client.post("/api/paper/trades/999/cancel").status_code == 404


def test_edit_open_keeps_initial_risk(bn, clock, client):
    bn.price[("spot", "AAAUSDT")] = 100.0
    t = order(client).get_json()["trade"]
    bn.price[("spot", "AAAUSDT")] = 105.0
    r = client.post(f"/api/paper/trades/{t['id']}/edit", json={"stop": 101, "tp": 115})
    e = r.get_json()["trade"]
    assert r.status_code == 200 and e["stop"] == 101 and e["tp"] == 115
    assert e["initial_stop"] == 96 and e["risk_per_unit"] == 4.0 and e["position_usd"] == 500
    ev = _db.paper_events_get(t["id"])[-1]
    assert ev["type"] == "edit" and ev["data"]["from"] == {"stop": 96, "tp": 112} and ev["data"]["to"] == {"stop": 101, "tp": 115}
    # moved stop is hit: R still measured against the original 4.0 risk
    bn.m1[("spot", "AAAUSDT")] = [[M0 + MIN, 104, 104, 100.5, 101]]
    clock["now"] = M0 + 3 * MIN
    webapp._paper_job()
    c = _db.paper_trade_get(t["id"])
    assert c["exit_reason"] == "sl" and c["r_multiple"] == pytest.approx(0.25)
    # validation against the current price, and closed trades refuse
    assert client.post(f"/api/paper/trades/{t['id']}/edit", json={"stop": 99}).status_code == 409
    t2 = order(client).get_json()["trade"]
    r = client.post(f"/api/paper/trades/{t2['id']}/edit", json={"stop": 106})
    assert r.status_code == 400 and "below the current price" in r.get_json()["error"]
    assert client.post(f"/api/paper/trades/{t2['id']}/edit", json={}).status_code == 400


def test_edit_pending_resizes(bn, clock, client):
    bn.price[("spot", "AAAUSDT")] = 100.0
    t = order(client, order_type="limit", entry=98, stop=94, tp=120).get_json()["trade"]
    assert t["position_usd"] == 400                                     # 20 / 4.08 % → 4x
    e = client.post(f"/api/paper/trades/{t['id']}/edit", json={"stop": 96}).get_json()["trade"]
    assert e["stop"] == 96 and e["initial_stop"] == 96 and e["position_usd"] == 900 and e["leverage"] == 9


# ── lists, stats, reset, CSV ───────────────────────────────────────────────────

def _closed(client, bn, symbol, side, r_pnl, status):
    """Store a closed trade with a given scenario status at entry."""
    bn.price[("spot", symbol)] = 100.0
    kw = dict(symbol=symbol, side=side, stop=96 if side == "buy" else 104, tp=112 if side == "buy" else 88)
    t = order(client, **kw).get_json()["trade"]
    r, pnl = r_pnl
    t.update(status="closed", closed_ms=T0 + t["id"], r_multiple=r, pnl_usd=pnl, exit_reason="tp" if r > 0 else "sl")
    t["snapshot"]["scenario_status"] = status
    _db.paper_trade_save(t)
    return t


def test_stats_groups_and_open_live(bn, clock, client):
    _closed(client, bn, "AAAUSDT", "buy", (3.0, 58.4), "ARMED")
    _closed(client, bn, "AAAUSDT", "sell", (-1.0, -20.5), "BLOCKED")
    _closed(client, bn, "BBBUSDT", "buy", (-1.0, -20.5), None)
    bn.price[("spot", "CCCUSDT")] = 100.0
    o = order(client, symbol="CCC").get_json()["trade"]
    bn.price[("spot", "CCCUSDT")] = 104.0
    d = client.get("/api/paper/stats").get_json()
    assert d["n"] == 3 and d["total_r"] == pytest.approx(1.0) and d["equity"] == pytest.approx(1017.4)
    assert set(d["by_status"]) == {"ARMED", "BLOCKED", "none"} and d["by_status"]["ARMED"]["avg_r"] == 3.0
    assert set(d["by_symbol"]) == {"AAA", "BBB"} and d["by_symbol"]["AAA"]["n"] == 2
    assert set(d["by_side"]) == {"LONG", "SHORT"}
    assert set(d["by_rules"]) <= {"followed", "broken"}
    assert d["open"][0]["id"] == o["id"] and d["open"][0]["r"] == pytest.approx(1.0)
    assert d["open_pnl_usd"] == pytest.approx(500 / 100 * 4 - (500 + 5 * 104) * 0.0005)
    assert d["run"] == 1 and d["current_run"] == 1 and d["runs"] == [1] and d["start_equity"] == 1000
    lst = client.get("/api/paper/trades?status=open").get_json()["trades"]
    assert [t["id"] for t in lst] == [o["id"]] and lst[0]["live"]["to_stop_pct"] == pytest.approx(-7.6923, abs=1e-3)
    assert client.get("/api/paper/trades?status=nope").status_code == 400


def test_reset_starts_new_run_and_keeps_trades(bn, clock, client):
    _closed(client, bn, "AAAUSDT", "buy", (3.0, 58.4), "ARMED")
    r = client.post("/api/paper/reset").get_json()
    assert r["run_id"] == 2
    assert client.get("/api/paper/stats").get_json()["n"] == 0
    assert client.get("/api/paper/stats?run=1").get_json()["n"] == 1
    assert client.get("/api/paper/stats?run=all").get_json()["run"] == "all"
    assert len(client.get("/api/paper/trades").get_json()["trades"]) == 1
    assert client.get("/api/paper/trades?run=current").get_json()["trades"] == []
    assert len(client.get("/api/paper/trades?run=1").get_json()["trades"]) == 1
    bn.price[("spot", "AAAUSDT")] = 100.0
    assert order(client).get_json()["trade"]["run_id"] == 2
    assert client.get("/api/paper/stats").get_json()["runs"] == [1, 2]


def test_csv_export(bn, clock, client):
    t = _closed(client, bn, "AAAUSDT", "buy", (3.0, 58.4), "ARMED")
    r = client.get("/api/paper/export.csv")
    assert r.status_code == 200 and r.mimetype == "text/csv"
    assert 'filename="paper-run-1.csv"' in r.headers["Content-Disposition"]
    rows = list(csv.DictReader(io.StringIO(r.get_data(as_text=True))))
    assert len(rows) == 1 and rows[0]["id"] == str(t["id"]) and rows[0]["scenario_status"] == "ARMED"
    assert rows[0]["r_multiple"] == "3.0" and rows[0]["symbol"] == "AAAUSDT" and rows[0]["closed"]


def test_scheduler_job():
    job = webapp._signal_scheduler.get_job("paper")
    assert job is not None and "second='5'" in str(job.trigger)
