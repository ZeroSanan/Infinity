"""Dashboard sign-in page and session cookie. Run: python3 -m pytest tests/test_login.py -q"""
import os
import sys

import pytest
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from tests.test_pam_api import webapp  # noqa: E402

PW = "correct horse battery"


@pytest.fixture
def c(monkeypatch):
    monkeypatch.setattr(webapp, "AUTH_ON", True)
    monkeypatch.setattr(webapp, "_AUTH_USER", "sanan")
    monkeypatch.setattr(webapp, "_AUTH_HASH", generate_password_hash(PW))
    webapp._login_fail.clear()
    webapp.app.config["TESTING"] = True
    with webapp.app.test_client() as cl:
        yield cl


def test_pages_redirect_and_api_401(c):
    r = c.get("/")
    assert r.status_code == 302 and r.headers["Location"].startswith("/login")
    r = c.get("/api/price-alerts")
    assert r.status_code == 401 and r.headers["X-Login-Required"] == "1"


def test_public_paths(c):
    assert c.get("/login").status_code == 200
    assert c.get("/manifest.webmanifest").status_code == 200
    assert c.get("/static/icons/icon-192.png").status_code == 200


def test_login_flow_and_remember(c):
    r = c.post("/login", data={"username": "sanan", "password": PW, "next": "/?tab=paper", "remember": "on"})
    assert r.status_code == 302 and r.headers["Location"] == "/?tab=paper"
    ck = r.headers.get("Set-Cookie", "")
    assert "infinity_session=" in ck and "HttpOnly" in ck and "Expires=" in ck     # kept for 90 days
    assert c.get("/api/price-alerts").status_code == 200
    assert c.get("/").status_code == 200
    c.get("/logout")
    assert c.get("/api/price-alerts").status_code == 401


def test_wrong_password_and_lockout(c):
    for _ in range(5):
        r = c.post("/login", data={"username": "sanan", "password": "nope"})
        assert r.status_code == 401 and b"Wrong username or password" in r.data
    r = c.post("/login", data={"username": "sanan", "password": PW})
    assert r.status_code == 401 and b"Too many attempts" in r.data


def test_open_redirect_blocked(c):
    r = c.post("/login", data={"username": "sanan", "password": PW, "next": "//evil.example"})
    assert r.headers["Location"] == "/"


def test_auth_off_is_open(monkeypatch):
    monkeypatch.setattr(webapp, "AUTH_ON", False)
    with webapp.app.test_client() as cl:
        assert cl.get("/api/price-alerts").status_code == 200
        assert cl.get("/login").status_code == 302
