#!/usr/bin/python3
"""Shared Connection client: Slack and Frame.io for any Studio Hub app, with no Slack or Frame.io
secret in the app. Only the Python that ships with macOS is needed. Copy this one file next to
your app, or import it from here. Guide: shared-connection/README.md.

    import studio_connect as sc
    sc.APP = "captioning-bot"                       # shows who is calling
    sc.slack_post("Captions are ready for Moriarty")
    acc = sc.account_id()
    kids = sc.fio_list("/accounts/%s/folders/%s/children?page_size=100" % (acc, folder_id))
    sc.fio_download(acc, file_id, "/tmp/in.mp4")
    sc.fio_upload(acc, folder_id, "/tmp/out.mp4")

    /usr/bin/python3 studio_connect.py status       # is everything connected?
    /usr/bin/python3 studio_connect.py set-key      # save the studio key from the clipboard
"""
import json
import mimetypes
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.environ.get("STUDIO_CONNECT_URL") or "https://anomaly-frameio-bridge.weathered-bird-9848.workers.dev"
KEYCHAIN_SERVICE = "anomaly-studio-hub.connect"
KEYCHAIN_ACCOUNT = "studio_key"
APP = os.environ.get("STUDIO_APP") or "app"
UA = "Mozilla/5.0 (Macintosh) AnomalyStudioConnect/1.0"      # Frame.io's file servers refuse Python's default


class ConnectError(Exception):
    def __init__(self, message, status=None, body=None):
        super().__init__(message)
        self.status, self.body = status, body


def studio_key():
    k = os.environ.get("STUDIO_KEY")
    if k:
        return k.strip()
    r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w"],
                       capture_output=True, text=True)
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip()
    raise ConnectError("This Mac has no studio key yet. Open the app inside the Studio Hub once, or ask Daniel.")


def save_key(value):
    subprocess.run(["security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w", value.strip()],
                   check=True, capture_output=True)


def _ssl_context():
    import ssl
    ctx = ssl.create_default_context()
    if not ctx.cert_store_stats().get("x509_ca") and os.path.exists("/etc/ssl/cert.pem"):
        ctx = ssl.create_default_context(cafile="/etc/ssl/cert.pem")     # python.org Pythons ship with no roots
    return ctx


