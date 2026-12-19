#!/usr/bin/python3
"""Content Grabber, "Find a sound": the studio Mac's worker.

Someone on the team pastes a reel (or a sound's page) into the hub and presses Find reels. That writes one
request into the hub's database. This worker, on the always-on studio Mac, picks it up and:

  1. asks the Anomaly Sound Search add-on in this Mac's Chrome for the reels that use the sound
     (Instagram only shows that list to a signed-in browser; the add-on reads lengths and where in the song
     each reel starts, nothing else),
  2. keeps the reels that are long enough and start at the part of the song most reels use,
  3. fetches only those reels' sound (public, no login, the same way Content Grabber does) and LISTENS:
     a second of a reel counts as clean music only if other people's reels have the very same sound in it.
     Talking or effects on top break that match,
  4. writes the reels that are clean for the whole asked length back for the hub page to show.

Nothing here posts, follows or messages, and no reel is kept: the sound files are deleted after each search.

    sound_host.py              run the worker (what the login item does)
    sound_host.py --install    copy this worker and the add-on into place, start the login item
    sound_host.py --uninstall  stop and remove the login item
    sound_host.py --status     is it running, has the add-on been seen
    sound_host.py --check DIR  listen to the sound files in DIR and print what the check decides (testing)
"""
import collections
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.0.1"
LABEL = "com.anomaly.sound-search"
PROJECT = "anomaly-post-pipeline"
HUB = "https://anomalycreativeco.github.io"
KC = "anomaly-studio-hub.carousel-studio"            # this Mac's studio sign-in (the same one the other studio workers use)
PORT = int(os.environ.get("SOUND_PORT", "8791"))
HERE = os.path.dirname(os.path.abspath(__file__))
GRABBER = os.path.expanduser("~/Applications/Content Grabber")
HOME = os.path.join(GRABBER, "sound-search")
ADDON = os.path.join(HOME, "addon")
BIN = os.environ.get("SOUND_BIN") or os.path.join(GRABBER, "bin")
DATA = os.environ.get("SOUND_DATA") or os.path.expanduser("~/Library/Application Support/Anomaly Studio Hub/sound-search")
PLIST = os.path.expanduser("~/Library/LaunchAgents/%s.plist" % LABEL)
PY = "/usr/bin/python3"

MAX_PAGES = 45            # 12 reels a page: at most 540 reels looked at per search
WANT_LONG = 16            # stop paging once this many long-enough reels are found
LISTEN_TO = 14            # how many long reels get their sound fetched and checked
SHOW = 8                  # how many clean reels the page is given
SR = 8000                 # the check listens at 8 kHz mono: plenty to tell a voice from a song


