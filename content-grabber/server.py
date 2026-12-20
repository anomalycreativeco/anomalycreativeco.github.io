#!/usr/bin/python3
"""Content Grabber helper: runs quietly on a team member's Mac and does the work the Studio Hub page cannot.

The hub page (content-grabber.html) sends it a public Instagram reel, YouTube Short or YouTube video link. For each link it saves two files
into the Downloads folder:

  1. the sound as an MP3, and
  2. the video at the largest size Instagram has for that reel, with its sound, as an H.264 MP4
     that opens in QuickTime, Premiere, CapCut and Final Cut.

Instagram's ready-made file is 720p. The 1080p version, when a reel has one, comes as separate picture and
sound streams with the picture in VP9, so the helper fetches both, joins them and converts the picture.
After saving, it reads the files back and reports what is really in them (size in pixels, sound track,
loudness), so the page shows proof instead of a promise.

Public posts only. It never reads a browser's Instagram login and never sends anything anywhere except
Instagram's own servers, the yt-dlp release page (updates) and the Studio Hub (its own updates).

  /usr/bin/python3 server.py              run (what the login item does)
  /usr/bin/python3 server.py --install    fetch yt-dlp and FFmpeg, start at login, open the hub page
  /usr/bin/python3 server.py --uninstall  stop it and remove the login item
  /usr/bin/python3 server.py --status     print what is installed
  /usr/bin/python3 server.py --get URL    download one link from the command line

Only macOS's own Python is needed (always /usr/bin/python3; a python.org Python has no certificates).
"""
import hashlib
import json
import os
import queue
import re
import shutil
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_VERSION = "1.3"          # the only place the version lives; release.sh writes version.json from it
APP_NAME = "Content Grabber"
LABEL = "com.anomaly.content-grabber"
HUB = "https://anomalycreativeco.github.io"
PORT = int(os.environ.get("IGDL_PORT", "8768"))
BASE = os.environ.get("IGDL_BASE", HUB + "/content-grabber").rstrip("/")     # a folder path works too (tests)
ORIGINS = {HUB} | {o.strip() for o in os.environ.get("IGDL_DEV_ORIGINS", "").split(",") if o.strip()}
HERE = os.path.dirname(os.path.abspath(__file__))
INSTALLED = os.path.expanduser("~/Applications/Content Grabber")
BIN = os.environ.get("IGDL_BIN") or os.path.join(HERE, "bin")
DATA = os.environ.get("IGDL_DATA") or os.path.expanduser("~/Library/Application Support/Anomaly Studio Hub/content-grabber")
SAVE = os.environ.get("IGDL_SAVE_DIR") or os.path.expanduser("~/Downloads")
FALLBACK_SAVE = os.path.expanduser("~/Movies/Content Grabber")   # if macOS will not let the helper into Downloads
try:    # previewing a hub page from this Mac itself before it is published: one http://localhost:PORT per line
    with open(os.path.join(DATA, "dev-origins.txt"), encoding="utf-8") as _f:
        ORIGINS |= {l.strip() for l in _f if re.match(r"^http://localhost:\d{2,5}$", l.strip())}
except OSError:
    pass
PLIST = os.path.expanduser("~/Library/LaunchAgents/%s.plist" % LABEL)
PY = "/usr/bin/python3"
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/17.5 Safari/605.1.15")
MP3_KBPS = 320


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + str(msg), flush=True)


class UserError(Exception):
    """Something the person can understand and act on. `kind` lets the page pick an icon; `text` is shown as is."""

    def __init__(self, kind, text):
        Exception.__init__(self, text)
        self.kind, self.text = kind, text


# ───────────────────────── network ─────────────────────────

def ssl_context():
    ctx = ssl.create_default_context()
    try:
        if not ctx.cert_store_stats().get("x509_ca") and os.path.exists("/etc/ssl/cert.pem"):
            ctx.load_verify_locations("/etc/ssl/cert.pem")
    except Exception:
        pass
    return ctx


SSL = ssl_context()


def http_open(url, headers=None, timeout=30):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "AnomalyContentGrabber/" + APP_VERSION})
    return urllib.request.urlopen(req, timeout=timeout, context=SSL)


def http_bytes(url, headers=None, timeout=30, limit=64 << 20):
    with http_open(url, headers, timeout) as r:
        return r.read(limit)


def base_read(name):
    """A file published next to this helper on the hub (or in a folder, for tests)."""
    if BASE.startswith("http"):
        return http_bytes("%s/%s?t=%d" % (BASE, name, time.time()), timeout=60, limit=200 << 20)
    with open(os.path.join(BASE, name), "rb") as f:
        return f.read()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_atomic(path, data, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


# ───────────────────────── the two tools: yt-dlp and FFmpeg ─────────────────────────

def ytdlp():
    return os.path.join(BIN, "yt-dlp")


def ffmpeg():
    return os.path.join(BIN, "ffmpeg")


_ver_cache = {}


_ver_why = {}


def tool_version(path, args, rx):
    """Version a tool reports about itself, or "" when it is missing or will not run. Only a good answer is cached:
    the first start of yt-dlp on a Mac can be slow (macOS checks it), and one slow start must not stick as a failure."""
    try:
        st = os.stat(path)
    except OSError:
        _ver_why[path] = "the file is not there"
        return ""
    key = (path, st.st_mtime_ns, st.st_size)
    if _ver_cache.get(key):
        return _ver_cache[key]
    why = ""
    for wait in (90, 240):
        try:
            out = subprocess.run([path] + args, capture_output=True, text=True, timeout=wait)
            m = re.search(rx, out.stdout + out.stderr)
            if m:
                _ver_cache[key] = m.group(1)
                _ver_why.pop(path, None)
                return m.group(1)
            last = ((out.stderr or out.stdout).strip().splitlines() or [""])[-1][:160]
            why = "it stopped with code %s%s" % (out.returncode, (": " + last) if last else "")
        except subprocess.TimeoutExpired:
            why = "it did not answer within %d seconds" % wait
        except Exception as e:
            why = str(e)[:160]
    _ver_why[path] = why
    log("%s will not start: %s" % (os.path.basename(path), why))
    return ""


def why_not(path):
    """One plain clause on why a tool would not start, with the Mac's system version, for the message Daniel gets."""
    import platform
    return "%s; macOS %s, %s" % (_ver_why.get(path) or "no reason given", platform.mac_ver()[0] or "?", platform.machine() or "?")


def ytdlp_version():
    return tool_version(ytdlp(), ["--version"], r"(\d{4}\.\d{1,2}\.\d{1,2}(?:\.\d+)?)")


def ffmpeg_version():
    return tool_version(ffmpeg(), ["-hide_banner", "-version"], r"ffmpeg version (\S+)")


def vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v or "0"))) or (0,)