def _http(method, url, headers=None, data=None, timeout=120):
    req = urllib.request.Request(url, data=data, method=method, headers=dict({"User-Agent": UA}, **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)
    except (urllib.error.URLError, OSError) as e:
        raise ConnectError("Couldn't reach the shared connection: %s" % e)


def call(method, path, body=None, timeout=120):
    """One request to the shared connection. Returns (status, parsed JSON, headers)."""
    headers = {"X-Studio-Key": studio_key(), "X-Studio-App": APP}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    st, raw, hdrs = _http(method, BASE + path, headers, data, timeout)
    try:
        parsed = json.loads(raw) if raw else {}
    except ValueError:
        parsed = {"error": raw.decode(errors="replace")[:300]}
    return st, parsed, hdrs


def _why(body):
    if isinstance(body, dict):
        e = body.get("message") or body.get("error") or body.get("errors")
        return e if isinstance(e, str) else json.dumps(e or body)[:300]
    return str(body)[:300]


def status():
    st, body, _ = call("GET", "/connect/status")
    if st != 200:
        raise ConnectError(_why(body), st, body)
    return body


# ------------------------------------------------------------------ Slack
def slack_post(text, blocks=None, channel=None, thread_ts=None):
    """Post to the studio's Slack channel (or `channel`, e.g. a client's). Returns {"channel", "ts", "posted_to"}."""
    payload = {"text": text}
    if blocks:
        payload["blocks"] = blocks
    if channel:
        payload["channel"] = channel
    if thread_ts:
        payload["thread_ts"] = thread_ts
    st, body, _ = call("POST", "/slack/post", payload)
    if st != 200 or not body.get("ok"):
        raise ConnectError(_why(body), st, body)
    return body


# ------------------------------------------------------------------ Frame.io
def fio(method, path, body=None, ok=(200, 201, 204)):
    """A Frame.io V4 call as the studio account. `path` is the V4 path, e.g. /accounts/<id>/folders/<id>/children."""
    if path.startswith("https://api.frame.io"):
        path = path[len("https://api.frame.io"):]
    if path.startswith("/v4/"):
        path = path[3:]
    for _ in range(8):
        st, parsed, hdrs = call(method, "/fio" + path, body)
        if st == 429:
            time.sleep(min(int(hdrs.get("Retry-After") or 3), 60))
            continue
        if st in ok:
            return parsed
        raise ConnectError("Frame.io %s %s -> %s: %s" % (method, path.split("?")[0], st, _why(parsed)), st, parsed)
    raise ConnectError("Frame.io %s %s: still rate-limited after retries" % (method, path))


def fio_list(path):
    """Every page of a Frame.io list."""
    out = []
    while path:
        body = fio("GET", path)
        out.extend(body.get("data", []))
        path = (body.get("links") or {}).get("next")
    return out


_account = []


def account_id():
    """The studio's Frame.io account id."""
    if not _account:
        _account.append(fio("GET", "/accounts")["data"][0]["id"])
    return _account[0]


def fio_upload(account, folder_id, path, name=None):
    """Upload a local file into a Frame.io folder. The bytes go straight to Frame.io's storage."""
    size = os.path.getsize(path)
    name = name or os.path.basename(path)
    created = fio("POST", "/accounts/%s/folders/%s/files/local_upload" % (account, folder_id),
                  {"data": {"name": name, "file_size": size}}).get("data", {})
    media_type = created.get("media_type") or mimetypes.guess_type(name)[0] or "application/octet-stream"
    with open(path, "rb") as f:
        for part in created.get("upload_urls", []):
            chunk = f.read(int(part["size"]))
            st, raw, _ = _http("PUT", part["url"], {"x-amz-acl": "private", "Content-Type": media_type}, chunk, timeout=900)
            if st not in (200, 201, 204):
                raise ConnectError("Upload of %s failed (%s): %s" % (name, st, raw.decode(errors="replace")[:200]), st)
    return created


def fio_download(account, file_id, dest, progress=None):
    """Download a Frame.io file's original to `dest`. The bytes come straight from Frame.io's storage."""
    f = fio("GET", "/accounts/%s/files/%s?include=media_links.original" % (account, file_id)).get("data", {})
    url = ((f.get("media_links") or {}).get("original") or {}).get("download_url")
    if not url:
        raise ConnectError("Frame.io has no download link for %s yet (still processing?)" % (f.get("name") or file_id))
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    tmp = dest + ".part"
    with urllib.request.urlopen(req, timeout=120, context=_ssl_context()) as r, open(tmp, "wb") as out:
        total, got = int(r.headers.get("Content-Length") or 0), 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            out.write(chunk)
            got += len(chunk)
            if progress:
                progress(got, total)
    os.replace(tmp, dest)
    return f


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    try:
        if cmd == "set-key":
            v = subprocess.run(["pbpaste"], capture_output=True, text=True).stdout.strip()
            if len(v) < 32 or " " in v:
                sys.exit("The clipboard doesn't hold a studio key.")
            save_key(v)
            print("Saved the studio key to this Mac's Keychain.")
        elif cmd == "status":
            s = status()
            print("Slack:    %s" % ("connected as %s, posting to %s" % (s["slack"].get("bot"), s["settings"]["slack_channel"])
                                    if s["slack"]["ok"] else "NOT connected: %s" % s["slack"].get("detail")))
            print("Frame.io: %s" % ("connected as %s" % s["frameio"].get("user") if s["frameio"]["ok"]
                                    else "NOT connected: %s" % s["frameio"].get("detail")))
        else:
            sys.exit(__doc__)
    except ConnectError as e:
        sys.exit(str(e))
