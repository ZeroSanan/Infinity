"""
Direct install of the iPhone / iPad app (ios/)
==============================================
GitHub builds and signs the app, then uploads the .ipa here. The /ios page
(behind the dashboard login) hands Safari an install link.

iOS downloads the app with its own process, which has no login cookie, so the
link carries a signed token that stops working after LINK_MAX_AGE. The .ipa is
never public: its signing profile lists the owner's device ids.
"""
from __future__ import annotations

import io
import json
import os
import plistlib
import re
import uuid
import zipfile
from typing import Optional

from core import db as _db

BUNDLE_ID = "com.zerosanan.infinity"
MAX_BYTES = 60 * 1024 * 1024
MAX_PLIST = 1024 * 1024
LINK_MAX_AGE = 3600


def ipa_path() -> str:
    return os.path.join(os.path.dirname(_db.DB_PATH), "ios", "Infinity.ipa")


def read_info(source) -> dict:
    """{version, build} of an .ipa (path or bytes). ValueError if it isn't this app."""
    try:
        with zipfile.ZipFile(io.BytesIO(source) if isinstance(source, bytes) else source) as z:
            names = [n for n in z.namelist() if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", n)]
            if len(names) != 1 or z.getinfo(names[0]).file_size > MAX_PLIST:
                raise ValueError("not an iOS app")
            info = plistlib.loads(z.read(names[0]))
    except (zipfile.BadZipFile, plistlib.InvalidFileException, KeyError) as exc:
        raise ValueError("not an iOS app") from exc
    if info.get("CFBundleIdentifier") != BUNDLE_ID:
        raise ValueError("a different app")
    return {"version": str(info.get("CFBundleShortVersionString", "1.0")), "build": str(info.get("CFBundleVersion", "1"))}


def save(data: bytes) -> dict:
    info = read_info(data)
    path = ipa_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)
    return info


def current() -> Optional[dict]:
    """{version, build, uploaded_at} of the stored app, or None."""
    path = ipa_path()
    try:
        return {**read_info(path), "uploaded_at": os.path.getmtime(path)}
    except (OSError, ValueError):
        return None


def manifest(ipa_url: str, info: dict) -> bytes:
    return plistlib.dumps({"items": [{
        "assets": [{"kind": "software-package", "url": ipa_url}],
        "metadata": {"bundle-identifier": BUNDLE_ID, "bundle-version": info["version"],
                     "kind": "software", "title": "Infinity"},
    }]})


# ── Device ids ────────────────────────────────────────────────────────────────
# Apple only installs an Ad Hoc app on registered devices, and iOS shows the device
# id (UDID) nowhere. A "Profile Service" profile makes the device send its own id
# here once; nothing stays installed on it.

MAX_DEVICES = 20
MAX_REPLY = 64 * 1024


def udid_profile(reply_url: str) -> bytes:
    return plistlib.dumps({
        "PayloadContent": {"URL": reply_url, "DeviceAttributes": ["UDID", "PRODUCT"]},
        "PayloadOrganization": "Infinity",
        "PayloadDisplayName": "Infinity device ID",
        "PayloadDescription": "Sends this device's ID to your own dashboard, once. Nothing is installed.",
        "PayloadVersion": 1,
        "PayloadUUID": str(uuid.uuid4()).upper(),
        "PayloadIdentifier": BUNDLE_ID + ".device-id",
        "PayloadType": "Profile Service",
    })


def parse_device(body: bytes) -> dict:
    """{udid, product} from the device's reply: a plist wrapped in a signature."""
    a, b = body.find(b"<?xml"), body.find(b"</plist>")
    if a < 0 or b < a:
        raise ValueError("no device data")
    try:
        d = plistlib.loads(body[a:b + len(b"</plist>")])
    except Exception as exc:                     # plistlib raises several parser errors
        raise ValueError("unreadable device data") from exc
    udid = str(d.get("UDID", "")) if isinstance(d, dict) else ""
    if not re.fullmatch(r"[0-9A-Fa-f]{40}|[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}", udid):
        raise ValueError("no device id")
    return {"udid": udid, "product": re.sub(r"[^A-Za-z0-9, ]", "", str(d.get("PRODUCT", "")))[:40]}


def _devices_path() -> str:
    return os.path.join(os.path.dirname(ipa_path()), "devices.json")


def devices() -> list:
    try:
        with open(_devices_path()) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def add_device(dev: dict) -> None:
    rows = [dev] + [d for d in devices() if d["udid"] != dev["udid"]]
    os.makedirs(os.path.dirname(_devices_path()), exist_ok=True)
    tmp = _devices_path() + ".tmp"
    with open(tmp, "w") as f:
        json.dump(rows[:MAX_DEVICES], f)
    os.replace(tmp, _devices_path())
