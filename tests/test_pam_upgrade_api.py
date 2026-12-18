"""App wiring of the PAM upgrade: /api/pam/<symbol>/ltf, the 15m job, Telegram text,
the pam_signals migration. Binance and Telegram are mocked. Run:
    python3 -m pytest tests/test_pam_upgrade_api.py -q
"""
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from tests.test_pam_api import _db, binance, client, webapp  # noqa: E402,F401


def _x(**kw):
    t = (datetime.now(timezone.utc) - timedelta(minutes=20)).replace(second=0, microsecond=0)
    x = {"status": "CONFIRMED", "tap_time": (t - timedelta(hours=1)).isoformat(), "shift_time": t.isoformat(),
         "shift_level": 90500.0, "entry": 90000.0, "order": "limit", "stop": 88200.0, "stop_widened": True,
         "tp": 97000.0, "tp_source": "daily swing high", "stop_pct": 2.0, "R": 3.9, "viable": True,
         "reason": "", "note": ""}
    x.update(kw)
    return x


@pytest.fixture
def ltfjob(monkeypatch):
    with _db._conn() as c:
        c.execute("DELETE FROM pam_signals")
    _db.signal_config_set("telegram_enabled", True)
    st = {"ltf": {}, "sent": [], "ok": True}

    def fake(symbol, market="spot"):
        return {"status": "ok", "ltf": st["ltf"].get(symbol, {"bull": None, "bear": None})}

    def send(text, parse_mode="Markdown"):
        st["sent"].append(text)
        return st["ok"]

    monkeypatch.setattr(webapp, "_pam_ltf", fake)
    monkeypatch.setattr(webapp, "send_telegram_message", send)
    yield st


def test_ltf_job_sends_once_and_records(ltfjob):
    ltfjob["ltf"]["BTCUSDT"] = {"bull": _x(), "bear": None}
    webapp._pam_ltf_job()
    webapp._pam_ltf_job()
    assert len(ltfjob["sent"]) == 1
    rows = _db.pam_signals_recent()
    assert len(rows) == 1 and rows[0]["setup"] == "ltf" and rows[0]["order_type"] == "limit"
    assert rows[0]["side"] == "LONG" and rows[0]["r"] == 3.9


def test_ltf_job_ignores_unconfirmed_and_stale(ltfjob):
    old = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    ltfjob["ltf"]["BTCUSDT"] = {"bull": _x(status="WAITING_SHIFT"), "bear": _x(shift_time=old, entry=1, stop=2, tp=0.5)}
    webapp._pam_ltf_job()
    assert ltfjob["sent"] == [] and _db.pam_signals_recent() == []


def test_ltf_job_failed_send_retried(ltfjob):
    ltfjob["ltf"]["ETHUSDT"] = {"bull": None, "bear": _x(entry=3000, stop=3060, tp=2700, stop_pct=2.0)}
    ltfjob["ok"] = False
    webapp._pam_ltf_job()
    assert _db.pam_signals_recent() == []
    ltfjob["ok"] = True
    webapp._pam_ltf_job()
    assert len(_db.pam_signals_recent()) == 1


def test_ltf_job_scheduled_after_each_15m_close():
    j = webapp._signal_scheduler.get_job("pam_ltf")
    fields = {f.name: str(f) for f in j.trigger.fields}
    assert fields["minute"] == "1,16,31,46"


def test_ltf_message():
    text = webapp._format_pam_ltf("BTCUSDT", "LONG", _x())
    for part in ("15m CONFIRMATION", "BTC LONG", "Entry: $90,000", "limit", "Stop: $88,200", "−2.00%",
                 "2% minimum", "TP: $97,000", "R: 3.9", "Step 4", "Step 7"):
        assert part in text, part
    assert "_" not in text
    short = webapp._format_pam_ltf("SOLUSDT", "SHORT", _x(entry=150.0, stop=153.0, tp=135.0, order="market",
                                                          stop_widened=False))
    assert "SOL SHORT" in short and "+2.00%" in short and "(market)" in short


