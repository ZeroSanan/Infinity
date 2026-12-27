"""Break of structure messages. Run: python3 -m pytest tests/test_bos_alerts.py -q"""
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from tests.test_pam_api import webapp  # noqa: E402

H = 3_600_000


@pytest.fixture
def job(monkeypatch, tmp_path):
    """Two breaks just closed on BTC (4H up, Daily down), one CHoCH and one old BOS."""
    monkeypatch.setattr(webapp._db, "DB_PATH", str(tmp_path / "t.db"))
    webapp._db.init_db()
    now = int(time.time() * 1000)
    st = {"sent": [], "ok": True, "now": now, "enabled": True, "fail": set(), "alerts": [], "events": [
        dict(t=now - 4 * H - 60_000, type="BOS_UP", level=70900.0, tf="4H"),
        dict(t=now - 24 * H - 60_000, type="BOS_DN", level=69000.0, tf="1D"),
        dict(t=now - 4 * H - 60_000, type="CHOCH_UP", level=1.0, tf="4H"),
        dict(t=now - 40 * H, type="BOS_UP", level=2.0, tf="4H")]}

    def chart(symbol, market="spot"):
        if symbol in st["fail"]:
            raise RuntimeError("boom")
        ev = st["events"] if symbol in ("BTCUSDT", "LINKUSDT") else []
        t = now - 4 * H - 60_000
        return {"status": "ok", "chart": {"candles": [[t, 1, 1, 1, 71240.0]], "events": ev, "daily_state": "BEAR"}}

    monkeypatch.setattr(webapp, "_pam_chart", chart)
    monkeypatch.setattr(webapp, "send_telegram_message", lambda m, **k: st["ok"] and (st["sent"].append(m) or True))
    monkeypatch.setattr(webapp._db, "signal_config_get_all", lambda: {"telegram_enabled": st["enabled"]})
    monkeypatch.setattr(webapp._db, "price_alerts_active_keys", lambda: st["alerts"])
    monkeypatch.delenv("BOS_ALERT_TIMEFRAMES", raising=False)
    return st


def test_one_message_per_break(job):
    webapp._bos_job()
    webapp._bos_job()
    assert len(job["sent"]) == 2                         # no CHoCH, nothing old, no repeats
    h4, d1 = job["sent"]
    assert "BTC: 4H break of structure up" in h4 and "$71,240" in h4 and "above $70,900" in h4
    assert "against this break" in h4 and "Not an entry" in h4
    assert "BTC: Daily break of structure down" in d1 and "below $69,000" in d1


def test_failed_send_is_retried(job):
    job["ok"] = False
    webapp._bos_job()
    job["ok"] = True
    webapp._bos_job()
    assert len(job["sent"]) == 2


def test_telegram_off_records_without_sending(job):
    job["enabled"] = False
    webapp._bos_job()
    job["enabled"] = True
    webapp._bos_job()
    assert job["sent"] == []


def test_timeframe_setting(job, monkeypatch):
    monkeypatch.setenv("BOS_ALERT_TIMEFRAMES", "off")
    webapp._bos_job()
    assert job["sent"] == []
    monkeypatch.setenv("BOS_ALERT_TIMEFRAMES", "1d")
    webapp._bos_job()
    assert len(job["sent"]) == 1 and "Daily" in job["sent"][0]


def test_alert_coins_included_and_isolated(job):
    job["alerts"], job["fail"] = [("LINK", "spot")], {"BTCUSDT"}
    webapp._bos_job()
    assert len(job["sent"]) == 2 and all("LINK" in m for m in job["sent"])


def test_scheduled_after_each_4h_close():
    assert "hour='*/4'" in str(webapp._signal_scheduler.get_job("bos_alerts").trigger)
