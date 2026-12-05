"""Studio Connections: the one place on a studio Mac for the keys and sign-ins every hub app uses.

  Claude      anthropic_api_key          (Anthropic API key)
  Slack       slack_bot_token            (bot token, xoxb-...)
  Frame.io    frameio_client_secret, frameio_refresh_token, frameio_access_token
              + frameio_client_id in config (not a secret)
  Hub         firebase_refresh           (Google sign-in to the Studio Hub, owner account)

Secrets live in this Mac's Keychain (service "anomaly-studio-hub.connections"); nothing here is
ever written to Firestore or the repo. Apps import this module from ~/Applications/Studio Connections
(MLS Studio, Carousel Studio, anything new) and fall back to their own settings when it isn't installed.

Keys typed into the hub reach a Mac encrypted to that Mac's own key pair (RSA-OAEP + AES-256-CBC +
HMAC-SHA256, see open_sealed); Firestore only ever holds the scrambled text.

Only the Python and openssl that ship with macOS are needed.
"""
import base64
import fcntl
import hashlib
import hmac
import json
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

SERVICE = "anomaly-studio-hub.connections" + (".test" if os.environ.get("STUDIO_CONNECTIONS_DATA") else "")
DATA = os.environ.get("STUDIO_CONNECTIONS_DATA") or os.path.expanduser(
    "~/Library/Application Support/Anomaly Studio Hub/connections")
CONFIG = os.path.join(DATA, "config.json")
VERSION = "1.0"

IMS_TOKEN_URL = "https://ims-na1.adobelogin.com/ims/token/v3"
IMS_AUTHORIZE_URL = "https://ims-na1.adobelogin.com/ims/authorize/v2"
FRAMEIO_USER_SCOPE = "openid email profile offline_access additional_info.roles"
FRAMEIO_API = "https://api.frame.io/v4"
FIREBASE_WEB_KEY = "AIzaSyDqSNiF9EP_rV2rDRo1lf7IFqrKVPQ6tgw"   # the hub's public web key (in every hub page)

# What the hub may send to a Mac, and what each one is called on screen.
SECRETS = {"anthropic_api_key": "Claude API key", "slack_bot_token": "Slack bot token",
           "frameio_client_secret": "Frame.io client secret"}
PLAIN = {"frameio_client_id": "Frame.io client ID"}

# Where the apps kept these before Studio Connections (copied over once, never deleted there).
# (Keychain service, [(name there, name here)])
LEGACY = [("anomaly-studio-hub.mls-studio", [("frameio_client_secret",) * 2, ("frameio_refresh_token",) * 2,
                                             ("frameio_access_token",) * 2]),
          ("anomaly-studio-hub.carousel-studio", [("anthropic_key", "anthropic_api_key"), ("slack_token", "slack_bot_token"),
                                                  ("firebase_refresh",) * 2])]
LEGACY_MLS_CONFIG = os.path.expanduser("~/Library/Application Support/Anomaly Studio Hub/mls-studio/config.json")
LEGACY_RUNNER_CONFIG = os.path.expanduser("~/Library/Application Support/Anomaly Studio Hub/carousel-studio/config.json")


class ConnectionError_(Exception):
    pass


# ---------------------------------------------------------------- Keychain + config
def kc_get(key, service=SERVICE):
    r = subprocess.run(["security", "find-generic-password", "-s", service, "-a", key, "-w"],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else None


def kc_set(key, value, service=SERVICE):
    if not value:
        subprocess.run(["security", "delete-generic-password", "-s", service, "-a", key], capture_output=True)
        return
    subprocess.run(["security", "add-generic-password", "-U", "-s", service, "-a", key, "-w", value],
                   check=True, capture_output=True)


def _load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def config():
    return _load(CONFIG, {})


def save_config(c):
    os.makedirs(DATA, exist_ok=True)
    tmp = CONFIG + ".tmp"
    with open(tmp, "w") as f:
        json.dump(c, f, indent=1)
    os.replace(tmp, CONFIG)


def update_config(**kw):
    with lock("config"):
        c = config()
        c.update(kw)
        save_config(c)
        return c


class lock:
    """A file lock shared by every app on this Mac (so two apps never refresh Frame.io at once)."""
    def __init__(self, name):
        os.makedirs(DATA, exist_ok=True)
        self.path = os.path.join(DATA, name + ".lock")

    def __enter__(self):
        self.f = open(self.path, "w")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def installed():
    return os.path.exists(CONFIG)


def secret(name):
    """A secret for an app. None when it isn't set on this Mac."""
    return kc_get(name)


def set_value(name, value):
    if name in PLAIN:
        update_config(**{name: value})
    elif name in SECRETS or name in ("firebase_refresh",):
        kc_set(name, value)
    else:
        raise ConnectionError_("Unknown setting %r" % name)
    if name.startswith("frameio_client"):
        update_config(frameio_token_expiry=0)


# ---------------------------------------------------------------- this Mac
def mac():
    """This Mac's id and name. The id is made once and kept."""
    c = config()
    if not c.get("mac_id"):
        name = subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True).stdout.strip() or "Studio Mac"
        c = update_config(mac_id=uuid.uuid4().hex[:12], mac_name=name)
    return {"id": c["mac_id"], "name": c.get("mac_name") or "Studio Mac"}