def test_4h_message_names_setup_and_limit():
    from tests.test_pam_api import _sig
    t = webapp._format_pam_signal("BTCUSDT", _sig(setup="sweep", order="limit"))
    assert "Liquidity sweep reversal" in t and "limit" in t
    t = webapp._format_pam_signal("BTCUSDT", _sig())
    assert "Pullback trigger" in t


def test_ltf_route_skips_15m_when_not_at_area(binance, client, monkeypatch):
    from core import price_action as pam
    monkeypatch.setattr(pam, "scenarios", lambda df, cfg=None, levels=(), setups=None: {
        "bull": {"status": "WAITING", "area": None, "daily_state": "BULL"},
        "bear": {"status": "BLOCKED", "area": None, "daily_state": "BULL"}, "lead": "bull"})
    d = client.get("/api/pam/BTC/ltf").get_json()
    assert d["status"] == "ok" and d["ltf"] == {"bull": None, "bear": None}
    assert all(c[1].get("interval") == "4h" for c in binance["calls"])


def test_ltf_route_fetches_15m_when_armed(binance, client, monkeypatch):
    from core import price_action as pam
    webapp._ltf_cache.clear()
    sc = {"bull": {"status": "ARMED", "area": {"lo": 1, "hi": 2, "source": "4H demand (fresh)"},
                   "daily_state": "BULL"},
          "bear": {"status": "BLOCKED", "area": None, "daily_state": "BULL"}, "lead": "bull"}
    monkeypatch.setattr(pam, "scenarios", lambda df, cfg=None, levels=(), setups=None: sc)
    import requests
    from tests.test_pam_api import Resp
    m15, rows4 = 15 * 60 * 1000, binance["rows"]
    last = (int(time.time() * 1000) // m15 - 1) * m15          # newest CLOSED 15m candle
    rows15 = [[last - (199 - i) * m15, *r[1:6], last - (199 - i) * m15 + m15 - 1, *r[7:]] for i, r in enumerate(rows4[-200:])]
    real_get = requests.get

    def get(url, params=None, timeout=None):
        if (params or {}).get("interval") == "15m":
            binance["calls"].append((url, dict(params), timeout))
            return Resp(rows15)
        return real_get(url, params=params, timeout=timeout)
    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(pam, "ltf_confirm", lambda df4, df15, cfg=None, levels=(), sc=None: {
        "bull": _x(status="WAITING_SHIFT"), "bear": {"status": "OFF"}})
    d = client.get("/api/pam/BTC/ltf").get_json()
    assert d["ltf"]["bull"]["status"] == "WAITING_SHIFT" and d["ltf"]["bear"] is None
    assert any(c[1].get("interval") == "15m" for c in binance["calls"])
    n = len(binance["calls"])
    client.get("/api/pam/BTC/ltf")                        # 15m candles cached
    assert not any(c[1].get("interval") == "15m" for c in binance["calls"][n:])
    webapp._ltf_cache.clear()


def test_migration_adds_columns_to_old_table(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("""CREATE TABLE pam_signals (symbol TEXT NOT NULL, bar_time TEXT NOT NULL, side TEXT NOT NULL,
        grade TEXT NOT NULL, score REAL, entry REAL NOT NULL, stop REAL NOT NULL, tp REAL NOT NULL,
        stop_pct REAL NOT NULL, r REAL NOT NULL, tp_source TEXT, sent_at INTEGER NOT NULL,
        sent INTEGER NOT NULL DEFAULT 1, PRIMARY KEY (symbol, bar_time, side))""")
    con.execute("INSERT INTO pam_signals VALUES ('BTCUSDT','t','LONG','A',70,1,0.9,1.5,2,3,'x',1,1)")
    con.commit(); con.close()
    monkeypatch.setattr(_db, "DB_PATH", str(path))
    monkeypatch.setattr(_db, "DATA_DIR", str(tmp_path))
    _db.init_db()
    _db.init_db()                                          # idempotent
    rows = _db.pam_signals_recent()
    assert rows[0]["setup"] == "pullback" and rows[0]["order_type"] == "market"