def manifest():
    """version.json as last fetched from the hub (written at install and at every update)."""
    try:
        with open(os.path.join(HERE, "version.json"), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


SETUP = {"state": "starting", "message": ""}     # starting | installing | ready | error
_tools_lock = threading.Lock()


def ensure_tools(man=None, say=log):
    """Make sure FFmpeg and yt-dlp are present and at least the versions the release names. Checksums are checked."""
    man = man or manifest()
    tools = man.get("tools") or {}
    with _tools_lock:
        os.makedirs(BIN, exist_ok=True)
        ff = tools.get("ffmpeg") or {}
        if ff and (not os.path.exists(ffmpeg()) or sha256_file(ffmpeg()) != ff.get("sha256")):
            SETUP.update(state="installing", message="Getting the converter (FFmpeg %s, %d MB)…" % (ff.get("version", ""), round(ff.get("bytes", 0) / 1e6)))
            say(SETUP["message"])
            data = base_read(ff.get("path", "bin/ffmpeg"))
            if hashlib.sha256(data).hexdigest() != ff.get("sha256"):
                raise RuntimeError("The converter download did not match its checksum. Nothing was installed.")
            write_atomic(ffmpeg(), data, 0o755)
        yt = tools.get("yt-dlp") or {}
        if yt and (not os.path.exists(ytdlp()) or vtuple(ytdlp_version()) < vtuple(yt.get("version"))):
            SETUP.update(state="installing", message="Getting the Instagram fetcher (yt-dlp %s, %d MB)…" % (yt.get("version", ""), round(yt.get("bytes", 0) / 1e6)))
            say(SETUP["message"])
            data = http_bytes(yt["url"], timeout=300, limit=200 << 20)
            if hashlib.sha256(data).hexdigest() != yt.get("sha256"):
                raise RuntimeError("The yt-dlp download did not match its checksum. Nothing was installed.")
            write_atomic(ytdlp(), data, 0o755)
        if not ffmpeg_version():
            raise RuntimeError("The converter (FFmpeg) will not start on this Mac (%s)" % why_not(ffmpeg()))
        if not ytdlp_version():
            raise RuntimeError("The link fetcher (yt-dlp) will not start on this Mac (%s)" % why_not(ytdlp()))
        SETUP.update(state="ready", message="")


def ensure_tools_bg():
    try:
        ensure_tools()
    except Exception as e:
        SETUP.update(state="error", message=str(e))
        log("setup failed: %s" % e)


_last_ytdlp_update = [0.0]


def update_ytdlp(force=False):
    """yt-dlp's own updater: takes the newest release from the project's GitHub page and checks its checksum itself."""
    if not force and time.time() - _last_ytdlp_update[0] < 12 * 3600:
        return False
    _last_ytdlp_update[0] = time.time()
    before = ytdlp_version()
    try:
        out = subprocess.run([ytdlp(), "--ignore-config", "-U"], capture_output=True, text=True, timeout=300)
        after = ytdlp_version()
        log("yt-dlp update check: %s -> %s (%s)" % (before, after, (out.stdout + out.stderr).strip().splitlines()[-1:] or ""))
        return after != before
    except Exception as e:
        log("yt-dlp update check failed: %s" % e)
        return False


# ───────────────────────── reading what is really inside a file ─────────────────────────

VNAMES = {"avc1": "H.264", "avc3": "H.264", "hvc1": "HEVC", "hev1": "HEVC", "vp09": "VP9", "vp08": "VP8", "av01": "AV1"}
ANAMES = {"mp4a": "AAC", "Opus": "Opus", "ac-3": "AC-3", "ec-3": "E-AC-3", "alac": "ALAC", ".mp3": "MP3"}


def _boxes(buf, start, end):
    i = start
    while i + 8 <= end:
        size, typ = struct.unpack(">I4s", buf[i:i + 8])
        hdr = 8
        if size == 1:
            if i + 16 > end:
                return
            size = struct.unpack(">Q", buf[i + 8:i + 16])[0]
            hdr = 16
        elif size == 0:
            size = end - i
        if size < hdr or i + size > end:
            return
        yield typ, i + hdr, i + size
        i += size


def _find(buf, start, end, *path):
    for typ, s, e in _boxes(buf, start, end):
        if typ == path[0]:
            if len(path) == 1:
                return s, e
            r = _find(buf, s, e, *path[1:])
            if r:
                return r
    return None


def inspect_moov(moov):
    """Tracks described by an MP4 'moov' box: the picture's size and codec, the sound's codec, channels and rate."""
    out = {"video": None, "audio": None, "seconds": None}
    mv = _find(moov, 0, len(moov), b"mvhd")
    if mv:
        s = mv[0]
        ts, dur = struct.unpack(">IQ", moov[s + 20:s + 32]) if moov[s] == 1 else struct.unpack(">II", moov[s + 12:s + 20])
        if ts and dur and dur not in (0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
            out["seconds"] = round(dur / ts, 3)
    for typ, s, e in _boxes(moov, 0, len(moov)):
        if typ != b"trak":
            continue
        hd = _find(moov, s, e, b"mdia", b"hdlr")
        sd = _find(moov, s, e, b"mdia", b"minf", b"stbl", b"stsd")
        sz = _find(moov, s, e, b"mdia", b"minf", b"stbl", b"stsz")
        tk = _find(moov, s, e, b"tkhd")
        if not hd or not sd:
            continue
        kind = moov[hd[0] + 8:hd[0] + 12]
        es = sd[0] + 8                                         # first sample entry
        fourcc = moov[es + 4:es + 8].decode("latin1")
        samples = struct.unpack(">I", moov[sz[0] + 8:sz[0] + 12])[0] if sz else 0
        if kind == b"vide" and not out["video"]:
            w, h = struct.unpack(">HH", moov[es + 32:es + 36])
            if tk:                                             # a 90° rotation in the track header swaps the sides
                m0 = tk[0] + (52 if moov[tk[0]] == 1 else 40)
                a, b = struct.unpack(">ii", moov[m0:m0 + 8])
                if a == 0 and b != 0:
                    w, h = h, w
            out["video"] = {"codec": VNAMES.get(fourcc, fourcc), "fourcc": fourcc, "width": w, "height": h, "samples": samples}
        elif kind == b"soun" and not out["audio"]:
            ch = struct.unpack(">H", moov[es + 24:es + 26])[0]
            sr = struct.unpack(">I", moov[es + 32:es + 36])[0] >> 16
            out["audio"] = {"codec": ANAMES.get(fourcc, fourcc), "fourcc": fourcc, "channels": ch, "sample_rate": sr, "samples": samples}
    return out


def inspect_mp4(path):
    """inspect_moov for a file on disk. Reads only the box headers and the moov box."""
    with open(path, "rb") as f:
        f.seek(0, 2)
        total = f.tell()
        pos, moov, frags = 0, None, 0
        while pos + 8 <= total:
            f.seek(pos)
            h = f.read(16)
            size, typ = struct.unpack(">I4s", h[:8])
            hdr = 8
            if size == 1:
                size = struct.unpack(">Q", h[8:16])[0]
                hdr = 16
            elif size == 0:
                size = total - pos
            if size < hdr:
                break
            if typ == b"moov":
                f.seek(pos + hdr)
                moov = f.read(size - hdr)
            elif typ == b"moof":
                frags += 1
            pos += size
    if moov is None:
        raise ValueError("not an MP4 file")
    out = inspect_moov(moov)
    out["bytes"], out["fragmented"] = total, bool(frags)
    return out


def probe_remote(url, headers):
    """Size and sound of a combined Instagram file without downloading it: its header sits in the first bytes."""
    h = dict(headers or {})
    got = b""
    for want in (256 << 10, 4 << 20):
        h["Range"] = "bytes=0-%d" % (want - 1)
        got = http_bytes(url, h, timeout=30, limit=want)
        pos = 0
        while pos + 8 <= len(got):
            size, typ = struct.unpack(">I4s", got[pos:pos + 8])
            hdr = 8
            if size == 1 and pos + 16 <= len(got):
                size = struct.unpack(">Q", got[pos + 8:pos + 16])[0]
                hdr = 16
            if size < hdr:
                return None
            if typ == b"moov":
                if pos + size <= len(got):
                    return inspect_moov(got[pos + hdr:pos + size])
                break                                           # header continues past what was fetched: get more
            if typ == b"mdat":
                return None                                     # header is at the end of the file: not worth chasing
            pos += size
    return None


MP3_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}
MP3_KBPS_V1L3 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
MP3_KBPS_V2L3 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)


def inspect_mp3(path):
    """First audio frame of an MP3: bitrate, sample rate, channels."""
    with open(path, "rb") as f:
        head = f.read(10)
        start = 0
        if head[:3] == b"ID3":
            start = 10 + ((head[6] & 0x7F) << 21 | (head[7] & 0x7F) << 14 | (head[8] & 0x7F) << 7 | (head[9] & 0x7F))
        f.seek(start)
        buf = f.read(8192)
        total = os.path.getsize(path)
    for i in range(len(buf) - 4):
        if buf[i] == 0xFF and (buf[i + 1] & 0xE0) == 0xE0:
            ver, layer = (buf[i + 1] >> 3) & 3, (buf[i + 1] >> 1) & 3
            bi, si = (buf[i + 2] >> 4) & 15, (buf[i + 2] >> 2) & 3
            if ver == 1 or layer != 1 or bi in (0, 15) or si == 3:
                continue
            kbps = (MP3_KBPS_V1L3 if ver == 3 else MP3_KBPS_V2L3)[bi]
            return {"codec": "MP3", "kbps": kbps, "sample_rate": MP3_RATES[ver][si], "channels": 1 if (buf[i + 3] >> 6) == 3 else 2, "bytes": total}
    raise ValueError("not an MP3 file")


