"""Automatic support / resistance levels: storage, watching and PAM merging
(core/level_watcher.py + web/app.py). No network: candles and sr_levels are mocked.

Run:  python3 -m pytest tests/test_auto_levels.py -q
"""
import json
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

# Point the DB at a throwaway file BEFORE web.app opens it at import. Shared by
# every test module (web.app creates the tables once, in the first one).
from core import db as _db  # noqa: E402
if not getattr(_db, "_TEST_DIR", None):
    _db._TEST_DIR = tempfile.mkdtemp()
    _db.DATA_DIR = _db._TEST_DIR
    _db.DB_PATH = os.path.join(_db._TEST_DIR, "infinity.db")

from core import level_watcher as lw  # noqa: E402
from web import app as webapp  # noqa: E402
from tests.test_pam import synth  # noqa: E402


def L(price, score=78.0, strong=True, touches=9, role="support"):
    return {"price": price, "role": role, "score": score, "strong": strong, "touches": touches,
            "touches_1d": 3, "touches_4h": touches - 3, "last_touch": "2026-12-10T08:00:00+00:00",
            "status": "intact", "low": price * 0.997, "high": price * 1.003}


@pytest.fixture(autouse=True)
def levels_file(monkeypatch, tmp_path):
    """Every test gets its own empty Level Alerts file and auto-level memory."""
    monkeypatch.setattr(lw, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(lw, "LEVELS_PATH", str(tmp_path / "resistance_levels.json"))
    monkeypatch.setattr(webapp, "_sr_mem", {})
    return tmp_path / "resistance_levels.json"


def raw(path):
    return json.loads(path.read_text())


def watch(coin="BTC", manual=(), auto=(), enabled=True, hidden=()):
    lw.set_coin(coin, list(manual))
    lw.set_auto_enabled(coin, enabled)
    lw.update_auto(coin, list(auto))
    for h in hidden:
        lw.hide_auto(coin, h)


# ── Sticky prices ─────────────────────────────────────────────────────────────

def test_merge_keeps_stored_price_within_half_percent():
    stored = [L(100.0, score=60), L(120.0)]
    out = lw.merge_auto(stored, [L(100.4, score=85, touches=12), L(130.0)])
    by = {round(l["price"], 4): l for l in out}
    assert set(by) == {100.0, 130.0}                  # 120 had no match: dropped
    assert by[100.0]["score"] == 85 and by[100.0]["touches"] == 12   # stats updated
    assert by[100.0]["low"] == pytest.approx(100.4 * 0.997)


def test_merge_beyond_half_percent_is_a_new_level():
    out = lw.merge_auto([L(100.0)], [L(100.6)])
    assert [l["price"] for l in out] == [100.6]


def test_merge_one_stored_level_matches_only_once():
    out = lw.merge_auto([L(100.0)], [L(100.2, score=90), L(99.8, score=50)])
    assert sorted(l["price"] for l in out) == [99.8, 100.0]   # strongest takes the stored price


def test_update_auto_is_sticky_and_keeps_alert_state(levels_file):
    watch("BTC", auto=[L(100.0)])
    d = raw(levels_file)
    d["BTC"]["level_state"] = {"100": {"state": "cooling", "pending_since": None,
                                       "notified_at": "x", "direction": "support"}}
    levels_file.write_text(json.dumps(d))
    lw.update_auto("BTC", [L(100.3, score=70)])
    d = raw(levels_file)["BTC"]
    assert [l["price"] for l in d["auto"]["levels"]] == [100.0]
    assert d["auto"]["levels"][0]["score"] == 70
    assert d["level_state"]["100"]["state"] == "cooling"     # same key, state survives


def test_update_auto_unwatched_coin_returns_none(levels_file):
    assert lw.update_auto("DOGE", [L(1.0)]) is None
    assert not levels_file.exists()


# ── Hide / unhide / pin ───────────────────────────────────────────────────────

def test_hide_and_unhide(levels_file):
    watch("BTC", auto=[L(100.0), L(120.0)])
    a = lw.hide_auto("BTC", 100.2)                     # any price within 0.5 % finds it
    assert a["hidden"] == [100.0]
    assert [l["hidden"] for l in a["levels"]] == [False, True]   # sorted high → low
    assert [v for v, m in lw.watch_list(raw(levels_file)["BTC"]) if m] == [120.0]

    # The level disappears, then comes back slightly moved: it is still hidden.
    lw.update_auto("BTC", [L(120.0)])
    lw.update_auto("BTC", [L(120.0), L(100.35)])
    a = lw.get_coin("BTC")["auto"]
    assert {l["price"]: l["hidden"] for l in a["levels"]} == {120.0: False, 100.0: True}

    a = lw.unhide_auto("BTC", 100.0)
    assert a["hidden"] == [] and not any(l["hidden"] for l in a["levels"])
    with pytest.raises(LookupError):
        lw.unhide_auto("BTC", 100.0)


def test_hide_unknown_price_and_unwatched_coin():
    watch("BTC", auto=[L(100.0)])
    with pytest.raises(LookupError):
        lw.hide_auto("BTC", 150.0)
    with pytest.raises(KeyError):
        lw.hide_auto("ETH", 100.0)
    with pytest.raises(ValueError):
        lw.hide_auto("BTC", "abc")


def test_pin_copies_into_manual_and_manual_wins(levels_file):
    watch("BTC", manual=[90.0], auto=[L(100.0)])
    out = lw.pin_auto("BTC", 100.1)
    assert out["pinned"] == 100.0 and out["levels"] == [100.0, 90.0]
    cfg = raw(levels_file)["BTC"]
    assert lw.watch_list(cfg) == [(100.0, None), (90.0, None)]   # no auto duplicate
    assert out["auto"]["levels"][0]["near_manual"] is True
    lw.pin_auto("BTC", 100.0)                                      # pinning twice is a no-op
    assert raw(levels_file)["BTC"]["levels"] == [100.0, 90.0]


def test_set_coin_keeps_auto_block_and_auto_state(levels_file):
    watch("BTC", manual=[90.0], auto=[L(100.0)])
    d = raw(levels_file)
    d["BTC"]["level_state"] = {"100": {"state": "cooling"}, "90": {"state": "cooling"},
                               "80": {"state": "cooling"}}
    levels_file.write_text(json.dumps(d))
    lw.set_coin("BTC", [90.0, 95.0])
    cfg = raw(levels_file)["BTC"]
    assert [l["price"] for l in cfg["auto"]["levels"]] == [100.0]
    assert set(cfg["level_state"]) == {"100", "90"}               # stale manual key pruned


# ── Migration ─────────────────────────────────────────────────────────────────

def test_old_entries_migrate_on_read(levels_file):
    levels_file.write_text(json.dumps({
        "BTC": {"levels": [100.0], "alert_pct": 3.0, "notified": {"100": {"last_notified": "t"}}},
        "ETH": {"levels": [50.0], "alert_pct": 2.0, "level_state": {}},
        "SOL": {"levels": [], "auto": "garbage"},
    }))
    for c in ("BTC", "ETH", "SOL"):
        a = lw.get_coin(c)["auto"]
        assert a == {"enabled": True, "updated": None, "levels": [], "hidden": []}
    assert lw.get_all()["ETH"]["auto_enabled"] is True
    # A check on a migrated entry still works and persists the new block.
    r = lw.check_levels("ETH", lambda s: 60.0, notify_fn=lambda t: True)
    assert r["status"] == "ok"
    assert raw(levels_file)["ETH"]["auto"]["enabled"] is True


# ── Watching: same state machine ──────────────────────────────────────────────

class Ticks:
    def __init__(self, coin):
        self.coin, self.sent = coin, []

    def __call__(self, price):
        return lw.check_levels(self.coin, lambda s: price, notify_fn=self._send,
                               window_fn=lambda s: None)

    def _send(self, text):
        self.sent.append(text)
        return True


def test_auto_level_alert_uses_the_same_state_machine(levels_file):
    watch("BTC", auto=[L(100.0, score=78.4, touches=9), L(90.0, strong=False)])
    t = Ticks("BTC")
    t(104.0)                                    # first reading: no direction yet
    r = t(102.5)                                # in band, falling → pending
    assert r["alerts"] == [] and raw(levels_file)["BTC"]["level_state"]["100"]["state"] == "pending"
    r = t(102.0)                                # confirmed → alert
    assert r["alerts"][0]["source"] == "auto" and r["alerts"][0]["direction"] == "support"
    assert t.sent == ["🟢 BTC approaching SUPPORT (auto · score 78 · 9 touches)\n"
                      "Level: 100\nCurrent: 102 (2.00% away, falling)"]
    t(101.5)                                    # notified → cooling, no repeat
    assert len(t.sent) == 1
    assert raw(levels_file)["BTC"]["level_state"]["100"]["state"] == "cooling"
    assert "90" not in raw(levels_file)["BTC"]["level_state"]     # weak level never watched


def test_auto_break_alert_names_the_source():
    watch("BTC", auto=[L(100.0, score=61, touches=4)])
    t = Ticks("BTC")
    t(103.0); t(102.0)                          # pending (support)
    r = t(99.0)                                 # crossed before confirming → break
    assert r["alerts"][0]["event"] == "break"
    assert t.sent[-1].startswith("🟠 BTC broke through 100 (was support · auto · score 61 · 4 touches)")


@pytest.mark.parametrize("enabled,hidden", [(False, ()), (True, (100.0,))])
def test_disabled_or_hidden_auto_levels_are_not_watched(enabled, hidden):
    watch("BTC", auto=[L(100.0)], enabled=enabled, hidden=hidden)
    t = Ticks("BTC")
    for p in (104.0, 102.5, 102.0, 101.5):
        r = t(p)
    assert t.sent == [] and r["status"] == "no_levels"


def test_auto_level_near_manual_is_skipped_manual_wins():
    watch("BTC", manual=[100.0], auto=[L(100.4)])
    t = Ticks("BTC")
    t(104.0); t(102.5); r = t(102.0)
    assert len(t.sent) == 1 and r["alerts"][0]["source"] == "manual"
    assert "(auto" not in t.sent[0]
    assert r["checked"] == 1


# ── PAM merging ───────────────────────────────────────────────────────────────

def test_pam_levels_merges_manual_and_strong_auto():
    watch("BTC", manual=[100.0], auto=[L(100.2), L(120.0), L(130.0, strong=False), L(140.0)],
          hidden=[140.0])
    assert webapp._pam_levels("BTCUSDT") == (100.0, 120.0)


def test_pam_levels_ignore_the_watch_toggle():
    watch("BTC", auto=[L(120.0)], enabled=False)       # not watched, still S/R for PAM
    assert webapp._pam_levels("BTCUSDT") == (120.0,)


def test_pam_levels_unwatched_dashboard_coin_uses_memory(monkeypatch):
    webapp._sr_mem["ETH"] = {"updated": "t", "levels": [L(50.0), L(60.0, strong=False)]}
    assert webapp._pam_levels("ETHUSDT") == (50.0,)
    assert webapp._pam_levels("DOGEUSDT") == ()


# ── Refresh job ───────────────────────────────────────────────────────────────

@pytest.fixture
def frames(monkeypatch):
    """_pam_frame and sr_levels stubbed per coin."""
    df = synth(4, bars=1400).iloc[-1000:]
    state = {"short": {}, "fail": set(), "levels": {}, "calls": []}

    def fake_frame(sym, market):
        state["calls"].append((sym, market))
        if sym in state["fail"]:
            raise RuntimeError("400 Client Error: Invalid symbol")
        n = state["short"].get(sym)
        return {"df": None, "short": n} if n is not None else {"df": df, "short": None}

    def fake_sr(df4, cfg=None, sr=None):
        return state["levels"].get(state["calls"][-1][0], [L(100.0)])

    monkeypatch.setattr(webapp, "_pam_frame", fake_frame)
    monkeypatch.setattr("core.price_action.sr_levels", fake_sr)
    return state


def test_refresh_job_stores_watched_in_file_and_dashboard_in_memory(frames, levels_file, capsys):
    lw.set_coin("DOGE", [0.2])
    frames["levels"]["DOGEUSDT"] = [L(0.25)]
    frames["short"]["ZECUSDT"] = 31
    frames["fail"].add("XAUTUSDT")
    webapp._sr_refresh_job()
    out = capsys.readouterr().out
    assert sorted(c[0] for c in frames["calls"]) == sorted(
        ["BTCUSDT", "ETHUSDT", "SOLUSDT", "ZECUSDT", "XAUTUSDT", "DOGEUSDT"])
    assert all(m == "spot" for _, m in frames["calls"])
    assert [l["price"] for l in raw(levels_file)["DOGE"]["auto"]["levels"]] == [0.25]
    assert set(webapp._sr_mem) == {"BTC", "ETH", "SOL"}           # ZEC short, XAUT failed
    assert "ZEC: skipped, too little history (31 closed 4H candles)" in out
    assert "XAUT: skipped (no spot pair or fetch failed)" in out
    assert "DOGE" not in json.dumps(webapp._sr_mem)


def test_refresh_stores_plain_json(frames, levels_file):
    import numpy as np, pandas as pd
    lw.set_coin("BTC", [])
    frames["levels"]["BTCUSDT"] = [{**L(100.0), "price": np.float64(100.0),
                                    "last_touch": pd.Timestamp("2026-12-10", tz="UTC"),
                                    "strong": np.bool_(True)}]
    assert webapp._sr_refresh_coin("BTC")["status"] == "ok"
    lv = raw(levels_file)["BTC"]["auto"]["levels"][0]
    assert lv["price"] == 100.0 and lv["strong"] is True and lv["last_touch"].startswith("2026-12-10")


def test_new_listing_has_no_auto_levels(frames, levels_file):
    lw.set_coin("NEWB", [1.0])
    frames["short"]["NEWBUSDT"] = 12
    assert webapp._sr_refresh_coin("NEWB") == {"coin": "NEWB", "status": "insufficient_history",
                                               "candles": 12}
    assert raw(levels_file)["NEWB"]["auto"]["levels"] == []


def test_refresh_job_scheduled_after_each_4h_close():
    jobs = {j.id: j for j in webapp._signal_scheduler.get_jobs()}
    assert str(jobs["sr_levels"].trigger) == "cron[hour='*/4', minute='3']"
    assert str(jobs["sr_levels_boot"].trigger).startswith("date[")   # one-off run 90 s after start


# ── API ───────────────────────────────────────────────────────────────────────

@pytest.fixture
def client():
    webapp.app.config["TESTING"] = True
    return webapp.app.test_client()


def test_api_get_levels_includes_auto(client):
    watch("BTC", manual=[90.0], auto=[L(100.0), L(110.0, strong=False)])
    a = client.get("/api/levels/BTC").get_json()["auto"]
    assert a["enabled"] is True and a["updated"]
    assert [(l["price"], l["watched"], l["hidden"]) for l in a["levels"]] == [
        (110.0, False, False), (100.0, True, False)]


def test_api_get_levels_unwatched_dashboard_coin(client):
    webapp._sr_mem["SOL"] = {"updated": "t", "levels": [L(150.0)]}
    d = client.get("/api/levels/SOL").get_json()
    assert d["watched"] is False and d["auto"]["enabled"] is False
    assert [l["price"] for l in d["auto"]["levels"]] == [150.0]


def test_api_auto_toggle_creates_entry_and_seeds_from_memory(client, levels_file):
    webapp._sr_mem["SOL"] = {"updated": "2026-12-14T16:03:00Z", "levels": [L(150.0)]}
    r = client.post("/api/levels/SOL/auto", json={"enabled": True})
    assert r.status_code == 200 and r.get_json()["auto"]["enabled"] is True
    cfg = raw(levels_file)["SOL"]
    assert cfg["levels"] == [] and [l["price"] for l in cfg["auto"]["levels"]] == [150.0]
    assert "SOL" not in webapp._sr_mem
    assert client.post("/api/levels/SOL/auto", json={"enabled": "yes"}).status_code == 400
    r = client.post("/api/levels/SOL/auto", json={"enabled": False})
    assert r.get_json()["auto"]["enabled"] is False


def test_api_pin_hide_unhide(client, levels_file):
    watch("BTC", auto=[L(100.0)])
    r = client.post("/api/levels/BTC/auto/hide", json={"price": 100.1})
    assert r.status_code == 200 and r.get_json()["auto"]["hidden"] == [100.0]
    r = client.post("/api/levels/BTC/auto/unhide", json={"price": 100.0})
    assert r.get_json()["auto"]["hidden"] == []
    r = client.post("/api/levels/BTC/auto/pin", json={"price": 100.0})
    assert r.get_json()["levels"] == [100.0]
    assert client.post("/api/levels/BTC/auto/hide", json={"price": 500}).status_code == 404
    assert client.post("/api/levels/ETH/auto/pin", json={"price": 1}).status_code == 404
    assert client.post("/api/levels/BTC/auto/hide", json={}).status_code == 400
    assert client.post("/api/levels/BTC/auto/explode", json={"price": 1}).status_code == 404


def test_api_sr_route(monkeypatch, client):
    df = synth(4, bars=1400).iloc[-1000:]
    monkeypatch.setattr(webapp, "_pam_frame",
                        lambda sym, market: {"df": df, "short": None, "ts": 0, "results": {}})
    d = client.get("/api/sr/BTCUSDT?market=futures").get_json()
    assert d["status"] == "ok" and d["market"] == "futures" and isinstance(d["sr_levels"], list)
    monkeypatch.setattr(webapp, "_pam_frame",
                        lambda sym, market: {"df": None, "short": 20, "ts": 0, "results": {}})
    d = client.get("/api/sr/NEWBUSDT").get_json()
    assert d["status"] == "insufficient_history" and d["candles"] == 20
    assert client.get("/api/sr/BTC?market=margin").get_json()["status"] == "error"


def test_movers_chart_hides_hidden_levels_and_lists_manual(monkeypatch, client):
    df = synth(4, bars=1400).iloc[-1000:]
    monkeypatch.setattr(webapp, "_pam_frame",
                        lambda sym, market: {"df": df, "short": None, "ts": 0, "results": {}})
    monkeypatch.setattr("core.price_action.sr_levels",
                        lambda df4, cfg=None, sr=None: [L(100.0), L(120.0, role="resistance")])
    watch("BTC", manual=[90.0], auto=[L(100.0)], hidden=[100.0])
    d = client.get("/api/movers/pam/BTCUSDT?market=futures").get_json()
    assert d["manual_levels"] == [90.0]
    assert [l["price"] for l in d["chart"]["sr_levels"]] == [120.0]
    # the cached chart itself is untouched: unhiding brings the level back
    lw.unhide_auto("BTC", 100.0)
    d = client.get("/api/movers/pam/BTCUSDT?market=futures").get_json()
    assert sorted(l["price"] for l in d["chart"]["sr_levels"]) == [100.0, 120.0]