def public_key():
    """This Mac's public key (PEM). The private half stays in the Keychain."""
    with lock("keypair"):
        priv = kc_get("mac_private_key")
        if not priv:
            pem = subprocess.run(["openssl", "genrsa", "2048"], capture_output=True, check=True).stdout
            kc_set("mac_private_key", base64.b64encode(pem).decode())     # one line: the Keychain mangles newlines
            priv = kc_get("mac_private_key")
        with _keyfile(priv) as kf:
            return subprocess.run(["openssl", "rsa", "-in", kf, "-pubout"], capture_output=True, check=True).stdout.decode()


class _keyfile:
    def __init__(self, b64pem):
        self.pem = base64.b64decode(b64pem)

    def __enter__(self):
        fd, self.path = tempfile.mkstemp(prefix="sc-", suffix=".pem")
        os.chmod(self.path, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(self.pem)
        return self.path

    def __exit__(self, *a):
        os.remove(self.path)


def open_sealed(box):
    """Decrypt what the hub sealed for this Mac. box = {k, iv, c, t} (base64):
    k = RSA-OAEP-SHA256(aes_key 32 bytes + mac_key 32 bytes), c = AES-256-CBC(aes_key, iv, plaintext),
    t = HMAC-SHA256(mac_key, iv + c). Returns the plaintext dict."""
    k, iv, c, t = (base64.b64decode(box[x]) for x in ("k", "iv", "c", "t"))
    with _keyfile(kc_get("mac_private_key")) as kf:
        keys = subprocess.run(["openssl", "pkeyutl", "-decrypt", "-inkey", kf, "-pkeyopt", "rsa_padding_mode:oaep",
                               "-pkeyopt", "rsa_oaep_md:sha256", "-pkeyopt", "rsa_mgf1_md:sha256"],
                              input=k, capture_output=True).stdout
    if len(keys) != 64:
        raise ConnectionError_("This wasn't sealed for this Mac (its key pair may have changed). Send it again from the hub.")
    aes, mk = keys[:32], keys[32:]
    if not hmac.compare_digest(hmac.new(mk, iv + c, hashlib.sha256).digest(), t):
        raise ConnectionError_("The sealed message was changed on the way. Send it again from the hub.")
    r = subprocess.run(["openssl", "enc", "-d", "-aes-256-cbc", "-K", aes.hex(), "-iv", iv.hex()],
                       input=c, capture_output=True)
    if r.returncode:
        raise ConnectionError_("Couldn't open the sealed message.")
    return json.loads(r.stdout.decode())


# ---------------------------------------------------------------- moving in from the old places
def migrate():
    """Copy keys and sign-ins the apps kept themselves, once, without removing them there."""
    moved = []
    if SERVICE.endswith(".test") and not os.environ.get("STUDIO_CONNECTIONS_MIGRATE"):
        return moved          # test runs never touch the real sign-ins
    for service, names in LEGACY:
        for there, here in names:
            if not kc_get(here):
                v = kc_get(there, service)
                if v:
                    kc_set(here, v)
                    moved.append(here)
    c = config()
    mls = _load(LEGACY_MLS_CONFIG, {})
    if not c.get("frameio_client_id") and mls.get("frameio_client_id"):
        update_config(frameio_client_id=mls["frameio_client_id"], frameio_token_expiry=mls.get("frameio_token_expiry", 0))
        moved.append("frameio_client_id")
    run = _load(LEGACY_RUNNER_CONFIG, {})
    if not c.get("firebase_email") and run.get("firebase_email"):
        update_config(firebase_email=run["firebase_email"])
    return moved


# ---------------------------------------------------------------- HTTP
def _http(method, url, headers=None, form=None, body=None, timeout=30):
    data = None
    h = dict(headers or {})
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    h.setdefault("User-Agent", "Mozilla/5.0 (Macintosh) StudioConnections/" + VERSION)
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"error": raw.decode(errors="replace")[:300]}
    except (urllib.error.URLError, OSError) as e:
        return 0, {"error": str(e)}


def _err(body):
    if isinstance(body, dict):
        e = body.get("error")
        if isinstance(e, dict):
            return e.get("message") or json.dumps(e)[:200]
        return body.get("error_description") or body.get("message") or (str(e) if e else json.dumps(body)[:200])
    return str(body)[:200]


# ---------------------------------------------------------------- Frame.io (Adobe sign-in)
def frameio_ready():
    return bool(config().get("frameio_client_id") and kc_get("frameio_client_secret") and kc_get("frameio_refresh_token"))


def frameio_client_id():
    return config().get("frameio_client_id", "")