def log(msg):
    print("%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


class Problem(Exception):
    """Something to tell the person who asked, in plain words."""


# ───────────────────────── the hub's database, as the studio account ─────────────────────────

def kc_get(account):
    r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", KC, "-a", account, "-w"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def http(url, data=None, headers=None, method=None, timeout=40):
    with urllib.request.urlopen(urllib.request.Request(url, data=data, method=method, headers=headers or {}), timeout=timeout) as r:
        return r.read()


def enc(v):
    if v is None: return {"nullValue": None}
    if isinstance(v, bool): return {"booleanValue": v}
    if isinstance(v, int): return {"integerValue": str(v)}
    if isinstance(v, float): return {"doubleValue": v}
    if isinstance(v, str): return {"stringValue": v}
    if isinstance(v, (list, tuple)): return {"arrayValue": {"values": [enc(x) for x in v]}}
    if isinstance(v, dict): return {"mapValue": {"fields": {k: enc(x) for k, x in v.items()}}}
    raise TypeError(type(v))


def dec(v):
    if "integerValue" in v: return int(v["integerValue"])
    if "arrayValue" in v: return [dec(x) for x in v["arrayValue"].get("values", [])]
    if "mapValue" in v: return {k: dec(x) for k, x in v["mapValue"].get("fields", {}).items()}
    if "nullValue" in v: return None
    return next(iter(v.values()))


class Store:
    def __init__(self):
        self.base = "https://firestore.googleapis.com/v1/projects/%s/databases/(default)/documents" % PROJECT
        self.key, self.tok, self.until = None, None, 0

    def _sign_in(self):
        refresh = kc_get("firebase_refresh")
        if not refresh:
            raise Problem("This Mac is not signed in to the studio. Sign in on the Carousel Studio settings page.")
        if not self.key:
            m = re.search(r'apiKey:\s*"([^"]+)"', http(HUB + "/").decode("utf8", "replace"))   # the hub's public web key, from the live hub page
            if not m:
                raise Problem("The hub page did not load, so this Mac could not sign in.")
            self.key = m.group(1)
        body = urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": refresh}).encode()
        try:
            r = json.loads(http("https://securetoken.googleapis.com/v1/token?key=" + self.key, body, {"Content-Type": "application/x-www-form-urlencoded"}))
        except urllib.error.HTTPError as e:
            raise Problem("The studio sign-in on this Mac was refused (%d). Sign in again on the Carousel Studio settings page." % e.code)
        self.tok, self.until = r["id_token"], time.time() + 3000
        if r.get("refresh_token") and r["refresh_token"] != refresh:
            subprocess.run(["/usr/bin/security", "add-generic-password", "-U", "-s", KC, "-a", "firebase_refresh", "-w", r["refresh_token"]], check=True, capture_output=True)

    def _req(self, path, body=None, method="GET"):
        if time.time() > self.until:
            self._sign_in()
        data = None if body is None else json.dumps(body).encode()
        try:
            b = http(self.base + path, data, {"Authorization": "Bearer " + self.tok, "Content-Type": "application/json"}, method)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise RuntimeError("database %s %s: %s" % (method, e.code, e.read()[:200].decode("utf8", "replace")))
        return json.loads(b) if b else {}

    def queued(self):
        q = {"structuredQuery": {"from": [{"collectionId": "soundSearches"}],
             "where": {"fieldFilter": {"field": {"fieldPath": "status"}, "op": "EQUAL", "value": {"stringValue": "queued"}}}, "limit": 10}}
        out = []
        for r in self._req(":runQuery", q, "POST") or []:
            if "document" in r:
                d = {k: dec(v) for k, v in r["document"].get("fields", {}).items()}
                d["id"] = r["document"]["name"].rsplit("/", 1)[1]
                out.append(d)
        return sorted(out, key=lambda d: str(d.get("at")))

    def patch(self, path, fields):
        q = "&".join("updateMask.fieldPaths=" + k for k in fields)
        self._req("/%s?%s" % (path, q), {"fields": {k: enc(v) for k, v in fields.items()}}, "PATCH")


# ───────────────────────── talking to the add-on in this Mac's Chrome ─────────────────────────

class Bridge:
    """One sound at a time. The add-on keeps a request open to /work; the worker drops a job in and waits."""

    def __init__(self):
        self.cv = threading.Condition()
        self.job = None          # waiting to be taken
        self.taken = None        # id the add-on is working on
        self.result = None
        self.progress = None
        self.seen = 0            # when the add-on last asked for work

    def take(self, wait):
        with self.cv:
            self.seen = time.time()
            end = time.time() + wait
            while not self.job and time.time() < end:
                self.cv.wait(end - time.time())
            self.seen = time.time()
            if not self.job:
                return None
            job, self.job = self.job, None
            self.taken = job["id"]
            self.cv.notify_all()
            return job

    def report(self, msg):
        with self.cv:
            if msg.get("job") != self.taken:
                return
            if msg.get("done"):
                self.result = msg
            else:
                self.progress = msg
            self.cv.notify_all()

    def ask(self, job, say):
        with self.cv:
            self.job, self.taken, self.result, self.progress = job, None, None, None
            self.cv.notify_all()
            end = time.time() + 75                      # the add-on wakes at least every 30 seconds
            while self.taken != job["id"] and time.time() < end:
                self.cv.wait(end - time.time())
            if self.taken != job["id"]:
                self.job = None
                raise Problem("The studio Mac's Chrome did not pick this up. Chrome may be closed there, or the Sound Search add-on is switched off. Tell Daniel.")
            end, last = time.time() + 200, None
            while not self.result and time.time() < end:
                self.cv.wait(2)
                if self.progress and self.progress is not last:
                    last = self.progress
                    say("Looked at %d reels so far" % last.get("reels", 0), min(45, 8 + last.get("pages", 0)))
            res, self.taken = self.result, None
            if not res:
                raise Problem("Instagram took too long to answer on the studio Mac. Try again in a minute.")
            return res


BRIDGE = Bridge()
KEY = {"value": ""}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _ok(self):
        # Only the add-on on this Mac may talk to the worker: it carries the key that was written into its own folder.
        host = (self.headers.get("Host") or "").split(":")[0]
        key = self.headers.get("X-Sound-Key") or ""
        return host in ("127.0.0.1", "localhost") and KEY["value"] and secrets.compare_digest(key, KEY["value"])

    def do_GET(self):
        u = urllib.parse.urlsplit(self.path)
        if not self._ok():
            return self._send(403, {"error": "not allowed"})
        if u.path == "/work":
            try:
                wait = max(0, min(25, int(urllib.parse.parse_qs(u.query).get("wait", ["20"])[0])))
            except ValueError:
                wait = 20
            job = BRIDGE.take(wait)
            return self._send(200, job) if job else self._send(204)
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if not self._ok():
            return self._send(403, {"error": "not allowed"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 4 << 20)).decode("utf-8") or "{}")
        except Exception:
            return self._send(400, {"error": "bad request"})
        if path in ("/progress", "/found") and isinstance(body, dict):
            BRIDGE.report(body)
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "not found"})


