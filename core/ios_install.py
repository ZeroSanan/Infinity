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
import os
import plistlib
import re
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