def loudness(path):
    """Decode the sound once and measure it: how long it is and how loud. Proves the file is not silent."""
    p = subprocess.run([ffmpeg(), "-hide_banner", "-nostdin", "-i", path, "-vn", "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=600)
    err = p.stderr
    # FFmpeg can print an empty first report when it sets the filter up twice, so the last report is the real one.
    n = re.findall(r"n_samples:\s*(\d+)", err)
    mean = re.findall(r"mean_volume:\s*(-?[\d.]+|-inf) dB", err)
    peak = re.findall(r"max_volume:\s*(-?[\d.]+|-inf) dB", err)
    t = re.findall(r"time=(\d+):(\d\d):(\d\d(?:\.\d+)?)", err)
    secs = (int(t[-1][0]) * 3600 + int(t[-1][1]) * 60 + float(t[-1][2])) if t else None
    f = lambda m: None if not m else (-120.0 if m[-1] == "-inf" else float(m[-1]))
    if p.returncode != 0 or not n:
        raise RuntimeError("could not read the sound back: " + (err.strip().splitlines() or ["?"])[-1])
    return {"samples": max(int(x) for x in n), "mean_db": f(mean), "peak_db": f(peak), "seconds": round(secs, 2) if secs else None}


# ───────────────────────── links ─────────────────────────

IG_HOSTS = {"instagram.com", "www.instagram.com", "m.instagram.com", "instagr.am", "www.instagr.am"}
YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be"}
YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
LONG_VIDEO = 10 * 60      # past this, a YouTube video is not converted: the largest H.264 version is saved as is
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{5,60}$")
KINDS = {"reel": "reel", "reels": "reel", "p": "p", "tv": "p"}


def split_links(text):
    """Every Instagram link in a pasted blob (one per line, or run together with spaces or commas)."""
    if isinstance(text, (list, tuple)):
        text = "\n".join(str(t) for t in text)
    found = re.findall(r"(?:https?://)?(?:[A-Za-z0-9-]+\.)*(?:instagram\.com|instagr\.am|youtube\.com|youtu\.be)/[^\s,<>\"']+", str(text or ""))
    seen, out = set(), []
    for u in found:
        u = u.rstrip(").,;")
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def parse_link(link, follow_share=True):
    """An Instagram link → {'code', 'kind', 'url'} with a clean address rebuilt from the post's code, or a UserError."""
    link = str(link or "").strip()
    if not re.match(r"^https?://", link, re.I):
        link = "https://" + link
    u = urllib.parse.urlsplit(link)
    host = (u.hostname or "").lower()
    seg = [s for s in u.path.split("/") if s]
    if host in YT_HOSTS:
        q = urllib.parse.parse_qs(u.query)
        vid, short = None, False
        if host.endswith("youtu.be") and seg:
            vid = seg[0]
        elif seg and seg[0] == "watch":
            vid = (q.get("v") or [""])[0]
        elif len(seg) >= 2 and seg[0] in ("shorts", "live", "embed", "v"):
            vid, short = seg[1], seg[0] == "shorts"
        if vid and YT_ID.match(vid):
            return {"code": vid, "kind": "short" if short else "video", "site": "YouTube",
                    "url": ("https://www.youtube.com/shorts/%s" if short else "https://www.youtube.com/watch?v=%s") % vid}
        if seg and seg[0] == "playlist":
            raise UserError("notlink", "That is a playlist link. Open one video and paste that video's link.")
        raise UserError("notlink", "That YouTube link is not one video. Open a video or a Short and paste its link.")
    if host not in IG_HOSTS:
        raise UserError("notlink", "That is not an Instagram or YouTube link. Paste the link to a reel, a Short or a YouTube video.")
    if not seg:
        raise UserError("notlink", "That is Instagram's home page. Paste the link to one reel.")
    if seg[0] == "stories":
        raise UserError("login", "Stories only open for a signed-in account, and Content Grabber does not use Instagram logins. Reels and video posts work.")
    if seg[0] == "share":
        if not follow_share:
            raise UserError("notlink", "That share link did not lead to a reel.")
        try:
            with http_open(link, {"User-Agent": BROWSER_UA, "Accept": "text/html"}, timeout=20) as r:
                final = r.geturl()
        except Exception:
            raise UserError("network", "Could not open that share link. Check the internet connection, or open the reel and copy its link from the address bar.")
        return parse_link(final, follow_share=False)
    if seg[0] in ("reels", "reel") and len(seg) >= 2 and seg[1] == "audio":
        raise UserError("notlink", "That is an audio page, not a reel. Open one of the reels that uses the sound and paste its link.")
    if len(seg) >= 3 and seg[1] in KINDS:       # instagram.com/<account>/reel/<code>/
        seg = seg[1:]
    if seg[0] in KINDS and len(seg) >= 2 and CODE_RE.match(seg[1]):
        kind = KINDS[seg[0]]
        return {"code": seg[1], "kind": kind, "site": "Instagram", "url": "https://www.instagram.com/%s/%s/" % (kind, seg[1])}
    if len(seg) == 1 and seg[0] not in KINDS:
        raise UserError("notlink", "That is a profile link. Open one reel and paste that reel's link.")
    raise UserError("notlink", "That link is not a reel or a video post. Paste a link like instagram.com/reel/…")


# ───────────────────────── asking Instagram what a post has ─────────────────────────

MSG_UNAVAILABLE = ("%s will not show this post without a login. It may be private, deleted or age-restricted, "
                   "or the link may be mistyped. Content Grabber only saves public posts.")
MSG_RATE = "%s is limiting requests from this network right now. Wait about 10 minutes and try again."
MSG_NETWORK = "Could not reach %s. Check this Mac's internet connection and try again."
MSG_PHOTO = "This post is photos, not a video. Content Grabber saves reels and single video posts."
MSG_CAROUSEL = "This post is a carousel. Content Grabber saves reels and single video posts, not carousels."


def classify(stderr, site="Instagram"):
    s = (stderr or "").lower()
    if any(k in s for k in ("nodename nor servname", "name or service not known", "temporary failure in name resolution",
                            "network is unreachable", "connection refused", "timed out", "connection reset", "getaddrinfo", "no route to host")):
        return UserError("network", MSG_NETWORK % site)
    if "rate-limit" in s or "rate limit" in s or "http error 429" in s or "wait a few minutes" in s:
        return UserError("rate", MSG_RATE % site)
    if "live event will begin" in s or "premieres in" in s or "is live" in s:
        return UserError("notlink", "That video is a live stream or has not started yet. It can be downloaded once it is a normal video.")
    if "not a bot" in s:
        return UserError("rate", "YouTube is asking this network to prove it is not a robot. Wait about 10 minutes and try again.")
    if any(k in s for k in ("empty media response", "login required", "not granting access", "is private", "http error 404",
                            "http error 401", "http error 403", "content is not available", "restricted", "private video",
                            "video unavailable", "sign in to confirm", "members-only", "has been removed", "account associated with this video")):
        return UserError("unavailable", MSG_UNAVAILABLE % site)
    if "no video formats found" in s or "no video in this post" in s:
        return UserError("photo", MSG_PHOTO)
    if "unsupported url" in s:
        return UserError("notlink", "That link is not a reel or a video post. Paste a link like instagram.com/reel/…")
    last = [l for l in (stderr or "").splitlines() if l.startswith("ERROR")]
    detail = re.sub(r"\s+", " ", re.sub(r"https?://\S+", "", (last[-1] if last else "no details")[:220])).strip()
    return UserError("unknown", site + " answered in a way the downloader did not understand. Try again in a minute. If it keeps happening, tell Daniel and send him this: " + detail)


def run_ytdlp(args, timeout=150):
    cmd = [ytdlp(), "--ignore-config", "--no-cache-dir", "--no-color", "--ffmpeg-location", BIN] + args
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def extract(url, site="Instagram"):
    """Everything the site offers for one public post, as yt-dlp reports it. No login, no cookies, ever."""
    def once():
        try:
            p = run_ytdlp(["-J", "--no-warnings", "--no-playlist", "--socket-timeout", "20", "--retries", "2", "--extractor-retries", "2", url])
        except subprocess.TimeoutExpired:
            raise UserError("network", site + " took too long to answer. Try again in a minute.")
        info = None
        if p.stdout.strip().startswith("{"):
            try:
                info = json.loads(p.stdout)
            except ValueError:
                info = None
        if info and info.get("_type") == "playlist":
            vids = [e for e in (info.get("entries") or []) if e and e.get("formats")]
            raise UserError("carousel" if vids else "photo", MSG_CAROUSEL if vids else MSG_PHOTO)
        if info and info.get("is_live"):
            raise UserError("notlink", "That video is live right now. It can be downloaded once the stream has ended.")
        if info and info.get("formats"):
            return info
        raise classify(p.stderr, site)
    try:
        return once()
    except UserError as e:
        # An out-of-date yt-dlp fails in exactly these two ways, so check for a newer one (at most twice a day) and retry.
        if e.kind in ("unavailable", "unknown") and update_ytdlp():
            return once()
        raise


def vfamily(f):
    v = str(f.get("vcodec") or "").lower()
    for key, fam in (("avc", "h264"), ("h264", "h264"), ("hev", "hevc"), ("hvc", "hevc"), ("vp09", "vp9"), ("vp9", "vp9"), ("av01", "av1")):
        if v.startswith(key):
            return fam
    return v or "unknown"


FAM_NAME = {"h264": "H.264", "hevc": "HEVC", "vp9": "VP9", "av1": "AV1"}
CAN_DECODE = {"h264": 3, "hevc": 2, "vp9": 1}      # also the preference between streams of the same size


def choose(info):
    """Decide which of Instagram's streams become the saved video and the saved sound.

    Rule: the largest picture Instagram has. At the same size, the stream that needs no conversion (H.264).
    Instagram's combined file (H.264 + sound, usually 720p) is used as is whenever nothing larger exists."""
    fmts = info.get("formats") or []
    dash_v = [f for f in fmts if f.get("vcodec") not in (None, "none") and f.get("acodec") == "none" and f.get("width") and f.get("height")]
    dash_a = [f for f in fmts if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none")]
    long_video = (info.get("duration") or 0) > LONG_VIDEO
    combined, seen = [], set()
    for f in fmts:
        if f in dash_v or f in dash_a or f.get("vcodec") == "none" or not f.get("url"):
            continue
        key = urllib.parse.urlsplit(f["url"]).path
        if key in seen:
            continue
        seen.add(key)
        facts = None
        if not (f.get("width") and f.get("height")):       # Instagram does not say how big its combined file is: read its header
            try:
                facts = probe_remote(f["url"], f.get("http_headers"))
            except Exception as e:
                log("could not read the combined file's header: %s" % e)
        if facts and facts.get("video"):
            combined.append({"fmt": f, "w": facts["video"]["width"], "h": facts["video"]["height"], "codec": facts["video"]["codec"], "audio": facts.get("audio")})
        elif f.get("width") and f.get("height"):
            combined.append({"fmt": f, "w": f["width"], "h": f["height"], "codec": FAM_NAME.get(vfamily(f), "?"), "audio": {"codec": "?"} if f.get("acodec") != "none" else None})
    px = lambda w, h: int(w) * int(h)
    offered = sorted({(f["width"], f["height"], FAM_NAME.get(vfamily(f), vfamily(f))) for f in dash_v} | {(c["w"], c["h"], c["codec"]) for c in combined},
                     key=lambda t: (-px(t[0], t[1]), t[2]))
    # A long video is never converted (that would take many minutes and gigabytes): only its H.264 versions count.
    usable = [f for f in dash_v if vfamily(f) in CAN_DECODE and (vfamily(f) == "h264" or not long_video)]
    plain = lambda f: not str(f.get("protocol") or "").startswith("m3u8")     # a plain file before a streaming playlist of the same size
    best_v = max(usable, key=lambda f: (px(f["width"], f["height"]), CAN_DECODE[vfamily(f)], plain(f), f.get("tbr") or 0)) if usable else None
    best_c = max(combined, key=lambda c: px(c["w"], c["h"])) if combined else None
    # The sound: the original language (YouTube adds dubbed tracks), not the volume-levelled copy, AAC before Opus, then quality.
    best_a = max(dash_a, key=lambda f: ("drc" not in str(f.get("format_id")).lower(), f.get("language_preference") or 0, not str(f.get("protocol") or "").startswith("m3u8"),
                                         str(f.get("acodec")).startswith("mp4a") and (f.get("abr") or 0) >= 96, f.get("abr") or f.get("tbr") or 0)) if dash_a else None
    plan = {"offered": [{"width": w, "height": h, "codec": c} for w, h, c in offered],
            "max": {"width": offered[0][0], "height": offered[0][1]} if offered else None,
            "combined": best_c, "audio": best_a, "video": None, "mode": None, "long": long_video}
    if best_v and (not best_c or px(best_v["width"], best_v["height"]) > px(best_c["w"], best_c["h"])):
        plan["video"], plan["mode"] = best_v, ("join" if vfamily(best_v) == "h264" else "convert")
    elif best_c:
        plan["mode"] = "asis"
    else:
        raise UserError("unknown", "Instagram listed no video for this post that the downloader can read.")
    plan["has_sound"] = bool(best_a or (best_c and best_c.get("audio")))
    return plan


# ───────────────────────── fetching and converting ─────────────────────────

def fetch_stream(fmt, dest, on_progress=None):
    """One Instagram stream to a file. Straight from Instagram's servers with the headers yt-dlp prepared."""
    last = None
    for attempt in range(3):
        try:
            with http_open(fmt["url"], fmt.get("http_headers") or {"User-Agent": BROWSER_UA}, timeout=45) as r, open(dest, "wb") as out:
                total = int(r.headers.get("Content-Length") or 0)
                done = 0
                while True:
                    chunk = r.read(256 << 10)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    if on_progress and total:
                        on_progress(done / total)
            if total and done != total:
                raise IOError("stopped at %d of %d bytes" % (done, total))
            if done == 0:
                raise IOError("empty file")
            return dest
        except Exception as e:
            last = e
            time.sleep(1 + attempt)
    raise UserError("network", "The download from Instagram kept breaking off (%s). Check the connection and try again." % last)


def fetch_with_ytdlp(info_file, fmt, dest, on_progress=None):
    """One stream through yt-dlp's own downloader, which knows how to keep YouTube from slowing the transfer down."""
    cmd = [ytdlp(), "--ignore-config", "--no-cache-dir", "--no-color", "--ffmpeg-location", BIN, "--load-info-json", info_file,
           "-f", str(fmt["format_id"]), "-o", dest, "--no-part", "--newline", "--no-playlist", "--fixup", "never", "--retries", "5", "--fragment-retries", "5"]
    with tempfile.TemporaryFile(mode="w+") as errf:
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf, text=True)
        for line in p.stdout:
            m = re.search(r"\[download\]\s+([\d.]+)%", line)
            if m and on_progress:
                on_progress(float(m.group(1)) / 100)
        p.wait()
        if p.returncode != 0 or not os.path.exists(dest) or not os.path.getsize(dest):
            errf.seek(0)
            raise classify(errf.read(), "YouTube")
    return dest


def run_ffmpeg(args, seconds=None, on_progress=None, timeout=3600):
    """Run the converter quietly; report progress from its own counter; raise with its last words if it fails."""
    with tempfile.TemporaryFile(mode="w+") as errf:
        p = subprocess.Popen([ffmpeg(), "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-progress", "pipe:1", "-nostats"] + args,
                             stdout=subprocess.PIPE, stderr=errf, text=True)
        t0 = time.time()
        for line in p.stdout:
            if on_progress and seconds and line.startswith("out_time_us="):
                try:
                    on_progress(max(0.0, min(1.0, int(line.split("=", 1)[1]) / 1e6 / seconds)))
                except ValueError:
                    pass
            if time.time() - t0 > timeout:
                p.kill()
                raise RuntimeError("the converter took too long and was stopped")
        p.wait()
        if p.returncode != 0:
            errf.seek(0)
            tail = (errf.read().strip().splitlines() or ["no message"])[-1]
            raise RuntimeError("converter error: " + tail[:300])


def h264_bitrate(w, h):
    """Generous on purpose: several times what Instagram spends, so converting costs nothing you can see."""
    return int(max(4_000_000, min(20_000_000, w * h * 4)))   # 1080×1920 → about 8 Mbps (measured: 0.99 SSIM against the source)


def clean_name(s, limit=80):
    """A file name that is safe on any Mac, any drive and in any editing app."""
    s = unicodedata.normalize("NFC", str(s or ""))
    for a, b in (("\u2019", "'"), ("\u2018", "'"), ("\u201c", ""), ("\u201d", ""), ('"', ""), ("\u2013", "-"), ("\u2014", "-"), ("\u2026", "...")):
        s = s.replace(a, b)
    s = "".join(c if (c.isalnum() or c in " -_.,'&()!+@#") and ord(c) < 0x2000 else " " for c in s)
    s = re.sub(r"\s+", " ", s).strip(" .-_")
    if len(s) > limit:
        s = s[:limit].rsplit(" ", 1)[0].strip(" .,-_") or s[:limit]
    return s


def base_name(info, code, site="Instagram"):
    who = clean_name(info.get("uploader") or info.get("channel") or site, 40) or site
    cap = clean_name(((info.get("title") if site == "YouTube" else info.get("description")) or "").strip().split("\n")[0], 50)
    cap = re.sub(r"\s#\S*$", "", cap).strip()
    return "%s - %s [%s]" % (who, cap or clean_name(info.get("title") or "Reel", 50) or "Reel", code)


def place(src, name):
    """Move a finished file into Downloads without overwriting anything. Falls back to Movies if macOS refuses."""
    for folder in (SAVE, FALLBACK_SAVE):
        try:
            os.makedirs(folder, exist_ok=True)
            stem, ext = os.path.splitext(name)
            dest, n = os.path.join(folder, name), 1
            while os.path.exists(dest):
                n += 1
                dest = os.path.join(folder, "%s (%d)%s" % (stem, n, ext))
            shutil.copyfile(src, dest)
            os.remove(src)
            return dest
        except PermissionError as e:
            log("could not save into %s: %s" % (folder, e))
    raise UserError("save", "macOS did not let Content Grabber save the file. Open System Settings, Privacy & Security, Files and Folders, and allow Python to use the Downloads folder.")


def folder_label(path):
    home = os.path.expanduser("~")
    d = os.path.dirname(path)
    return d[len(home) + 1:].replace("/", " › ") if d.startswith(home + "/") else d


def download(link, on_step=lambda label, pct: None):
    """The whole job for one link. Returns what was saved and the facts read back from the saved files."""
    target = parse_link(link)
    site = target["site"]
    on_step("Asking " + site, 4)
    info = extract(target["url"], site)
    if (info.get("duration") or 0) > 4 * 3600:
        raise UserError("notlink", "That video is longer than four hours. Content Grabber is meant for reels, Shorts and normal videos.")
    plan = choose(info)
    if not plan["has_sound"]:
        raise UserError("nosound", "This video has no sound on %s, so there is nothing to extract." % site)
    name = base_name(info, target["code"], site)
    work = tempfile.mkdtemp(prefix="job-", dir=os.path.join(DATA, "tmp"))
    notes = []
    info_file = os.path.join(work, "info.json")
    with open(info_file, "w", encoding="utf-8") as f:
        json.dump(info, f)

    def grab(fmt, dest, on_progress=None):
        if site == "YouTube":
            return fetch_with_ytdlp(info_file, fmt, dest, on_progress)
        return fetch_stream(fmt, dest, on_progress)
    try:
        # 1. fetch: the sound stream, plus either the big picture stream or Instagram's combined file
        comb = plan["combined"]
        a_src = v_src = c_src = None
        if plan["audio"]:
            on_step("Downloading the sound", 12)
            a_src = grab(plan["audio"], os.path.join(work, "a." + ("m4a" if str(plan["audio"].get("acodec")).startswith("mp4a") else "webm")))
        if plan["mode"] in ("join", "convert"):
            on_step("Downloading the video", 15)
            v_src = grab(plan["video"], os.path.join(work, "v.mp4"), lambda f: on_step("Downloading the video", 15 + f * 30))
        if plan["mode"] == "asis" or not a_src:
            on_step("Downloading the video", 15)
            c_src = grab(comb["fmt"], os.path.join(work, "c.mp4"), lambda f: on_step("Downloading the video", 15 + f * 30))
        sound_from = a_src or c_src
        try:
            src_a = (inspect_mp4(sound_from).get("audio") or {})
        except ValueError:                                   # a WebM sound stream (Opus): not an MP4, nothing to read here
            src_a = {"codec": "Opus", "fourcc": "Opus"}
        secs = info.get("duration") or (inspect_mp4(c_src)["seconds"] if c_src else None)

        # 2. the sound as an MP3
        on_step("Making the MP3", 48)
        mp3_tmp = os.path.join(work, "out.mp3")
        run_ffmpeg(["-i", sound_from, "-vn", "-map", "0:a:0", "-c:a", "libmp3lame", "-b:a", "%dk" % MP3_KBPS, "-id3v2_version", "3",
                    "-metadata", "title=" + name.rsplit(" [", 1)[0], "-metadata", "artist=" + str(info.get("uploader") or info.get("channel") or ""),
                    "-metadata", "comment=" + target["url"], mp3_tmp], secs, lambda f: on_step("Making the MP3", 48 + f * 6))

        secs = secs or os.path.getsize(mp3_tmp) * 8 / (MP3_KBPS * 1000.0)     # constant bitrate, so size gives the length

        # 3. the video
        mp4_tmp = os.path.join(work, "out.mp4")
        full_res, source = True, ""
        if plan["mode"] != "asis":
            v = plan["video"]
            a_args = ["-c:a", "copy"] if src_a.get("fourcc") == "mp4a" else ["-c:a", "aac_at", "-b:a", "192k"]
            try:
                if plan["mode"] == "join":
                    on_step("Joining picture and sound", 56)
                    run_ffmpeg(["-i", v_src, "-i", sound_from, "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy"] + a_args + ["-movflags", "+faststart", mp4_tmp],
                               secs, lambda f: on_step("Joining picture and sound", 56 + f * 34))
                    source = "%s's %d×%d H.264 stream, joined with its sound" % (site, v["width"], v["height"])
                else:
                    on_step("Converting to H.264", 56)
                    run_ffmpeg(["-i", v_src, "-i", sound_from, "-map", "0:v:0", "-map", "1:a:0", "-c:v", "h264_videotoolbox", "-profile:v", "high",
                                "-b:v", str(h264_bitrate(v["width"], v["height"])), "-allow_sw", "1", "-pix_fmt", "yuv420p", "-tag:v", "avc1"] + a_args +
                               ["-movflags", "+faststart", mp4_tmp], secs, lambda f: on_step("Converting to H.264", 56 + f * 34))
                    source = "%s's %d×%d %s stream, converted to H.264 and joined with its sound" % (site, v["width"], v["height"], FAM_NAME.get(vfamily(v), "video"))
            except Exception as e:
                # Never fail quietly and never pretend: fall back to Instagram's own combined file and say so.
                log("big stream failed (%s); falling back to the combined file" % e)
                if not comb:
                    raise UserError("convert", "The converter failed on this video (%s) and %s offers no ready-made file to fall back on." % (e, site))
                on_step("Downloading the video", 60)
                c_src = c_src or grab(comb["fmt"], os.path.join(work, "c.mp4"))
                plan["mode"] = "asis"
                notes.append("The %d×%d version could not be converted on this Mac, so this is %s's own %d×%d file." % (v["width"], v["height"], site, comb["w"], comb["h"]))
        if plan["mode"] == "asis":
            shutil.copyfile(c_src, mp4_tmp)
            source = "%s's own %d×%d file, untouched" % (site, comb["w"], comb["h"])

        # 4. read both files back and say what is really in them
        on_step("Checking the files", 92)
        vfacts = inspect_mp4(mp4_tmp)
        afacts = inspect_mp3(mp3_tmp)
        loud = loudness(mp3_tmp)
        vv, va = vfacts.get("video") or {}, vfacts.get("audio")
        mx = plan["max"] or {"width": 0, "height": 0}
        full_res = bool(vv) and vv.get("width", 0) * vv.get("height", 0) >= mx["width"] * mx["height"]
        if not vv:
            raise UserError("convert", "The saved video did not pass its check (no picture track), so it was not kept.")
        if not va or not va.get("samples"):
            raise UserError("convert", "The saved video did not pass its check (no sound track), so it was not kept.")
        if not loud.get("samples"):
            raise UserError("convert", "The saved MP3 did not pass its check (it is empty), so it was not kept.")
        silent = loud["peak_db"] is None or loud["peak_db"] <= -60
        if silent:
            notes.append("The sound track is there but silent. That is how it is on %s." % site)
        if not full_res and plan.get("long"):
            notes.append("%s also has %d×%d, in a format editing apps cannot open. Videos over 10 minutes are saved at the largest size that needs no converting." % (site, mx["width"], mx["height"]))
        elif not full_res:
            notes.append("%s also lists %d×%d, in a format this downloader cannot convert yet." % (site, mx["width"], mx["height"]))

        # 5. hand over
        on_step("Saving", 97)
        mp3_path = place(mp3_tmp, name + ".mp3")
        mp4_path = place(mp4_tmp, name + ".mp4")
        if os.path.dirname(mp3_path) != SAVE:
            notes.append("macOS did not let the helper into Downloads, so the files are in Movies › Content Grabber.")
        return {
            "code": target["code"], "url": target["url"], "site": site, "uploader": info.get("uploader") or "", "handle": info.get("channel") or "",
            "caption": ((info.get("title") if site == "YouTube" else info.get("description")) or "").strip().split("\n")[0][:140], "seconds": loud.get("seconds") or vfacts.get("seconds") or secs,
            "folder": folder_label(mp3_path), "notes": notes, "offered": plan["offered"], "max": plan["max"],
            "audio": {"path": mp3_path, "name": os.path.basename(mp3_path), "bytes": afacts["bytes"], "codec": "MP3", "kbps": afacts["kbps"],
                      "sample_rate": afacts["sample_rate"], "channels": afacts["channels"], "seconds": loud.get("seconds"),
                      "peak_db": loud.get("peak_db"), "mean_db": loud.get("mean_db"), "silent": silent,
                      "from": "%s %s" % (src_a.get("codec") or "audio", ("%.0f kbps" % (plan["audio"].get("abr") or 0)) if plan["audio"] and plan["audio"].get("abr") else "")},
            "video": {"path": mp4_path, "name": os.path.basename(mp4_path), "bytes": vfacts["bytes"], "width": vv["width"], "height": vv["height"],
                      "codec": vv["codec"], "full_res": full_res, "source": source,
                      "sound": {"codec": va["codec"], "channels": va["channels"], "sample_rate": va["sample_rate"]}},
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ───────────────────────── Find a sound: cut clips from a reel's sound ─────────────────────────

CLIPS = {}            # id -> [paths], so the page can ask for "Show in Finder" without ever seeing a path
CLIP_LENGTHS = (15, 20, 30, 45, 60, 90)


def save_clips(code, lengths, title="", artist=""):
    """MP3s of the first N seconds of a public reel's sound, one per length, into Downloads.
    A length longer than the reel is skipped and reported, never padded."""
    code = str(code or "")
    if not CODE_RE.match(code):
        raise UserError("notlink", "That is not a reel the helper can fetch.")
    lengths = sorted({int(n) for n in lengths if int(n) in CLIP_LENGTHS}) or [30, 45]
    url = "https://www.instagram.com/reel/%s/" % code
    info = extract(url)
    plan = choose(info)
    if not plan["has_sound"]:
        raise UserError("nosound", "This reel has no sound on Instagram, so there is nothing to save.")
    song = clean_name(title, 50)
    who = clean_name(artist, 40)
    label = (" - ".join(x for x in (song, who) if x)) or base_name(info, code).rsplit(" [", 1)[0]
    work = tempfile.mkdtemp(prefix="clip-", dir=os.path.join(DATA, "tmp"))
    try:
        fmt = plan["audio"] or plan["combined"]["fmt"]
        src = fetch_stream(fmt, os.path.join(work, "src.mp4"))
        full = os.path.join(work, "full.mp3")
        run_ffmpeg(["-i", src, "-vn", "-map", "0:a:0", "-c:a", "libmp3lame", "-b:a", "%dk" % MP3_KBPS, full])
        have = (loudness(full).get("seconds") or 0)
        saved, skipped = [], []
        for n in lengths:
            if have + 0.25 < n:
                skipped.append(n)
                continue
            tmp = os.path.join(work, "%ds.mp3" % n)
            run_ffmpeg(["-i", src, "-vn", "-map", "0:a:0", "-t", str(n),
                        "-c:a", "libmp3lame", "-b:a", "%dk" % MP3_KBPS, "-id3v2_version", "3", "-metadata", "title=" + (song or label),
                        "-metadata", "artist=" + who, "-metadata", "comment=" + url, tmp])
            facts = loudness(tmp)
            if not facts.get("samples"):
                raise UserError("convert", "The %d-second MP3 did not pass its check (it is empty), so it was not kept." % n)
            saved.append({"path": place(tmp, "%s [%s] %ds.mp3" % (label, code, n)), "seconds": n})
        if not saved:
            raise UserError("short", "This reel's sound is only %d seconds long, so there was nothing to cut." % round(have))
        cid = uuid.uuid4().hex[:12]
        CLIPS[cid] = [f["path"] for f in saved]
        log("saved %d clip(s) from %s" % (len(saved), code))
        return {"ok": True, "id": cid, "folder": folder_label(saved[0]["path"]), "skipped": skipped,
                "files": [{"name": os.path.basename(f["path"]), "seconds": f["seconds"]} for f in saved]}
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ───────────────────────── the queue the page talks to ─────────────────────────

JOBS, ORDER = {}, []
LOCK = threading.RLock()
TODO = queue.Queue()
HISTORY = os.path.join(DATA, "history.json")
KEEP = 40


def public(job):
    """What the page may see: no full paths (they carry the Mac's user name), only file names and the folder label."""
    j = {k: v for k, v in job.items() if k != "result"}
    r = job.get("result")
    if r:
        r = json.loads(json.dumps(r))
        for part in ("audio", "video"):
            if r.get(part):
                r[part]["exists"] = os.path.exists(r[part].get("path", ""))
                r[part].pop("path", None)
        j["result"] = r
    return j


def save_history():
    with LOCK:
        done = [JOBS[i] for i in ORDER if JOBS[i]["status"] in ("done", "failed")][-KEEP:]
    try:
        write_atomic(HISTORY, json.dumps(done).encode("utf-8"))
    except Exception as e:
        log("could not save history: %s" % e)


def load_history():
    try:
        with open(HISTORY, encoding="utf-8") as f:
            for job in json.load(f):
                JOBS[job["id"]] = job
                ORDER.append(job["id"])
    except Exception:
        pass


def add_job(link):
    job = {"id": uuid.uuid4().hex[:12], "input": link[:300], "status": "queued", "step": "Waiting", "progress": 0,
           "created": int(time.time() * 1000), "finished": None, "error": None, "result": None}
    try:
        t = parse_link(link, follow_share=False) if "instagram.com/share/" not in link else None
    except UserError as e:
        job.update(status="failed", step="", error={"kind": e.kind, "text": e.text}, finished=int(time.time() * 1000))
        t = None
    with LOCK:
        if t:                                   # already saved and both files still there: show that instead of fetching again
            job["code"] = t["code"]
            for i in reversed(ORDER):
                old = JOBS[i]
                r = old.get("result") or {}
                if old["status"] == "done" and r.get("code") == t["code"] and all(os.path.exists((r.get(p) or {}).get("path", "")) for p in ("audio", "video")):
                    ORDER.remove(i)
                    ORDER.append(i)
                    old["again"] = int(time.time() * 1000)
                    return old
            for i in ORDER:                     # already waiting or running: do not queue it twice
                if JOBS[i].get("code") == t["code"] and JOBS[i]["status"] in ("queued", "working"):
                    return JOBS[i]
        JOBS[job["id"]] = job
        ORDER.append(job["id"])
        while len(ORDER) > KEEP * 2:
            JOBS.pop(ORDER.pop(0), None)
    if job["status"] == "queued":
        TODO.put(job["id"])
    else:
        save_history()
    return job


def worker():
    while True:
        jid = TODO.get()
        job = JOBS.get(jid)
        if not job or job["status"] != "queued":
            continue
        job.update(status="working", step="Starting", progress=1)

        def step(label, pct, job=job):
            job["step"], job["progress"] = label, int(max(job["progress"], min(99, pct)))
        try:
            if SETUP["state"] != "ready":
                ensure_tools()
            job["result"] = download(job["input"], step)
            job.update(status="done", step="", progress=100, code=job["result"]["code"])
            log("saved %s" % job["result"]["audio"]["name"])
        except UserError as e:
            job.update(status="failed", step="", error={"kind": e.kind, "text": e.text})
            log("failed (%s): %s" % (e.kind, job["input"][:80]))
        except Exception as e:
            job.update(status="failed", step="", error={"kind": "unknown", "text": "Something went wrong inside the downloader: %s. Try again. If it keeps happening, tell Daniel." % str(e)[:340]})
            log("crashed: %r" % e)
        job["finished"] = int(time.time() * 1000)
        save_history()
        time.sleep(1.5)                         # one at a time, with a breath in between: stay a polite visitor


def busy():
    with LOCK:
        return any(JOBS[i]["status"] in ("queued", "working") for i in ORDER)


# ───────────────────────── keeping itself current ─────────────────────────

UPDATE = {"latest": "", "notes": "", "checked": 0, "error": ""}


def can_self_update():
    return os.environ.get("IGDL_SELF_UPDATE") == "1" or os.path.realpath(HERE) == os.path.realpath(INSTALLED)


def check_update(apply=True):
    """Read version.json from the hub. A newer release is installed when nothing is downloading, then the helper restarts."""
    try:
        man = json.loads(base_read("version.json").decode("utf-8"))
        UPDATE.update(latest=str(man.get("version") or ""), notes=str(man.get("notes") or ""), checked=time.time(), error="")
    except Exception as e:
        UPDATE.update(checked=time.time(), error=str(e)[:200])
        return False
    if not apply or not can_self_update() or vtuple(UPDATE["latest"]) <= vtuple(APP_VERSION) or busy():
        return False
    try:
        src = base_read("server.py")
        want = (man.get("files") or {}).get("server.py")
        if want and hashlib.sha256(src).hexdigest() != want:
            raise RuntimeError("the new helper did not match its checksum")
        compile(src.decode("utf-8"), "server.py", "exec")
        got = re.search(r'^APP_VERSION = "([^"]+)"', src.decode("utf-8"), re.M)
        if not got or got.group(1) != UPDATE["latest"]:
            raise RuntimeError("the published helper says %s but version.json says %s" % (got and got.group(1), UPDATE["latest"]))
        shutil.copyfile(os.path.join(HERE, "server.py"), os.path.join(HERE, "server.previous.py"))
        write_atomic(os.path.join(HERE, "server.py"), src, 0o755)
        write_atomic(os.path.join(HERE, "version.json"), json.dumps(man, indent=1).encode("utf-8"))
        log("updated %s -> %s; restarting" % (APP_VERSION, UPDATE["latest"]))
        threading.Timer(0.5, lambda: os.execv(PY, [PY, "-u", os.path.join(HERE, "server.py")])).start()
        return True
    except Exception as e:
        UPDATE["error"] = str(e)[:200]
        log("update failed: %s" % e)
        return False


def updater():
    time.sleep(5)
    while True:
        check_update()
        if SETUP["state"] == "ready" and not busy() and time.time() - _last_ytdlp_update[0] > 7 * 86400:
            update_ytdlp(force=True)             # weekly, even when nothing has failed
        time.sleep(6 * 3600)


def status():
    return {"app": "content-grabber", "version": APP_VERSION, "setup": SETUP["state"], "message": SETUP["message"],
            "tools": {"yt-dlp": ytdlp_version(), "ffmpeg": ffmpeg_version()}, "folder": folder_label(os.path.join(SAVE, "x")),
            "busy": busy(), "update": {"latest": UPDATE["latest"], "notes": UPDATE["notes"], "error": UPDATE["error"],
                                        "available": vtuple(UPDATE["latest"]) > vtuple(APP_VERSION), "self": can_self_update()}}


# ───────────────────────── the local door the hub page knocks on ─────────────────────────

class Handler(BaseHTTPRequestHandler):
    server_version = "ContentGrabber/" + APP_VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _origin(self):
        return self.headers.get("Origin") or ""

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        o = self._origin()
        if o in ORIGINS:
            self.send_header("Access-Control-Allow-Origin", o)
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Vary", "Origin")
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _allowed(self, write):
        """Only this Mac, and only the Studio Hub's pages. A stray website cannot make the helper download anything."""
        if (self.headers.get("Host") or "").lower() not in ("localhost:%d" % PORT, "127.0.0.1:%d" % PORT):
            return False
        o = self._origin()
        if o:
            return o in ORIGINS
        return not write            # no Origin: a person or script on this Mac itself; reading is fine

    def do_OPTIONS(self):
        self.send_response(204)
        o = self._origin()
        if o in ORIGINS:
            self.send_header("Access-Control-Allow-Origin", o)
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Max-Age", "600")
            self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if not self._allowed(False):
            return self._send(403, {"error": "not allowed"})
        if path == "/api/status":
            return self._send(200, status())
        if path == "/api/jobs":
            with LOCK:
                jobs = [public(JOBS[i]) for i in reversed(ORDER)][:KEEP]
            return self._send(200, {"jobs": jobs, "status": status()})
        if path == "/":
            return self._send(200, ("<!doctype html><meta charset=utf-8><title>Content Grabber helper</title><body style='font:16px -apple-system;margin:15vh auto;max-width:34em;padding:0 20px;background:#0C0D0E;color:#F2F3F3'>"
                                    "<h1 style='font-size:22px'>Content Grabber helper is running (v%s)</h1><p style='color:#A3A9AD'>There is nothing to do on this page. "
                                    "Use it from the Studio Hub: <a style='color:#91ABA5' href='%s/content-grabber.html'>open Content Grabber</a>.</p>" % (APP_VERSION, HUB)).encode("utf-8"), "text/html; charset=utf-8")
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if not self._allowed(True) or "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._send(403, {"error": "not allowed"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(n, 1 << 16)).decode("utf-8") or "{}") if n else {}
        except Exception:
            return self._send(400, {"error": "bad request"})
        if path == "/api/download":
            links = split_links(body.get("links"))
            if not links:
                return self._send(200, {"jobs": [], "error": "No Instagram or YouTube link found in what you pasted. Paste the link to a reel, a Short or a YouTube video."})
            return self._send(200, {"jobs": [public(add_job(l)) for l in links[:20]], "error": "" if len(links) <= 20 else "Only the first 20 links were added."})
        if path == "/api/clip":
            try:
                if SETUP["state"] != "ready":
                    ensure_tools()
                return self._send(200, save_clips(body.get("code"), body.get("lengths") or [30, 45], body.get("title") or "", body.get("artist") or ""))
            except UserError as e:
                return self._send(200, {"ok": False, "error": e.text})
            except Exception as e:
                log("clip crashed: %r" % e)
                return self._send(200, {"ok": False, "error": "Something went wrong while saving the MP3s: %s. Try again. If it keeps happening, tell Daniel." % str(e)[:200]})
        if path == "/api/reveal" and body.get("which") == "clip":
            paths = [x for x in CLIPS.get(str(body.get("id") or ""), []) if os.path.exists(x)]
            if not paths:
                return self._send(200, {"ok": False, "error": "Those files are no longer where they were saved. They may have been moved or deleted."})
            subprocess.Popen(["/usr/bin/open", "-R", paths[-1]])
            return self._send(200, {"ok": True})
        if path == "/api/reveal":
            job = JOBS.get(str(body.get("id") or ""))
            part = ((job or {}).get("result") or {}).get("video" if body.get("which") == "video" else "audio") or {}
            p = part.get("path")
            if not p or not os.path.exists(p):
                return self._send(200, {"ok": False, "error": "That file is no longer where it was saved. It may have been moved or deleted."})
            subprocess.Popen(["/usr/bin/open", "-R", p])
            return self._send(200, {"ok": True})
        if path == "/api/resolve":
            try:
                return self._send(200, (resolve_video if body.get("want") == "video" else resolve_meta)(body.get("link")))
            except UserError as e:
                return self._send(200, {"ok": False, "error": {"kind": e.kind, "text": e.text}})
            except Exception:
                return self._send(200, {"ok": False, "error": {"kind": "unknown", "text": "Could not read that Instagram link. Try again in a minute."}})
        if path == "/api/clear":
            with LOCK:
                for i in [i for i in ORDER if JOBS[i]["status"] in ("done", "failed") and (not body.get("id") or body.get("id") == i)]:
                    ORDER.remove(i)
                    JOBS.pop(i, None)
            save_history()
            return self._send(200, {"ok": True})
        if path == "/api/update":
            threading.Thread(target=check_update, daemon=True).start()
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "not found"})


# ───────────────────────── War Room: what a public Instagram post is, and a reel's playable address ─────────────────────────

CTX_RE = re.compile(r'"contextJSON":"((?:[^"\\]|\\.)*)"')


def _expires(url):
    try:
        return int((urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("oe") or ["0"])[0], 16)
    except ValueError:
        return 0


def resolve_meta(link):
    """The post's public embed page: who posted it, the caption, a still, and each slide of a carousel. About a second."""
    p = parse_link(link)
    if p.get("site") != "Instagram":
        raise UserError("notlink", "The War Room shows Instagram links only.")
    out = {"ok": True, "code": p["code"], "url": p["url"], "kind": "reel" if p["kind"] == "reel" else "post",
           "handle": "", "caption": "", "thumb": "", "seconds": 0, "slides": []}
    try:
        page = http_bytes("https://www.instagram.com/p/%s/embed/captioned/" % p["code"],
                          {"User-Agent": BROWSER_UA, "Accept": "text/html,application/xhtml+xml", "Accept-Language": "en-US,en;q=0.9"},
                          timeout=15, limit=4 << 20).decode("utf-8", "ignore")
        m = CTX_RE.search(page)
        sm = ((json.loads(json.loads('"' + m.group(1) + '"')).get("gql_data") or {}).get("shortcode_media") or {}) if m else {}
    except Exception:
        sm = {}
    if sm:
        kids = [e.get("node") or {} for e in ((sm.get("edge_sidecar_to_children") or {}).get("edges") or [])]
        cap = ((sm.get("edge_media_to_caption") or {}).get("edges") or [{}])[0].get("node", {}).get("text", "")
        out.update(kind="reel" if sm.get("is_video") else "post", handle=(sm.get("owner") or {}).get("username") or "",
                   caption=str(cap)[:600], thumb=sm.get("display_url") or "", seconds=round(float(sm.get("video_duration") or 0)),
                   slides=[k.get("display_url") for k in (kids or [sm]) if k.get("display_url")][:20] if not sm.get("is_video") else [])
    return out


def resolve_video(link):
    """The address of the reel's ready-made video file, straight from Instagram. Nothing is saved on this Mac."""
    p = parse_link(link)
    if p.get("site") != "Instagram":
        raise UserError("notlink", "The War Room shows Instagram links only.")
    try:
        r = run_ytdlp(["-g", "-f", "b[ext=mp4]/b", "--no-warnings", "--no-playlist", "--socket-timeout", "15", "--retries", "1", p["url"]], timeout=45)
    except subprocess.TimeoutExpired:
        raise UserError("network", "Instagram took too long to answer. Try again in a minute.")
    url = next((l.strip() for l in r.stdout.splitlines() if l.strip().startswith("https://")), "")
    if not url:
        raise classify(r.stderr)
    return {"ok": True, "code": p["code"], "video": url, "expires": _expires(url)}


# ───────────────────────── install, uninstall, run ─────────────────────────

PLIST_XML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>%(label)s</string>
  <key>ProgramArguments</key>
  <array>
    <string>%(py)s</string>
    <string>-u</string>
    <string>%(script)s</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>%(logs)s/helper.log</string>
  <key>StandardErrorPath</key><string>%(logs)s/helper.log</string>
</dict>
</plist>
"""


def xml_escape(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def answering():
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/status" % PORT, timeout=3) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def launchctl(*args):
    return subprocess.run(["/bin/launchctl"] + list(args), capture_output=True, text=True)


def stop_agent():
    launchctl("bootout", "gui/%d/%s" % (os.getuid(), LABEL))
    for _ in range(20):
        if not answering():
            return
        time.sleep(0.5)


def install():
    say = lambda m: print(m, flush=True)
    say("Installing %s %s…" % (APP_NAME, APP_VERSION))
    os.makedirs(os.path.join(DATA, "logs"), exist_ok=True)
    os.makedirs(os.path.join(DATA, "tmp"), exist_ok=True)
    man = json.loads(base_read("version.json").decode("utf-8"))
    write_atomic(os.path.join(HERE, "version.json"), json.dumps(man, indent=1).encode("utf-8"))
    ensure_tools(man, say)
    say("Converter: FFmpeg %s    Instagram fetcher: yt-dlp %s" % (ffmpeg_version(), ytdlp_version()))
    stop_agent()
    write_atomic(PLIST, (PLIST_XML % {"label": LABEL, "py": PY, "script": xml_escape(os.path.join(HERE, "server.py")),
                                      "logs": xml_escape(os.path.join(DATA, "logs"))}).encode("utf-8"))
    r = launchctl("bootstrap", "gui/%d" % os.getuid(), PLIST)
    if r.returncode != 0:
        launchctl("load", "-w", PLIST)
    for _ in range(40):
        st = answering()
        if st and st.get("app") == "content-grabber":
            say("")
            say("Done. Content Grabber %s is running and will start by itself whenever this Mac starts." % st.get("version"))
            say("You can close this window. Opening Content Grabber in your browser…")
            if not os.environ.get("IGDL_NO_OPEN"):
                subprocess.run(["/usr/bin/open", HUB + "/content-grabber.html"])
            return 0
        time.sleep(0.5)
    say("Installed, but the helper did not answer. Send Daniel the last lines of: %s/logs/helper.log" % DATA)
    return 1


def uninstall():
    stop_agent()
    for p in (PLIST,):
        if os.path.exists(p):
            os.remove(p)
    print("Content Grabber is stopped and will no longer start with this Mac.")
    print("To remove its files too, drag this folder to the Trash: %s" % HERE)
    return 0


def serve():
    for d in (os.path.join(DATA, "logs"), os.path.join(DATA, "tmp")):
        os.makedirs(d, exist_ok=True)
    shutil.rmtree(os.path.join(DATA, "tmp"), ignore_errors=True)
    os.makedirs(os.path.join(DATA, "tmp"), exist_ok=True)
    logf = os.path.join(DATA, "logs", "helper.log")
    try:
        if os.path.getsize(logf) > 1 << 20:       # keep the log small: the last 200 KB is plenty
            with open(logf, "rb") as f:
                f.seek(-200 << 10, 2)
                tail = f.read()
            with open(logf, "wb") as f:
                f.write(tail)
    except OSError:
        pass
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError as e:
        log("port %d is already in use (%s): another copy is probably running. Leaving it to that one." % (PORT, e))
        time.sleep(20)
        return 0
    srv.daemon_threads = True
    load_history()
    threading.Thread(target=ensure_tools_bg, daemon=True).start()
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=updater, daemon=True).start()
    log("%s %s listening on 127.0.0.1:%d, saving to %s" % (APP_NAME, APP_VERSION, PORT, SAVE))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def main(argv):
    if "--install" in argv:
        return install()
    if "--uninstall" in argv:
        return uninstall()
    if "--status" in argv:
        print(json.dumps({"running": answering(), "version": APP_VERSION, "ffmpeg": ffmpeg_version(), "yt-dlp": ytdlp_version(), "app": HERE}, indent=1))
        return 0
    if "--get" in argv:
        os.makedirs(os.path.join(DATA, "tmp"), exist_ok=True)
        try:
            out = download(argv[argv.index("--get") + 1], lambda label, pct: print("%3d%% %s" % (pct, label), flush=True))
        except UserError as e:
            print("FAILED (%s): %s" % (e.kind, e.text))
            return 2
        print(json.dumps(out, indent=1))
        return 0
    return serve()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
