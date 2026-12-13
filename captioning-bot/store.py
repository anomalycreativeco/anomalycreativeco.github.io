"""Where the Captioning Bot keeps its shared state (the same store Carousel Studio uses, unchanged).

FirestoreStore: the hub's Firestore over REST, signed in with a service account (the M3).
LocalStore:     JSON files on disk with the same rules, for testing without Firestore.
Both refuse what Firestore would refuse (nested arrays, documents over 1 MB), so a test that
passes locally doesn't fail in production.
"""
import base64
import json
import os
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

PROJECT = "anomaly-post-pipeline"
MAX_DOC = 1_000_000


class StoreError(Exception):
    pass


def now_ms():
    return int(time.time() * 1000)


def _check(data, path, depth=0, in_array=False):
    if isinstance(data, dict):
        for k, v in data.items():
            if not isinstance(k, str) or not k:
                raise StoreError("%s: field names must be non-empty strings" % path)
            _check(v, path, depth + 1, False)
    elif isinstance(data, (list, tuple)):
        if in_array:
            raise StoreError("%s: arrays inside arrays are not allowed in Firestore" % path)
        for v in data:
            _check(v, path, depth + 1, True)
    if depth > 18:
        raise StoreError("%s: nested too deep" % path)


def validate(path, data):
    _check(data, path)
    size = len(json.dumps(data, separators=(",", ":")))
    if size > MAX_DOC:
        raise StoreError("%s is %d bytes, over Firestore's 1 MB limit" % (path, size))


def _split(path):
    parts = [p for p in path.strip("/").split("/") if p]
    return parts


class LocalStore:
    def __init__(self, root):
        self.root = root
        self.lock = threading.RLock()
        os.makedirs(root, exist_ok=True)

    def _file(self, path):
        parts = _split(path)
        if len(parts) % 2:
            raise StoreError("not a document path: " + path)
        return os.path.join(self.root, *parts[:-1], parts[-1] + ".json")

    def get(self, path):
        with self.lock:
            f = self._file(path)
            if not os.path.exists(f):
                return None
            return json.load(open(f))

    def set(self, path, data, merge=False):
        with self.lock:
            if merge:
                cur = self.get(path) or {}
                cur.update(data)
                data = cur
            validate(path, data)
            f = self._file(path)
            os.makedirs(os.path.dirname(f), exist_ok=True)
            tmp = f + ".tmp"
            json.dump(data, open(tmp, "w"))
            os.replace(tmp, f)
            return data

    def update(self, path, fields):
        return self.set(path, fields, merge=True)

    def delete(self, path):
        with self.lock:
            f = self._file(path)
            if os.path.exists(f):
                os.remove(f)
            sub = f[:-5]
            if os.path.isdir(sub):
                import shutil
                shutil.rmtree(sub)

    def list(self, col):
        with self.lock:
            parts = _split(col)
            d = os.path.join(self.root, *parts)
            if not os.path.isdir(d):
                return []
            out = []
            for name in sorted(os.listdir(d)):
                if name.endswith(".json"):
                    try:
                        out.append((name[:-5], json.load(open(os.path.join(d, name)))))
                    except ValueError:
                        pass
            return out

    def query(self, col, field, value):
        return [(i, d) for i, d in self.list(col) if d.get(field) == value]

    def add(self, col, data):
        doc_id = base64.b32encode(os.urandom(10)).decode().lower().rstrip("=")
        self.set(col.rstrip("/") + "/" + doc_id, data)
        return doc_id