def frameio_token():
    """A current Frame.io access token, refreshed when needed. One app at a time refreshes."""
    with lock("frameio"):
        c = config()
        access = kc_get("frameio_access_token")
        if access and time.time() < float(c.get("frameio_token_expiry") or 0) - 60:
            return access
        cid, sec, refresh = c.get("frameio_client_id"), kc_get("frameio_client_secret"), kc_get("frameio_refresh_token")
        if not (cid and sec):
            raise ConnectionError_("Frame.io isn't set up on this Mac. Studio Hub → gear → Connections → Frame.io.")
        if not refresh:
            raise ConnectionError_("Frame.io isn't connected on this Mac. Studio Hub → gear → Connections → Connect Frame.io.")
        st, body = _http("POST", IMS_TOKEN_URL, form={"grant_type": "refresh_token", "client_id": cid,
                                                      "client_secret": sec, "refresh_token": refresh})
        if st != 200 or "access_token" not in body:
            raise ConnectionError_("Frame.io sign-in on this Mac has expired (%s: %s). Reconnect it in Studio Hub → Connections."
                                   % (st, _err(body)))
        _store_frameio(body)
        return body["access_token"]


def _store_frameio(body):
    kc_set("frameio_access_token", body.get("access_token", ""))
    if body.get("refresh_token"):
        kc_set("frameio_refresh_token", body["refresh_token"])
    update_config(frameio_token_expiry=time.time() + int(body.get("expires_in", 3600)))


def frameio_exchange(code):
    """Finish a Connect Frame.io sign-in: the code Adobe gave the browser, sealed to this Mac by the hub."""
    c = config()
    cid, sec = c.get("frameio_client_id"), kc_get("frameio_client_secret")
    if not (cid and sec):
        raise ConnectionError_("Add the Frame.io client ID and secret for this Mac first.")
    with lock("frameio"):
        st, body = _http("POST", IMS_TOKEN_URL, form={"grant_type": "authorization_code", "client_id": cid,
                                                      "client_secret": sec, "code": code})
        if st != 200 or "access_token" not in body:
            raise ConnectionError_("Frame.io sign-in didn't finish (%s: %s). Try Connect again." % (st, _err(body)))
        _store_frameio(body)


# ---------------------------------------------------------------- checks (what the hub shows)
def check_claude():
    key = kc_get("anthropic_api_key")
    if not key:
        return {"ready": False, "detail": "Not set"}
    st, body = _http("GET", "https://api.anthropic.com/v1/models?limit=1",
                     {"x-api-key": key, "anthropic-version": "2023-06-01"})
    if st == 200:
        return {"ready": True, "detail": "Key ending " + key[-4:]}
    return {"ready": False, "detail": "Key ending %s: %s" % (key[-4:], _err(body) if st else "no internet")}


def check_slack():
    tok = kc_get("slack_bot_token")
    if not tok:
        return {"ready": False, "detail": "Not set"}
    st, body = _http("POST", "https://slack.com/api/auth.test", {"Authorization": "Bearer " + tok}, form={})
    if st == 200 and body.get("ok"):
        return {"ready": True, "detail": "%s in %s" % (body.get("user") or "bot", body.get("team") or "Slack")}
    return {"ready": False, "detail": (body.get("error") if isinstance(body, dict) else "") or "Slack refused the token"}


def check_frameio():
    c = config()
    if not (c.get("frameio_client_id") and kc_get("frameio_client_secret")):
        return {"ready": False, "detail": "Client ID and secret not set", "needs": "app"}
    if not kc_get("frameio_refresh_token"):
        return {"ready": False, "detail": "Not connected", "needs": "connect"}
    try:
        tok = frameio_token()
    except ConnectionError_ as e:
        return {"ready": False, "detail": str(e), "needs": "connect"}
    st, body = _http("GET", FRAMEIO_API + "/me", {"Authorization": "Bearer " + tok})
    if st == 200:
        me = body.get("data", body)
        return {"ready": True, "detail": me.get("email") or me.get("name") or "Connected"}
    return {"ready": False, "detail": "Frame.io: " + _err(body), "needs": "connect"}


def check_hub(store=None):
    if not kc_get("firebase_refresh"):
        return {"ready": False, "detail": "Not signed in"}
    email = config().get("firebase_email") or ""
    if store is not None:
        try:
            store.token()
            email = store.email or email
        except Exception as e:  # noqa
            return {"ready": False, "detail": str(e)[:200]}
    return {"ready": True, "detail": email or "Signed in"}


def check_all(store=None):
    out = {}
    for k, fn in (("claude", check_claude), ("slack", check_slack), ("frameio", check_frameio)):
        try:
            out[k] = fn()
        except Exception as e:  # noqa
            out[k] = {"ready": False, "detail": str(e)[:200]}
        out[k]["checkedAt"] = int(time.time() * 1000)
    out["hub"] = dict(check_hub(store), checkedAt=int(time.time() * 1000))
    return out
