"""Check the GitHub secrets before spending time on a Mac. Never prints a secret.
    python3 check_secrets.py                 test everything (needs: pip install pyjwt cryptography)
    python3 check_secrets.py --write-key F   write the .p8 key to F with its line breaks repaired"""
import json, os, re, sys, time, urllib.error, urllib.request

env = lambda k: os.environ.get(k, "").strip()


def key_text() -> str:
    """The .p8 text; pasting on a phone can lose or change its line breaks."""
    raw = os.environ.get("ASC_PRIVATE_KEY", "")
    m = re.search(r"-----BEGIN PRIVATE KEY-----(.*?)-----END PRIVATE KEY-----", raw.replace("\\n", "\n"), re.S)
    if not m:
        return ""
    b = re.sub(r"\s+", "", m.group(1))
    return "-----BEGIN PRIVATE KEY-----\n" + "\n".join(b[i:i + 64] for i in range(0, len(b), 64)) + "\n-----END PRIVATE KEY-----\n"


if sys.argv[1:2] == ["--write-key"]:
    with os.fdopen(os.open(sys.argv[2], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(key_text())
    sys.exit(0)

bad = []
def ok(m): print("OK   ", m)
def fail(m):
    bad.append(m)
    print("::error::" + m)


def call(url, headers=None, data=None):
    req = urllib.request.Request(url, headers={"User-Agent": "infinity-build", **(headers or {})}, data=data)
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return 0, type(e).__name__.encode()


for k in ("ASC_KEY_ID", "ASC_ISSUER_ID", "ASC_PRIVATE_KEY", "APPLE_TEAM_ID", "INFINITY_URL", "IOS_UPLOAD_TOKEN"):
    if not env(k):
        fail(f"{k} is missing")
if env("ASC_KEY_ID") and not re.fullmatch(r"[A-Z0-9]{10}", env("ASC_KEY_ID")):
    fail("ASC_KEY_ID should be 10 capital letters and digits")
if env("ASC_ISSUER_ID") and not re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", env("ASC_ISSUER_ID"), re.I):
    fail("ASC_ISSUER_ID should look like 12345678-1234-1234-1234-123456789012")
if env("APPLE_TEAM_ID") and not re.fullmatch(r"[A-Z0-9]{10}", env("APPLE_TEAM_ID")):
    fail("APPLE_TEAM_ID should be 10 capital letters and digits")
same = bool(env("ASC_KEY_ID")) and env("ASC_KEY_ID") == env("APPLE_TEAM_ID")   # which one is wrong? Apple decides below

key = None
if env("ASC_PRIVATE_KEY"):
    if not key_text():
        fail("ASC_PRIVATE_KEY has no BEGIN/END PRIVATE KEY lines; paste the whole .p8 text")
    else:
        from cryptography.hazmat.primitives.serialization import load_pem_private_key
        try:
            key = load_pem_private_key(key_text().encode(), None)
            ok("ASC_PRIVATE_KEY is a complete key")
        except Exception:
            fail("ASC_PRIVATE_KEY is damaged or cut short; copy the whole .p8 text again")

if key and not bad:
    import jwt
    now = int(time.time())
    tok = jwt.encode({"iss": env("ASC_ISSUER_ID"), "iat": now, "exp": now + 600, "aud": "appstoreconnect-v1"},
                     key, algorithm="ES256", headers={"kid": env("ASC_KEY_ID")})
    auth = {"Authorization": "Bearer " + tok}
    st, body = call("https://api.appstoreconnect.apple.com/v1/devices?limit=200", auth)
    if same and st in (200, 403):
        fail("ASC_KEY_ID is right, but APPLE_TEAM_ID holds the same value; APPLE_TEAM_ID must be the Team ID")
    elif same and st == 401:
        fail("ASC_KEY_ID and APPLE_TEAM_ID hold the same value and Apple doesn't know it as a Key ID; ASC_KEY_ID must be the Key ID")
    elif st == 401:
        fail("Apple refused the key (401): ASC_KEY_ID, ASC_ISSUER_ID and ASC_PRIVATE_KEY don't belong together, or the key was revoked")
    elif st != 200:
        fail(f"Apple answered {st} for the device list: the key may lack the Admin role, or an Apple agreement is waiting for you")
    else:
        kinds = {}
        for d in json.loads(body)["data"]:
            a = d["attributes"]
            if a.get("status") == "ENABLED":
                kinds[a.get("deviceClass", "?")] = kinds.get(a.get("deviceClass", "?"), 0) + 1
        ok("Apple accepts the key")
        if kinds.get("IPHONE") or kinds.get("IPAD"):
            ok("registered devices: " + ", ".join(f"{v} {k}" for k, v in sorted(kinds.items())))
        else:
            fail("No iPhone or iPad is registered in the Apple developer account")
        st, _ = call("https://api.appstoreconnect.apple.com/v1/users?limit=1", auth)
        if st == 403:
            fail("The API key is not an Admin key; create one with the Admin role")

if env("INFINITY_URL") and env("IOS_UPLOAD_TOKEN"):
    url = env("INFINITY_URL").rstrip("/")
    if not url.startswith("https://"):
        fail("INFINITY_URL must start with https://")
    else:   # junk instead of an app: 400 = token accepted, nothing stored
        st, _ = call(url + "/ios/upload", {"X-Upload-Token": env("IOS_UPLOAD_TOKEN"), "Content-Type": "application/octet-stream"}, b"check")
        if st == 400: ok("the dashboard accepts the upload token")
        elif st == 401: fail("The dashboard refused IOS_UPLOAD_TOKEN: it differs from the one in the server's .env, or the app wasn't restarted")
        else: fail(f"The dashboard answered {st} at /ios/upload; check INFINITY_URL")
sys.exit(1 if bad else 0)
