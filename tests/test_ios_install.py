"""iPhone app upload + install links. Run: python3 -m pytest tests/test_ios_install.py -q"""
import html
import io
import os
import plistlib
import re
import sys
import zipfile
from urllib.parse import unquote, urlparse

import pytest
from werkzeug.security import generate_password_hash

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from core import ios_install  # noqa: E402
from tests.test_pam_api import webapp  # noqa: E402

TOKEN = "t" * 32
PW = "correct horse battery"


def ipa(bundle=ios_install.BUNDLE_ID):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("Payload/Infinity.app/Info.plist", plistlib.dumps(
            {"CFBundleIdentifier": bundle, "CFBundleShortVersionString": "1.0", "CFBundleVersion": "7"}))
        z.writestr("Payload/Infinity.app/PlugIns/W.appex/Info.plist", b"x")
    return b.getvalue()


@pytest.fixture
def c(monkeypatch, tmp_path):
    monkeypatch.setattr(webapp, "AUTH_ON", True)
    monkeypatch.setattr(webapp, "_AUTH_USER", "sanan")
    monkeypatch.setattr(webapp, "_AUTH_HASH", generate_password_hash(PW))
    monkeypatch.setattr(ios_install, "ipa_path", lambda: str(tmp_path / "ios" / "Infinity.ipa"))
    monkeypatch.setenv("IOS_UPLOAD_TOKEN", TOKEN)
    webapp._login_fail.clear()
    with webapp.app.test_client() as cl:
        yield cl


def up(c, data=None, token=TOKEN):
    return c.post("/ios/upload", data=ipa() if data is None else data, headers={"X-Upload-Token": token})


def test_upload_needs_token(c, monkeypatch):
    assert up(c, token="").status_code == 401
    assert up(c, token="x" * 32).status_code == 401
    monkeypatch.setenv("IOS_UPLOAD_TOKEN", "")
    assert up(c, token="").status_code == 401


def test_upload_rejects_other_files(c):
    assert up(c, b"not a zip").status_code == 400
    assert up(c, ipa("com.someone.else")).status_code == 400
    assert ios_install.current() is None


def test_page_needs_login(c):
    assert c.get("/ios").status_code == 302


def test_install_flow(c, monkeypatch):
    assert up(c).get_json() == {"ok": True, "version": "1.0", "build": "7"}
    c.post("/login", data={"username": "sanan", "password": PW})
    page = c.get("/ios").get_data(as_text=True)
    link = html.unescape(re.search(r'href="(itms-services:[^"]+)"', page).group(1))
    c.get("/logout")                                    # iOS downloads without the cookie
    murl = unquote(link.split("url=")[1])
    assert murl.startswith("https://")
    r = c.get(urlparse(murl).path)
    item = plistlib.loads(r.data)["items"][0]
    assert item["metadata"]["bundle-identifier"] == ios_install.BUNDLE_ID
    path = urlparse(item["assets"][0]["url"]).path
    r = c.get(path)
    assert r.status_code == 200 and ios_install.read_info(r.data)["build"] == "7"
    assert c.get(path.replace("/dl/", "/dl/x")).status_code == 404
    monkeypatch.setattr(ios_install, "LINK_MAX_AGE", -1)
    assert c.get(path).status_code == 404


def test_app_login_contract(c):
    """What ios/Shared/API.swift relies on: 302 + cookie on success, 401 on failure."""
    r = c.post("/login", data={"username": "sanan", "password": "nope", "remember": "on"})
    assert r.status_code == 401
    r = c.post("/login", data={"username": "sanan", "password": PW, "remember": "on"})
    assert r.status_code == 302 and "infinity_session=" in r.headers["Set-Cookie"]


UDID = "00008130-001A2B3C4D5E6F70"


def reply(udid=UDID):
    return b"\x30\x82signature" + plistlib.dumps({"UDID": udid, "PRODUCT": "iPhone16,1"}) + b"\x00cert"


def test_udid_flow(c, monkeypatch):
    assert c.get("/ios/udid").status_code == 302 and c.get("/ios/udid.mobileconfig").status_code == 302
    c.post("/login", data={"username": "sanan", "password": PW})
    r = c.get("/ios/udid.mobileconfig")
    assert r.mimetype == "application/x-apple-aspen-config"
    p = plistlib.loads(r.data)
    assert p["PayloadType"] == "Profile Service" and "UDID" in p["PayloadContent"]["DeviceAttributes"]
    path = urlparse(p["PayloadContent"]["URL"]).path
    c.get("/logout")                                    # iOS posts without the cookie
    assert c.post(path, data=b"junk").status_code == 400
    assert c.post(path, data=reply("<script>")).status_code == 400
    assert c.post("/ios/device/bad", data=reply()).status_code == 404
    install = webapp._ios_signer().dumps("7")           # an install link is not a device link
    assert c.post("/ios/device/" + install, data=reply()).status_code == 404
    for _ in range(2):
        r = c.post(path, data=reply())
        assert r.status_code == 301 and r.headers["Location"].endswith("/ios/udid")
    assert ios_install.devices() == [{"udid": UDID, "product": "iPhone16,1"}]
    c.post("/login", data={"username": "sanan", "password": PW})
    assert UDID in c.get("/ios/udid").get_data(as_text=True)
    monkeypatch.setattr(ios_install, "LINK_MAX_AGE", -1)
    assert c.post(path, data=reply()).status_code == 404