# ---------------------------------------------------------------- Firestore REST
def _enc(v):
    if v is None:
        return {"nullValue": None}
    if isinstance(v, bool):
        return {"booleanValue": v}
    if isinstance(v, int):
        return {"integerValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, str):
        return {"stringValue": v}
    if isinstance(v, (list, tuple)):
        return {"arrayValue": {"values": [_enc(x) for x in v]}}
    if isinstance(v, dict):
        return {"mapValue": {"fields": {k: _enc(x) for k, x in v.items()}}}
    return {"stringValue": str(v)}


def _dec(v):
    if "nullValue" in v:
        return None
    if "booleanValue" in v:
        return v["booleanValue"]
    if "integerValue" in v:
        return int(v["integerValue"])
    if "doubleValue" in v:
        return float(v["doubleValue"])
    if "stringValue" in v:
        return v["stringValue"]
    if "timestampValue" in v:
        return v["timestampValue"]
    if "arrayValue" in v:
        return [_dec(x) for x in v["arrayValue"].get("values", [])]
    if "mapValue" in v:
        return {k: _dec(x) for k, x in v["mapValue"].get("fields", {}).items()}
    return None


def _b64url(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


class FirestoreStore:
    """Service-account access to the hub's Firestore. The key never leaves the Keychain except
    for a moment in a private temp file while openssl signs the token request."""

    def __init__(self, service_account_json, project=PROJECT):
        self.sa = json.loads(service_account_json)
        self.base = "https://firestore.googleapis.com/v1/projects/%s/databases/(default)/documents" % project
        self._tok, self._exp = None, 0
        self.lock = threading.Lock()

    def token(self):
        with self.lock:
            if self._tok and time.time() < self._exp - 120:
                return self._tok
            now = int(time.time())
            head = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
            claim = _b64url(json.dumps({"iss": self.sa["client_email"], "scope": "https://www.googleapis.com/auth/datastore",
                                        "aud": self.sa.get("token_uri", "https://oauth2.googleapis.com/token"),
                                        "iat": now, "exp": now + 3600}).encode())
            unsigned = (head + "." + claim).encode()
            fd, keyfile = tempfile.mkstemp(prefix="cs-", suffix=".pem")
            try:
                os.chmod(keyfile, 0o600)
                with os.fdopen(fd, "w") as fh:
                    fh.write(self.sa["private_key"])
                sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", keyfile], input=unsigned,
                                     capture_output=True, check=True).stdout
            finally:
                os.remove(keyfile)
            jwt = unsigned.decode() + "." + _b64url(sig)
            body = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": jwt}).encode()
            req = urllib.request.Request(self.sa.get("token_uri", "https://oauth2.googleapis.com/token"), data=body)
            with urllib.request.urlopen(req, timeout=30) as r:
                res = json.load(r)
            self._tok, self._exp = res["access_token"], time.time() + int(res.get("expires_in", 3600))
            return self._tok

    def _req(self, method, url, body=None):
        return self._req_with(method, url, body)

    def _req_with(self, method, url, body=None):
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(5):
            req = urllib.request.Request(url, data=data, method=method,
                                         headers={"Authorization": "Bearer " + self.token(), "Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    raw = r.read()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                if e.code in (429, 500, 503) and attempt < 4:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise StoreError("Firestore %s %s: HTTP %d %s" % (method, url.split("/documents")[-1][:80], e.code,
                                                               e.read().decode(errors="replace")[:300]))

    def get(self, path):
        r = self._req("GET", self.base + "/" + urllib.parse.quote(path.strip("/")))
        return {k: _dec(v) for k, v in r.get("fields", {}).items()} if r else None

    def set(self, path, data, merge=False):
        validate(path, data)
        url = self.base + "/" + urllib.parse.quote(path.strip("/"))
        if merge:
            url += "?" + urllib.parse.urlencode([("updateMask.fieldPaths", "`%s`" % k if "-" in k else k) for k in data])
        self._req("PATCH", url, {"fields": {k: _enc(v) for k, v in data.items()}})
        return data

    def update(self, path, fields):
        return self.set(path, fields, merge=True)

    def delete(self, path):
        self._req("DELETE", self.base + "/" + urllib.parse.quote(path.strip("/")))

    def list(self, col):
        out, token = [], None
        while True:
            url = self.base + "/" + urllib.parse.quote(col.strip("/")) + "?pageSize=300" + ("&pageToken=" + token if token else "")
            r = self._req("GET", url) or {}
            for d in r.get("documents", []):
                out.append((d["name"].rsplit("/", 1)[1], {k: _dec(v) for k, v in d.get("fields", {}).items()}))
            token = r.get("nextPageToken")
            if not token:
                return out

    def query(self, col, field, value):
        parts = _split(col)
        parent = self.base + ("/" + "/".join(parts[:-1]) if len(parts) > 1 else "")
        body = {"structuredQuery": {"from": [{"collectionId": parts[-1]}],
                                    "where": {"fieldFilter": {"field": {"fieldPath": field}, "op": "EQUAL", "value": _enc(value)}}}}
        r = self._req("POST", parent + ":runQuery", body) or []
        return [(d["document"]["name"].rsplit("/", 1)[1], {k: _dec(v) for k, v in d["document"].get("fields", {}).items()})
                for d in r if "document" in d]

    def add(self, col, data):
        doc_id = base64.b32encode(os.urandom(10)).decode().lower().rstrip("=")
        self.set(col.rstrip("/") + "/" + doc_id, data)
        return doc_id


FIREBASE_WEB_KEY = "AIzaSyDqSNiF9EP_rV2rDRo1lf7IFqrKVPQ6tgw"   # the hub's public web key (already in every hub page)


class FirestoreUserStore(FirestoreStore):
    """Firestore as a signed-in studio account (Google sign-in on the runner's settings page).
    No service-account key: the hub's rules apply, exactly as for that person in the hub.
    The refresh token lives in the Keychain; Google may hand back a new one, which is saved."""

    def __init__(self, refresh_token, save_refresh=None, project=PROJECT):
        self.refresh = refresh_token
        self.save_refresh = save_refresh
        self.base = "https://firestore.googleapis.com/v1/projects/%s/databases/(default)/documents" % project
        self._tok, self._exp = None, 0
        self.email = None
        self.lock = threading.Lock()

    def token(self):
        with self.lock:
            if self._tok and time.time() < self._exp - 120:
                return self._tok
            body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": self.refresh}).encode()
            req = urllib.request.Request("https://securetoken.googleapis.com/v1/token?key=" + FIREBASE_WEB_KEY, data=body)
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    res = json.load(r)
            except urllib.error.HTTPError as e:
                raise StoreError("Google sign-in on this Mac has expired (%d). Sign in again on the runner's settings page." % e.code)
            self._tok, self._exp = res["id_token"], time.time() + int(res.get("expires_in", 3600))
            if res.get("refresh_token") and res["refresh_token"] != self.refresh:
                self.refresh = res["refresh_token"]
                if self.save_refresh:
                    self.save_refresh(self.refresh)
            try:
                claims = json.loads(base64.urlsafe_b64decode(self._tok.split(".")[1] + "=="))
                self.email = claims.get("email")
            except Exception:  # noqa
                pass
            return self._tok