# ───────────────────────── listening: is this reel's sound clean music? ─────────────────────────

def load_sound(path):
    """A sound file as mono samples at 8 kHz."""
    import numpy as np
    r = subprocess.run([os.path.join(BIN, "ffmpeg"), "-v", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(SR), "-c:a", "pcm_s16le", "-f", "wav", "-"], capture_output=True)
    d = r.stdout
    i = d.find(b"data")
    if i < 0:
        return np.zeros(0, dtype=np.float32)
    body = d[i + 8:]
    return np.frombuffer(body[:len(body) - len(body) % 2], dtype=np.int16).astype(np.float32) / 32768


def second_matches(a, b):
    """For each whole second of a: how closely b has the very same sound there (1.0 = identical), or None where b has nothing.
    The two are lined up first, so it does not matter if one starts a moment later than the other."""
    import numpy as np
    out = [None] * (len(a) // SR)
    if len(a) < SR * 3 or len(b) < SR * 3:
        return out
    n = 1 << int(np.ceil(np.log2(len(a) + len(b))))
    c = np.fft.irfft(np.fft.rfft(a, n) * np.conj(np.fft.rfft(b, n)), n)
    k = int(np.argmax(np.abs(c)))
    lag = k if k < n // 2 else k - n                    # a[t + lag] lines up with b[t]
    for s in range(len(out)):
        i0, i1 = s * SR, (s + 1) * SR
        j0, j1 = i0 - lag, i1 - lag
        if j0 < 0:                                      # b starts a moment later: judge the part of this second both have
            i0, j0 = i0 - j0, 0
        if j1 > len(b):
            i1, j1 = i1 - (j1 - len(b)), len(b)
        if i1 - i0 < SR * 0.6:
            continue
        u, v = a[i0:i1], b[j0:j1]
        eu, ev = float((u * u).sum()), float((v * v).sum())
        if eu < 1e-3 and ev < 1e-3:                     # both silent here: nothing was added
            out[s] = 1.0
        elif eu < 1e-6 or ev < 1e-6:
            out[s] = 0.0
        else:
            out[s] = float((u * v).sum() / (eu * ev) ** 0.5)
    return out


MATCH = 0.90          # two clean copies of a song score 0.97 and up; anything layered on top drops well under 0.8


def clean_seconds(sounds, users):
    """sounds: {code: samples}; users: {code: account}. Returns {code: how many seconds from the start are clean music}.
    A second is clean when reels from other accounts carry the identical sound in it: two when there are enough reels to
    ask for two, otherwise one. The count stops at the first second nobody else confirms."""
    codes = [c for c in sounds if len(sounds[c]) >= SR * 3]
    need = 2 if len(codes) >= 4 else 1
    out = {c: 0 for c in sounds}
    for c in codes:
        votes = [0] * (len(sounds[c]) // SR)
        for o in codes:
            if o == c or (users.get(o) and users.get(o) == users.get(c)):
                continue
            for s, m in enumerate(second_matches(sounds[c], sounds[o])):
                if m is not None and m >= MATCH:
                    votes[s] += 1
        n = 0
        while n < len(votes) and votes[n] >= need:
            n += 1
        out[c] = n
    return out


def fetch_sound(code, folder):
    """One public reel's sound, no login. Returns the file, or None if Instagram will not hand it over."""
    out = os.path.join(folder, code + ".%(ext)s")
    try:
        subprocess.run([os.path.join(BIN, "yt-dlp"), "--ignore-config", "--no-warnings", "-q", "--fixup", "never", "--socket-timeout", "20",
                        "--retries", "2", "-f", "ba[vcodec=none]/ba/b", "-o", out, "https://www.instagram.com/reel/%s/" % code],
                       capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired:
        return None
    for name in os.listdir(folder):
        if name.startswith(code + "."):
            return os.path.join(folder, name)
    return None


# ───────────────────────── one search, start to finish ─────────────────────────

AUDIO_RE = re.compile(r"^https://(?:www\.)?instagram\.com/reels/audio/(\d{5,25})/?(?:[?#].*)?$")
REEL_RE = re.compile(r"^https://(?:www\.)?instagram\.com/(?:[A-Za-z0-9_.]+/)?(?:reel|reels|p|tv)/([A-Za-z0-9_-]{5,60})/?(?:[?#].*)?$")

ADDON_SAYS = {
    "signedout": "The studio Mac's Chrome is signed out of Instagram, so it cannot see which reels use a sound. Tell Daniel to sign in to Instagram in Chrome on the studio Mac.",
    "nosound": "Could not find a sound on that reel. Open the reel, tap the sound's name, and paste that page's link instead.",
    "rate": "Instagram is limiting the studio Mac right now. Wait about 10 minutes and try again.",
    "closed": "The search was interrupted on the studio Mac. Try again.",
    "timeout": "Instagram took too long to answer on the studio Mac. Try again in a minute.",
    "page": "Instagram did not hand over the list of reels for this sound. Check the link, or try again in a minute.",
}


def pick_candidates(items, sound, min_seconds):
    """The reels worth listening to: long enough, and starting at the part of the song most reels use."""
    if not items:
        return [], 0, 0
    buckets = collections.Counter(round(i.get("startMs", 0) / 1000.0) for i in items)
    start = buckets.most_common(1)[0][0]
    if sound.get("music") and sound.get("startMs") and buckets.get(round(sound["startMs"] / 1000.0), 0) >= buckets[start] * 0.5:
        start = round(sound["startMs"] / 1000.0)        # Instagram's own "highlight" start, when reels really use it
    on = [i for i in items if abs(i.get("startMs", 0) / 1000.0 - start) <= 1.5]
    every = sorted((i for i in on if i.get("seconds", 0) >= min_seconds), key=lambda i: -i["seconds"])
    long = every[:LISTEN_TO]
    if len(long) < 4:                                   # too few long ones to confirm each other: let shorter clean reels vouch for their opening seconds
        shorter = sorted((i for i in on if 12 <= i.get("seconds", 0) < min_seconds), key=lambda i: -i["seconds"])[:6]
        return long + shorter, start, len(every)
    return long, start, len(every)


def search(req, say):
    link = str(req.get("link") or "").strip()
    try:
        min_seconds = int(req.get("minSeconds") or 45)
    except (TypeError, ValueError):
        min_seconds = 45
    min_seconds = min_seconds if min_seconds in (20, 30, 45, 60) else 45
    a, r = AUDIO_RE.match(link), REEL_RE.match(link)
    if not a and not r:
        raise Problem("That is not an Instagram reel or sound link. Paste the link to a reel that uses the sound, or the sound's own page.")
    job = {"id": req["id"], "minSeconds": min_seconds, "maxPages": MAX_PAGES, "want": WANT_LONG,
           "audioId": a.group(1) if a else "", "url": "https://www.instagram.com/reels/audio/%s/" % a.group(1) if a else "https://www.instagram.com/reel/%s/" % r.group(1)}
    say("Opening the sound on the studio Mac", 4)
    res = BRIDGE.ask(job, say)
    if res.get("error"):
        raise Problem(ADDON_SAYS.get(res["error"], ADDON_SAYS["page"]))
    items = [i for i in (res.get("items") or []) if isinstance(i, dict) and re.match(r"^[A-Za-z0-9_-]{5,60}$", str(i.get("code") or ""))]
    sound = res.get("sound") or {}
    cands, start, found_long = pick_candidates(items, sound, min_seconds)
    long = [i for i in cands if i["seconds"] >= min_seconds]
    info = {"title": str(sound.get("title") or "")[:120], "artist": str(sound.get("artist") or "")[:80], "start": int(start),
            "seconds": int((sound.get("ms") or 0) / 1000), "uses": int(res.get("total") or 0), "audioId": str(res.get("audioId") or "")[:30]}
    base = {"sound": info, "checked": len(items), "long": found_long, "minSeconds": min_seconds}
    if not long:
        return dict(base, results=[], note="None of the %d reels looked at uses %d seconds or more of this sound." % (len(items), min_seconds))

    work = tempfile.mkdtemp(prefix="search-", dir=os.path.join(DATA, "tmp"))
    try:
        sounds, users, count = {}, {}, [0]
        lock = threading.Lock()

        def one(i):
            f = fetch_sound(i["code"], work)
            got = load_sound(f) if f else None
            with lock:
                count[0] += 1
                if got is not None and len(got):
                    sounds[i["code"]] = got
                    users[i["code"]] = i.get("user") or ""
                say("Listening to the long ones (%d of %d)" % (count[0], len(cands)), 50 + 40.0 * count[0] / len(cands))
        with ThreadPoolExecutor(max_workers=3) as pool:      # three at a time: quick, and still a polite visitor
            list(pool.map(one, cands))
        say("Comparing them", 93)
        clean = clean_seconds(sounds, users)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    good = [dict(code=i["code"], seconds=float(i["seconds"]), user=str(i.get("user") or "")[:40], clean=int(clean.get(i["code"], 0)))
            for i in long if clean.get(i["code"], 0) >= min_seconds]
    heard = sum(1 for i in long if i["code"] in sounds)
    note = ""
    if not good:
        best = max((clean.get(i["code"], 0) for i in long), default=0)
        note = ("%d reels are long enough, but every one has talking or other sound over the music%s."
                % (heard, (" within the first %d seconds" % min_seconds) if best else "")) if heard else "The long reels for this sound could not be fetched from Instagram. Try again in a few minutes."
    return dict(base, results=good[:SHOW], clean=len(good), heard=heard, note=note)


# ───────────────────────── the worker loop ─────────────────────────

def work_loop():
    store = Store()
    last_beat, said_problem = 0, ""
    while True:
        try:
            if time.time() - last_beat > 60:
                store.patch("hub/soundSearch", {"at": int(time.time() * 1000), "addon": int(BRIDGE.seen * 1000), "version": VERSION})
                last_beat = time.time()
            for req in store.queued():
                path = "soundSearches/" + req["id"]
                t0 = time.time()

                def say(step, pct, path=path):
                    try:
                        store.patch(path, {"status": "working", "step": step, "progress": int(pct)})
                    except Exception as e:
                        log("could not write progress: %s" % e)
                try:
                    out = search(req, say)
                    store.patch(path, dict(out, status="done", step="", progress=100, took=int(time.time() - t0)))
                    log("done %s: %d checked, %d long, %d clean (%ds)" % (req["id"], out["checked"], out["long"], len(out["results"]), time.time() - t0))
                except Problem as e:
                    store.patch(path, {"status": "failed", "step": "", "error": str(e)})
                    log("failed %s: %s" % (req["id"], e))
                except Exception as e:
                    store.patch(path, {"status": "failed", "step": "", "error": "Something went wrong on the studio Mac (%s). Try again. If it keeps happening, tell Daniel." % str(e)[:160]})
                    log("crashed %s: %r" % (req["id"], e))
            said_problem = ""
        except Problem as e:
            if str(e) != said_problem:
                log(str(e))
                said_problem = str(e)
            time.sleep(60)
        except Exception as e:
            log("loop error: %r" % e)
            time.sleep(20)
        time.sleep(5)


def load_key():
    try:
        with open(os.path.join(ADDON, "key.json"), encoding="utf-8") as f:
            KEY["value"] = json.load(f)["key"]
    except Exception:
        KEY["value"] = ""
    return KEY["value"]


def serve():
    os.makedirs(os.path.join(DATA, "tmp"), exist_ok=True)
    shutil.rmtree(os.path.join(DATA, "tmp"), ignore_errors=True)
    os.makedirs(os.path.join(DATA, "tmp"), exist_ok=True)
    try:
        import numpy  # noqa: F401
    except ImportError:
        sys.exit("This Mac's Python has no numpy, which the listening check needs.")
    if not load_key():
        sys.exit("The add-on key is missing. Run: %s %s --install" % (PY, os.path.join(HOME, "sound_host.py")))
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log("Sound Search worker %s is running; waiting for the add-on and for searches" % VERSION)
    work_loop()


# ───────────────────────── install, uninstall, status ─────────────────────────

PLIST_XML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>%(label)s</string>
  <key>ProgramArguments</key><array><string>%(py)s</string><string>%(script)s</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>20</integer>
  <key>StandardOutPath</key><string>%(log)s</string>
  <key>StandardErrorPath</key><string>%(log)s</string>
</dict>
</plist>
"""


def install():
    if not os.path.exists(os.path.join(BIN, "yt-dlp")) or not os.path.exists(os.path.join(BIN, "ffmpeg")):
        sys.exit("Content Grabber is not installed on this Mac yet. Install it first (the hub's Content Grabber page shows how), then run this again.")
    os.makedirs(ADDON, exist_ok=True)
    os.makedirs(os.path.join(DATA, "logs"), exist_ok=True)
    src_addon = os.path.join(HERE, "addon")
    for name in ("manifest.json", "background.js", "scan.js"):
        data = open(os.path.join(src_addon, name), "rb").read() if os.path.exists(os.path.join(src_addon, name)) else http("%s/content-grabber/sound-search/addon/%s" % (HUB, name))
        with open(os.path.join(ADDON, name), "wb") as f:
            f.write(data)
    if os.path.abspath(__file__) != os.path.join(HOME, "sound_host.py"):
        shutil.copyfile(os.path.abspath(__file__), os.path.join(HOME, "sound_host.py"))
    if not load_key():                                   # made once; the add-on reads it from its own folder
        with open(os.path.join(ADDON, "key.json"), "w", encoding="utf-8") as f:
            json.dump({"key": secrets.token_urlsafe(32)}, f)
        os.chmod(os.path.join(ADDON, "key.json"), 0o600)
    logf = os.path.join(DATA, "logs", "worker.log")
    with open(PLIST, "w", encoding="utf-8") as f:
        f.write(PLIST_XML % {"label": LABEL, "py": PY, "script": os.path.join(HOME, "sound_host.py"), "log": logf})
    uid = str(os.getuid())
    subprocess.run(["/bin/launchctl", "bootout", "gui/%s/%s" % (uid, LABEL)], capture_output=True)
    time.sleep(1)
    r = subprocess.run(["/bin/launchctl", "bootstrap", "gui/" + uid, PLIST], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("macOS would not start the worker: %s" % (r.stderr.strip() or r.stdout.strip()))
    print("Done. The Sound Search worker is running on this Mac.")
    print("Add-on folder (load this one in Chrome): %s" % ADDON)


def uninstall():
    subprocess.run(["/bin/launchctl", "bootout", "gui/%s/%s" % (os.getuid(), LABEL)], capture_output=True)
    if os.path.exists(PLIST):
        os.remove(PLIST)
    print("The Sound Search worker is stopped and will not start at login. Its files are still in %s." % HOME)


def status():
    r = subprocess.run(["/bin/launchctl", "print", "gui/%s/%s" % (os.getuid(), LABEL)], capture_output=True, text=True)
    m = re.search(r"state = (\w+)", r.stdout)
    print("worker: %s" % (m.group(1) if m else "not installed"))
    print("add-on key: %s" % ("present" if load_key() else "missing"))


def check_folder(folder):
    """Testing: what the listening check decides for the sound files in one folder."""
    files = sorted(f for f in os.listdir(folder) if f.rsplit(".", 1)[-1] in ("m4a", "mp4", "webm", "mp3"))
    sounds = {f.rsplit(".", 1)[0]: load_sound(os.path.join(folder, f)) for f in files}
    clean = clean_seconds(sounds, {})
    for c in sorted(sounds, key=lambda c: -len(sounds[c])):
        print("%-14s %5.1fs  clean for %3ds" % (c, len(sounds[c]) / SR, clean[c]))


def main(argv):
    if "--install" in argv:
        return install()
    if "--uninstall" in argv:
        return uninstall()
    if "--status" in argv:
        return status()
    if "--check" in argv:
        return check_folder(argv[argv.index("--check") + 1])
    serve()


if __name__ == "__main__":
    main(sys.argv[1:])
