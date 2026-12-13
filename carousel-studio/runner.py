#!/usr/bin/env python3
"""Carousel Studio runner: works the hub's carousel queue on the studio Mac (the M3).

    /usr/bin/python3 carousel-studio/runner.py            # Firestore (needs the service account key in Settings)
    /usr/bin/python3 carousel-studio/runner.py --local    # local test database, serves the hub page too
    /usr/bin/python3 carousel-studio/runner.py import <client> "<Split Carousels folder>"

Settings page: http://localhost:8767 (keys go to the Keychain, never to the repo).
"""
import argparse
import base64
import datetime as dt
import glob
import http.server
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(HERE, "engine"))
sys.path.insert(0, HERE)
import store as ST  # noqa: E402

VERSION = "1.1"
PORT = int(os.environ.get("CAROUSEL_STUDIO_PORT", "8767"))
DATA = os.environ.get("CAROUSEL_STUDIO_DATA") or os.path.expanduser("~/Library/Application Support/Anomaly Studio Hub/carousel-studio")
KC = "anomaly-studio-hub.carousel-studio"
DEFAULT_CFG = {"workdir": os.path.expanduser("~/Movies/Carousel Studio"), "mac": os.uname().nodename,
               "keep_days": 7, "cap_gb": 150, "min_free_gb": 50, "slack_quiet_s": 180, "bar_total": 7.0}
OWNERS = ["daniel@anomalycreativestudio.com", "info@anomalycreativestudio.com"]
APPROVERS = OWNERS + ["tyler@anomalycreativestudio.com"]

LOG = []
STATE = {"job": None, "started": time.time(), "last_beat": 0}
UPLOAD_LOCK = threading.Lock()       # one upload at a time
FINISHED = ("ready", "complete", "archived")   # video statuses after the studio Mac is done with it
def log(msg):
    line = "%s %s" % (time.strftime("%H:%M:%S"), msg)
    LOG.append(line)
    del LOG[:-300]
    print(line, flush=True)


# ---------------------------------------------------------------- settings
def kc_get(key):
    r = subprocess.run(["security", "find-generic-password", "-s", KC, "-a", key, "-w"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def kc_set(key, value):
    subprocess.run(["security", "delete-generic-password", "-s", KC, "-a", key], capture_output=True)
    if value:
        subprocess.run(["security", "add-generic-password", "-s", KC, "-a", key, "-w", value], check=True, capture_output=True)


def cfg():
    os.makedirs(DATA, exist_ok=True)
    p = os.path.join(DATA, "config.json")
    c = dict(DEFAULT_CFG)
    if os.path.exists(p):
        c.update(json.load(open(p)))
    return c


def save_cfg(c):
    json.dump(c, open(os.path.join(DATA, "config.json"), "w"), indent=1)


def studio_connections():
    """Studio Connections (Studio Hub → gear → Connections) on this Mac, or None. Its keys win over the
    ones on this runner's settings page, which stay as a fallback."""
    d = os.environ.get("STUDIO_CONNECTIONS_DIR") or os.path.expanduser("~/Applications/Studio Connections")
    if not os.path.exists(os.path.join(d, "connections.py")):
        return None
    if d not in sys.path:
        sys.path.insert(0, d)
    try:
        import connections
        return connections if connections.installed() else None
    except Exception:  # noqa
        return None


def secret(shared_name, local_name):
    sc = studio_connections()
    return (sc and sc.secret(shared_name)) or kc_get(local_name)


def frameio():
    sys.path.insert(0, os.path.join(REPO, "mls-studio"))
    import server as mls  # Frame.io through the hub's shared connection (this Mac's studio key)
    return mls.FrameIO(mls.get_config())


def studio():
    """The Studio Hub's shared Slack + Frame.io connection (shared-connection/README.md)."""
    d = os.path.join(REPO, "shared-connection")
    if d not in sys.path:
        sys.path.insert(0, d)
    import studio_connect
    studio_connect.APP = "carousel-studio"
    return studio_connect


def studio_connected():
    try:
        return bool(studio().studio_key())
    except Exception:  # noqa
        return False


# ---------------------------------------------------------------- helpers
def stamp():
    return ST.now_ms()


def data_url(jpg_bytes):
    return "data:image/jpeg;base64," + base64.b64encode(jpg_bytes).decode()


def safe(name):
    return re.sub(r"[^A-Za-z0-9 ._()-]+", "_", name).strip() or "video"


def month_name(when=None):
    return (when or dt.date.today()).strftime("%B %Y")


class Runner:
    def __init__(self, local=False, stub=False):
        self.local = local
        self.c = cfg()
        os.environ["CAROUSEL_CACHE"] = os.path.join(self.c["workdir"], ".cache")
        self.stub = stub
        sc = None if local else studio_connections()
        shared_refresh = sc.secret("firebase_refresh") if sc else None
        refresh = "" if local else (shared_refresh or kc_get("firebase_refresh"))
        sa = "" if local else kc_get("firestore_sa")
        if refresh:
            save = (lambda t: sc.kc_set("firebase_refresh", t)) if shared_refresh else (lambda t: kc_set("firebase_refresh", t))
            self.db = ST.FirestoreUserStore(refresh, save)
            self.mode = "firestore"
        elif sa:
            self.db = ST.FirestoreStore(sa)
            self.mode = "firestore"
        else:
            self.db = ST.LocalStore(os.path.join(DATA, "localdb"))
            self.mode = "local"
        self.refresh_keys()
        self.stop = False
        self._last = {}

    def refresh_keys(self):
        """Keys can change from the hub (Connections) while the runner is running."""
        self.api_key = "" if self.stub else secret("anthropic_api_key", "anthropic_key")
        self.ensure_studio_key()

    def ensure_studio_key(self):
        """Slack and Frame.io go through the hub's shared connection. The first time, this Mac trades its own
        hub sign-in for a studio key (kept in the Keychain); after that there is nothing to do."""
        self.slack_ready = studio_connected()
        if self.slack_ready or self.local or not isinstance(self.db, ST.FirestoreUserStore):
            return
        if time.time() - getattr(self, "_enroll_tried", 0) < 300:
            return
        self._enroll_tried = time.time()
        try:
            sc = studio()
            req = urllib.request.Request(sc.BASE + "/connect/enroll", data=json.dumps({"mac": self.c["mac"], "app": "carousel-studio"}).encode(),
                                         headers={"Authorization": "Bearer " + self.db.token(), "Content-Type": "application/json",
                                                  "X-Studio-App": "carousel-studio", "User-Agent": sc.UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                res = json.load(r)
            sc.save_key(res["key"])
            self.slack_ready = True
            log("connected this Mac to the studio's shared Slack and Frame.io")
        except Exception as e:  # noqa
            log("couldn't connect to the studio's shared Slack and Frame.io yet: %s" % e)

    # ---------------------------------------------------------- store shortcuts
    def vset(self, vid, **f):
        f["updatedAt"] = stamp()
        self.db.update("carouselVideos/" + vid, f)

    def cset(self, cid, **f):
        f["updatedAt"] = stamp()
        self.db.update("carousels/" + cid, f)

    def client(self, key):
        c = self.db.get("carouselClients/" + key)
        if not c:
            raise RuntimeError("No client config for " + key)
        return c

    def seed(self):
        seeds = json.load(open(os.path.join(HERE, "seed-clients.json")))
        for k, v in seeds.items():
            if not self.db.get("carouselClients/" + k):
                v = dict(v, createdAt=stamp(), updatedAt=stamp())
                self.db.set("carouselClients/" + k, v)
                log("seeded client " + k)
        if not self.db.get("carouselSettings/access"):
            self.db.set("carouselSettings/access", {"approvers": APPROVERS, "updatedAt": stamp()})

    # ---------------------------------------------------------- main loop
    def heartbeat(self, force=False):
        if not force and time.time() - STATE["last_beat"] < 20:
            return
        STATE["last_beat"] = time.time()
        self.refresh_keys()
        wd = self.c["workdir"]
        try:
            du = shutil.disk_usage(wd if os.path.exists(wd) else os.path.expanduser("~"))
            free = round(du.free / 1e9, 1)
        except OSError:
            free = None
        queued = len(self.db.query("carouselJobs", "status", "queued"))
        self.db.set("carouselRunner/status", {
            "at": stamp(), "mac": self.c["mac"], "version": VERSION, "mode": self.mode,
            "job": STATE["job"], "queued": queued, "freeGb": free, "usedGb": round(folder_size(wd) / 1e9, 1),
            "claude": bool(self.api_key), "slack": bool(self.slack_ready), "log": LOG[-40:]}, merge=False)

    def recover(self):
        """Jobs this Mac was in the middle of when it stopped (restart, update, crash): put them back at
        the front of the line once or twice; after that, mark them failed so a crash can't repeat forever."""
        waiting = {j.get("videoId") for _, j in self.db.query("carouselJobs", "status", "queued") if j.get("type") in HEAVY_JOBS}
        for jid, job in self.db.query("carouselJobs", "status", "running"):
            if job.get("mac") not in (None, self.c["mac"]):
                continue
            tries = int(job.get("restarts") or 0) + 1
            vid, cid = job.get("videoId"), job.get("carouselId")
            if vid and job.get("type") in HEAVY_JOBS and vid in waiting:
                # someone already started this video again from the hub
                self.db.update("carouselJobs/" + jid, {"status": "done", "finishedAt": stamp(), "result": {"replaced": True}})
                continue
            if job.get("type") == "upload":     # handled with the 'uploading' carousels below
                self.db.update("carouselJobs/" + jid, {"status": "error", "finishedAt": stamp(), "error": "Interrupted by a restart"})
                continue
            if tries <= 2:
                self.db.update("carouselJobs/" + jid, {"status": "queued", "restarts": tries, "order": 0})
                log("picking up %s %s again after a restart" % (job.get("type"), vid or cid or ""))
                if vid and job.get("type") in HEAVY_JOBS:
                    self.vset(vid, status="queued", step="Starting again: the studio Mac restarted", pct=0, error=None)
            else:
                msg = "Stopped twice when the studio Mac restarted. Press Try again."
                self.db.update("carouselJobs/" + jid, {"status": "error", "finishedAt": stamp(), "error": msg})
                if vid and job.get("type") in HEAVY_JOBS:
                    self.vset(vid, status="error", error=msg, step="")
                if cid and job.get("type") in ("render", "rescue", "upload"):
                    self.cset(cid, status="error", error=msg)
        # an upload cut off halfway may have left some slides in Frame.io: never redo it on its own
        for cid, c in self.db.query("carousels", "status", "uploading"):
            self.cset(cid, status="approved", error="The upload was interrupted when the studio Mac restarted. "
                                                    "Check the Frame.io folder, then press Retry upload.")

    def name_pending(self):
        """Pasted links arrive as 'Frame.io video' / 'YouTube <id>'. Look up the real name right away (not
        when the video's turn comes), so the line on the Start screen is easy to read and sort."""
        for vid, v in self.db.list("carouselVideos"):
            if v.get("named") or v.get("status") in FINISHED + ("error", "cancelled"):
                continue
            src = v.get("source") or {}
            title = None
            try:
                if src.get("kind") == "youtube":
                    title = youtube_title(src["url"])
                elif src.get("kind") == "frameio":
                    title = src.get("name") or self.fio_file(frameio(), src["fileId"])[1].get("name")
            except Exception as e:  # noqa: a bad link fails properly when the video's turn comes
                log("couldn't look up the name of %s: %s" % (vid, e))
            f = {"named": True}
            if title:
                f["title"] = title
            self.db.update("carouselVideos/" + vid, f)

    def namer(self):
        while not self.stop:
            try:
                self.name_pending()
            except Exception as e:  # noqa
                log("name lookup: %s" % e)
            time.sleep(6)

    def beater(self):
        """Tell the hub this Mac is alive every 20 s, also in the middle of a long job (finding stories can take
        several minutes); otherwise the hub shows the Mac offline while it's working."""
        while not self.stop:
            try:
                self.heartbeat()
            except Exception as e:  # noqa
                log("heartbeat: %s" % e)
            time.sleep(5)

    # ---------------------------------------------------------- downloads (their own lane)
    def courier(self):
        """Download buttons in the hub. Copying finished slides is light, so it runs beside the job line and
        never waits behind a whole video. The copies leave Firestore again after DL_KEEP_MS."""
        last_sweep = 0
        while not self.stop:
            try:
                for jid, job in sorted(self.db.query("carouselJobs", "status", "queued"), key=lambda x: x[1].get("createdAt") or 0):
                    if job.get("type") == "download":
                        self.run_download(jid, job)
                if time.time() - last_sweep > 300:
                    last_sweep = time.time()
                    self.sweep_downloads()
            except Exception as e:  # noqa
                log("downloads: %s" % e)
            time.sleep(2)

    def run_download(self, jid, job):
        self.db.update("carouselJobs/" + jid, {"status": "running", "startedAt": stamp(), "mac": self.c["mac"]})
        try:
            res = self.job_download(jid, job)
            self.db.update("carouselJobs/" + jid, {"status": "done", "finishedAt": stamp(), "result": res})
        except Exception as e:  # noqa
            log("download failed: %s" % e)
            self.drop_download(jid, job.get("carouselId"))
            self.db.update("carouselJobs/" + jid, {"status": "error", "finishedAt": stamp(), "error": plain_error(e)[:500]})

    def job_download(self, jid, job):
        """The carousel's rendered files, exactly as they upload to Frame.io, in pieces small enough for
        Firestore documents: carousels/<id>/download/<job>_<file>_<piece>."""
        import pipeline as P
        cid = job["carouselId"]
        c = self.db.get("carousels/" + cid) or {}
        if c.get("status") in ("framing", "rendering"):
            raise RuntimeError("Still rendering. Try again when it's done.")
        files = [os.path.join(c.get("localDir") or "", f) for f in c.get("files") or []]
        if not files or not all(os.path.exists(f) for f in files):
            raise RuntimeError("The full-size slides aren't on the studio Mac any more.")
        out = []
        for n, f in enumerate(files):
            b = base64.b64encode(open(f, "rb").read()).decode()
            parts = [b[i:i + DL_PART] for i in range(0, len(b), DL_PART)] or [""]
            for k, part in enumerate(parts):
                self.db.set("carousels/%s/download/%s_%03d_%02d" % (cid, jid, n, k), {"job": jid, "data": part, "at": stamp()})
            out.append({"name": os.path.basename(f), "parts": len(parts), "size": os.path.getsize(f)})
        return {"files": out, "folder": P.topic_title(c.get("topic") or "carousel"), "hash": c.get("hash") or ""}

    def drop_download(self, jid, cid):
        if not cid:
            return
        for pid, _ in self.db.list("carousels/%s/download" % cid):
            if pid.startswith(jid + "_"):
                self.db.delete("carousels/%s/download/%s" % (cid, pid))

    def sweep_downloads(self):
        for jid, job in self.db.query("carouselJobs", "type", "download"):
            if job.get("cleared") or job.get("status") not in ("done", "error"):
                continue
            if stamp() - (job.get("finishedAt") or 0) > DL_KEEP_MS:
                self.drop_download(jid, job.get("carouselId"))
                self.db.update("carouselJobs/" + jid, {"cleared": True})

    def loop(self):
        self.seed()
        try:
            self.recover()
        except Exception as e:  # noqa
            log("couldn't check for interrupted jobs: %s" % e)
        threading.Thread(target=self.namer, daemon=True).start()
        self.heartbeat(True)
        threading.Thread(target=self.beater, daemon=True).start()
        threading.Thread(target=self.courier, daemon=True).start()
        log("runner %s on %s, %s store, workdir %s" % (VERSION, self.c["mac"], self.mode, self.c["workdir"]))
        while not self.stop:
            try:
                self.heartbeat()
                # uploads are light: approved carousels go out between videos, not after the whole line
                self.sweep_approved()
                self.flush_slack()
                self.periodic("cancelled", 15, self.clear_cancelled)
                job = self.next_job()
                if job:
                    self.run_job(*job)
                    continue
                self.periodic("cleanup", 3600, self.cleanup)
            except Exception as e:  # noqa
                log("loop error: %s" % e)
                traceback.print_exc()
            time.sleep(2)

    def periodic(self, name, every, fn):
        if time.time() - self._last.get(name, 0) >= every:
            self._last[name] = time.time()
            fn()

    def next_job(self):
        """One job at a time, never two. Quick jobs (re-renders, folder lists, uploads) go first; whole videos
        wait in line in the order the hub's Start screen shows (drag to reorder sets `order`; otherwise oldest first)."""
        q = [x for x in self.db.query("carouselJobs", "status", "queued") if x[1].get("type") not in LANE_JOBS]
        if not q:
            return None
        q.sort(key=job_sort_key)
        for jid, job in q:
            # look again right before starting: someone may have just removed it from the queue in the hub
            cur = self.db.get("carouselJobs/" + jid) or {}
            if cur.get("status") != "queued":
                continue
            self.db.update("carouselJobs/" + jid, {"status": "running", "startedAt": stamp(), "mac": self.c["mac"]})
            return jid, cur
        return None

    def clear_cancelled(self):
        """Videos someone removed from the queue in the hub (✕ in Up next): the job is 'cancelled' and the video
        hidden. Clear the video's record and anything it left on this Mac. A video removed while waiting after the
        client tag may already be downloaded; it never has carousels yet, and one that does is left alone."""
        for jid, job in self.db.query("carouselJobs", "status", "cancelled"):
            if job.get("cleared"):
                continue
            vid = job.get("videoId")
            v = self.db.get("carouselVideos/" + vid) if vid else None
            if v and v.get("status") == "cancelled" and not self.db.query("carousels", "videoId", vid):
                for did, _ in self.db.list("carouselVideos/%s/transcript" % vid):
                    self.db.delete("carouselVideos/%s/transcript/%s" % (vid, did))
                if self.delete_source(vid, v, "removed from the queue by %s" % (job.get("cancelledBy") or "someone")):
                    self.storage_report()
                self.db.delete("carouselVideos/" + vid)
                log("removed from the queue: %s (by %s)" % (v.get("title") or vid, job.get("cancelledBy")))
            self.db.update("carouselJobs/" + jid, {"cleared": True})

    def run_job(self, jid, job):
        STATE["job"] = {"id": jid, "type": job.get("type"), "videoId": job.get("videoId"), "carouselId": job.get("carouselId")}
        self.heartbeat(True)
        log("job %s %s" % (job.get("type"), job.get("videoId") or job.get("carouselId") or job.get("client") or ""))
        try:
            fn = getattr(self, "job_" + (job.get("type") or ""), None)
            if not fn:
                raise RuntimeError("unknown job type %r" % job.get("type"))
            res = fn(job) or {}
            self.db.update("carouselJobs/" + jid, {"status": "done", "finishedAt": stamp(), "result": res})
        except Exception as e:  # noqa
            log("job failed: " + (str(e) or e.__class__.__name__))
            msg = plain_error(e)
            traceback.print_exc()
            self.db.update("carouselJobs/" + jid, {"status": "error", "finishedAt": stamp(), "error": msg[:500]})
            if job.get("videoId") and job.get("type") in ("process", "resume"):
                self.vset(job["videoId"], status="error", error=msg[:500], step="")
            if job.get("carouselId") and job.get("type") in ("render", "rescue", "upload"):
                self.cset(job["carouselId"], status="error", error=msg[:500])
        finally:
            STATE["job"] = None
            self.heartbeat(True)

    # ---------------------------------------------------------- video pipeline
    def video_dir(self, client_cfg):
        d = os.path.join(self.c["workdir"], client_cfg.get("folder") or client_cfg["name"])
        os.makedirs(os.path.join(d, "source"), exist_ok=True)
        return d

    def ingest(self, vid, v, ccfg):
        src = v.get("source") or {}
        kind = src.get("kind")
        if kind == "local":
            if not os.path.exists(src["path"]):
                raise RuntimeError("The video isn't on this Mac: " + src["path"])
            return src["path"], None
        dest_dir = os.path.join(self.video_dir(ccfg), "source")
        if kind == "frameio":
            fio = frameio()
            if src.get("accountId"):
                f = fio.unwrap(fio.call("GET", "/accounts/%s/files/%s?include=media_links.original" % (src["accountId"], src["fileId"])))
            else:                                    # a pasted link: find the file (or the newest in its version stack)
                acct, f = self.fio_file(fio, src["fileId"])
                if not (f.get("media_type") or "").startswith("video"):
                    raise RuntimeError("That Frame.io link is %s, not a video." % (f.get("name") or "a file"))
                src = dict(src, accountId=acct, fileId=f["id"], name=f.get("name"))
                self.vset(vid, source=src, title=f.get("name") or v.get("title"))
            url = ((f.get("media_links") or {}).get("original") or {}).get("download_url")
            if not url:
                raise RuntimeError("Frame.io has no download link for this file yet (still processing?)")
            path = os.path.join(dest_dir, safe(f["name"]))
            size = int(f.get("file_size") or 0)
            if os.path.exists(path) and (not size or os.path.getsize(path) == size):
                return path, None
            self.room_for(size)
            self.vset(vid, status="downloading", step="Downloading from Frame.io", pct=0)
            part = path + ".part"
            try:
                # Frame.io's file server refuses Python's default User-Agent (403)
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh) CarouselStudio/" + VERSION})
                with urllib.request.urlopen(req, timeout=600) as r, open(part, "wb") as fh:
                    got, last = 0, 0
                    while True:
                        chunk = r.read(8 << 20)
                        if not chunk:
                            break
                        fh.write(chunk)
                        got += len(chunk)
                        if size and time.time() - last > 5:
                            last = time.time()
                            self.vset(vid, pct=round(100 * got / size), step="Downloading from Frame.io, %d of %d MB" % (got >> 20, size >> 20))
                os.replace(part, path)
            finally:
                if os.path.exists(part):
                    os.remove(part)          # half-finished downloads never stay
            return path, None
        if kind == "youtube":
            ytdlp = shutil.which("yt-dlp") or os.path.expanduser("~/.local/bin/yt-dlp")
            vid_tpl = os.path.join(dest_dir, "%(title).80s [%(id)s].video.%(ext)s")
            aud_tpl = os.path.join(dest_dir, "%(title).80s [%(id)s].audio.%(ext)s")
            extra = []
            deno = os.path.expanduser("~/.local/bin/deno")
            if os.path.exists(deno):
                extra = ["--js-runtimes", "deno:" + deno]
            self.vset(vid, status="downloading", step="Downloading from YouTube", pct=0)
            def fetch(fmt, tpl, kind):
                # yt-dlp says where the file ended up (also when it was already downloaded). Never guess from
                # "the newest file": the transcript and scan files saved next to it are newer, and another
                # video of the same client could be too.
                r = subprocess.run([ytdlp, *extra, "-f", fmt, "-o", tpl, "--print", "after_move:filepath", src["url"]],
                                   check=True, capture_output=True, text=True)
                said = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
                if said and os.path.exists(said[-1]):
                    return said[-1]
                vid_id = youtube_id(src["url"])
                hits = [p for p in glob.glob(os.path.join(dest_dir, "*.%s.*" % kind))
                        if p.lower().endswith(MEDIA_EXT) and (not vid_id or "[%s]" % vid_id in p)]
                if not hits:
                    raise RuntimeError("The YouTube %s download didn't produce a file." % kind)
                return max(hits, key=os.path.getmtime)
            video = fetch("bv*[vcodec^=avc1][ext=mp4]", vid_tpl, "video")
            audio = fetch("ba", aud_tpl, "audio")
            return video, audio
        raise RuntimeError("unknown source kind %r" % kind)

    def job_process(self, job):
        import pipeline as P
        import scan as S
        import faces as F
        vid = job["videoId"]
        v = self.db.get("carouselVideos/" + vid)
        ccfg = self.client(v["client"])
        path, audio = self.ingest(vid, v, ccfg)
        self.vset(vid, localPath=path, mac=self.c["mac"])
        # transcript (audio track for YouTube downloads, which come without sound in the video file)
        t0 = time.time()

        def tprog(x):
            if time.time() - tprog.last > 5:
                tprog.last = time.time()
                el = time.time() - t0
                left = el / max(x, 0.01) - el
                self.vset(vid, status="transcribing", pct=round(100 * x), step="Transcribing, about %d min left" % max(1, round(left / 60)))
        tprog.last = 0
        self.vset(vid, status="transcribing", step="Transcribing", pct=0)
        tr_src = audio or path
        terms = list(ccfg.get("terms") or []) + sorted(set((ccfg.get("glossary") or {}).values()))
        tr = P.transcribe(tr_src, tprog, hotwords=terms[:40])
        if audio:
            shutil.copy(P.transcript_path(audio), P.transcript_path(path))
        self.save_transcript(vid, tr)
        # people and angles

        def sprog(x):
            if time.time() - sprog.last > 5:
                sprog.last = time.time()
                self.vset(vid, status="analysing", pct=round(100 * x), step="Finding people and camera angles")
        sprog.last = 0
        self.vset(vid, status="analysing", step="Finding people and camera angles", pct=0)
        data, _ = S.scan(path, progress=sprog)
        cast = self.cast_doc(path, data, ccfg, v.get("cast"))
        self.vset(vid, cast=cast, duration=data["duration"], layout=data["layout"], avoidText=data["avoid_text"])
        if len(cast["people"]) >= 2 and not any(p.get("role") == "client" for p in cast["people"]):
            self.vset(vid, status="needs_client", step="Who is the client?", pct=0)
            return {"waiting": "client tag"}
        return self.stories_and_frames(vid, path, data, tr, ccfg, cast)

    def job_resume(self, job):
        import pipeline as P
        import scan as S
        vid = job["videoId"]
        v = self.db.get("carouselVideos/" + vid)
        ccfg = self.client(v["client"])
        path = v["localPath"]
        data, _ = S.scan(path)
        tr = P.transcribe(path)
        self.remember_client_face(v["client"], data, v["cast"])
        return self.stories_and_frames(vid, path, data, tr, ccfg, v["cast"])

    def cast_doc(self, path, data, ccfg, old=None):
        import faces as F
        import cv2
        cap = cv2.VideoCapture(path)
        known = self.known_client_face(ccfg)
        people = []
        for p in data["people"]:
            best = next((f for f in data["faces"] if f.get("person") == p["id"] and f.get("frontal")), None)
            thumb = None
            if best:
                fr = F.grab(cap, best["t"])
                if fr is not None:
                    thumb = data_url(F.jpeg(F.face_crop(fr, best["box"], 2.0, 160)))
            role = None
            if len(data["people"]) == 1:
                role = "client"
            elif known is not None:
                import numpy as np
                if float(np.dot(np.array(p["centroid"], np.float32), known)) > 0.5:
                    role = "client"
            angles = []
            for a in p.get("angles", []):
                af = next((f for f in data["faces"] if f.get("angle") == a["id"]), None)
                at = None
                if af:
                    fr = F.grab(cap, af["t"])
                    if fr is not None:
                        at = data_url(F.jpeg(F.face_crop(fr, af["box"], 2.6, 160)))
                angles.append({"id": a["id"], "thumb": at, "zoom": a["zoom"]})
            people.append({"id": p["id"], "role": role, "thumb": thumb, "screen": p["screen"], "angles": angles})
        if any(x["role"] == "client" for x in people):
            for x in people:
                x["role"] = x["role"] or "host"
        return {"people": people, "layout": data["layout"], "tiles": data.get("tiles")}

    def known_client_face(self, ccfg):
        if ccfg.get("general"):   # a different person every video: always ask
            return None
        f = os.path.join(DATA, "faces", re.sub(r"\W+", "_", ccfg["name"]) + ".json")
        if os.path.exists(f):
            import numpy as np
            return np.array(json.load(open(f)), np.float32)
        return None

    def remember_client_face(self, client_key, data, cast):
        """Kept only on this Mac: lets the next video of the same client skip the 'who is the client' tap."""
        cid = next((p["id"] for p in cast["people"] if p.get("role") == "client"), None)
        p = next((x for x in data["people"] if x["id"] == cid), None)
        ccfg = self.client(client_key)
        if p and not ccfg.get("general"):
            os.makedirs(os.path.join(DATA, "faces"), exist_ok=True)
            json.dump(p["centroid"], open(os.path.join(DATA, "faces", re.sub(r"\W+", "_", ccfg["name"]) + ".json"), "w"))

    def names(self, ccfg, cast):
        out = {}
        for p in cast["people"]:
            out[p["id"]] = ccfg.get("talent") or ccfg["name"].split()[0] if p.get("role") == "client" else (p.get("name") or "Host")
        return out

    def save_transcript(self, vid, tr):
        segs = [{"s": s["start"], "e": s["end"], "t": s["text"]} for s in tr["segments"]]
        chunk, n, size = [], 0, 0
        for s in segs:
            chunk.append(s)
            size += len(s["t"]) + 40
            if size > 400_000:
                self.db.set("carouselVideos/%s/transcript/%03d" % (vid, n), {"segments": chunk})
                chunk, n, size = [], n + 1, 0
        if chunk or n == 0:
            self.db.set("carouselVideos/%s/transcript/%03d" % (vid, n), {"segments": chunk})
            n += 1
        self.vset(vid, transcriptChunks=n)

    def stories_and_frames(self, vid, path, data, tr, ccfg, cast):
        import pipeline as P
        import stories as SY
        import textcheck as T
        import render as R
        v = self.db.get("carouselVideos/" + vid)
        self.vet_angles(vid, v, path, data)
        names = self.names(ccfg, cast)
        labels = {}
        if len(cast["people"]) >= 2:
            self.vset(vid, status="analysing", step="Working out who says what", pct=0)
            labels = P.speaker_labels(path, data, tr, names, lambda x: self.vset(vid, pct=round(100 * x)))
        self.vset(vid, status="drafting", step="Finding and ranking stories", pct=0)
        existing = self.db.query("carousels", "videoId", vid)
        taken = [d.get("topic") for _, d in existing if d.get("status") not in ("missed", "skipped")]
        examples = [d for _, d in self.db.query("carouselLearning", "client", v["client"])]
        examples.sort(key=lambda d: d.get("at") or 0)
        if self.api_key:
            drafts, usage = SY.find_write_grade(self.api_key, ccfg, tr["segments"], P.cast_note(data, names),
                                                labels, examples, taken, log)
            self.vset(vid, usage={"in": sum(u["in"] for u in usage), "out": sum(u["out"] for u in usage),
                                  "cacheRead": sum(u["cache_read"] for u in usage), "calls": len(usage)})
        else:
            fixtures = [d for _, d in existing if d.get("imported")] or self.fixtures_for(path)
            if not fixtures:
                raise RuntimeError("No Claude API key on this Mac yet. Add it in the runner's Settings.")
            drafts = SY.stub_drafts(fixtures)
            log("no API key: using %d imported carousels as drafts" % len(drafts))
        look = R.merged_look(ccfg.get("look"))
        words = T.words_of(tr)
        made = []
        for d in drafts:
            report, lint = T.check_carousel(d["slides"], words, look, {"people": cast["people"]}, ccfg.get("glossary"))
            cut = len(d["slides"]) > SY.MAX_SLIDES
            if cut:
                d["slides"] = d["slides"][:SY.MAX_SLIDES]
            hard = hard_checks(report, lint, len(d["slides"]))
            if cut:
                hard.append("Cut to %d slides, Instagram's limit; check the ending still lands" % SY.MAX_SLIDES)
            sc = d["score"]
            # the bar is the average score alone (Daniel, 2026-12-05): 7.0 or more, no minimum per category
            passes = sc["total"] >= self.c["bar_total"] and not hard
            cid = "%s-%s" % (vid, P.topic_slug(d["topic"]))
            prev = self.db.get("carousels/" + cid)
            if prev and prev.get("status") in ("approved", "uploaded", "uploading"):
                continue
            doc = {"client": v["client"], "videoId": vid, "topic": P.topic_title(d["topic"]), "thread": d["thread"],
                   "score": sc, "reason": d.get("reason", ""), "slides": d["slides"],
                   "checks": {"accuracy": report, "lint": lint, "hard": hard},
                   "status": "kept" if passes else "missed", "createdAt": (prev or {}).get("createdAt") or stamp(),
                   "updatedAt": stamp(), "imported": bool((prev or {}).get("imported"))}
            self.db.set("carousels/" + cid, doc)
            made.append((cid, doc))
        made.sort(key=lambda x: -x[1]["score"]["total"])
        for rank, (cid, _) in enumerate(made, 1):
            self.cset(cid, rank=rank)
        kept = [(cid, d) for cid, d in made if d["status"] == "kept"]
        self.vset(vid, status="framing", step="Picking calm frames", pct=0, counts={"stories": len(made), "kept": len(kept)})
        for k, (cid, _) in enumerate(kept):
            self.frames_and_render(cid, path, data, ccfg, cast)
            self.vset(vid, pct=round(100 * (k + 1) / max(1, len(kept))), step="Picking frames and rendering, %d of %d" % (k + 1, len(kept)))
        self.vset(vid, status="ready", step="", pct=100, doneAt=stamp(), counts={"stories": len(made), "kept": len(kept), "review": len(kept)})
        return {"stories": len(made), "kept": len(kept)}

    def fixtures_for(self, path):
        """Test mode without a key: the carousels imported from the old tool for this same video."""
        out = []
        for vid, v in self.db.list("carouselVideos"):
            if v.get("imported") and v.get("localPath") == path:
                out += [d for _, d in self.db.query("carousels", "videoId", vid)]
        return out

    def frames_and_render(self, cid, path, data, ccfg, cast, only=None):
        """Pick frames (all panels, or only the listed '<slide>-<pos>' keys), run the face check, render."""
        import pipeline as P
        import faces as F
        import render as R
        import stories as SY
        c = self.db.get("carousels/" + cid)
        slides = c["slides"]
        names = self.names(ccfg, cast)
        self.cset(cid, status="framing")
        if only is None or only:
            keep = {}
            if only:
                for i, sl in enumerate(slides):
                    for pos in ("top", "bottom"):
                        if "%d-%s" % (i, pos) not in only:
                            keep["%d-%s" % (i, pos)] = sl[pos].get("frame")
            cands = P.make_frames(path, data, names, slides)
            if only:   # restore pins on panels that weren't asked to change
                for key, t in keep.items():
                    i, pos = key.split("-")
                    if t is not None:
                        slides[int(i)][pos]["frame"] = t
            for key, cs in cands.items():
                if only and key not in only:
                    continue
                self.db.set("carousels/%s/faces/%s" % (cid, key), {"cands": [
                    {k: x[k] for k in ("t", "score", "label", "ok", "person", "angle", "box")} | {"img": data_url(x["jpg"])}
                    for x in cs]})
        face_checks = []
        if self.api_key:
            try:
                # swap only panels the Mac picked just now: never override a face someone chose in the hub
                face_checks = self.panel_check(slides, path, data, ccfg, cands if (only is None or only) else None,
                                               swap=None if only is None else set(only))
            except Exception as e:  # noqa
                log("face check skipped: %s" % e)
        self.cset(cid, status="rendering", slides=slides)
        out = self.out_dir(ccfg, c)
        out_cfg = ccfg.get("output") or {}
        paths, pil = P.render(path, data, slides, ccfg.get("look"), out, c["topic"],
                              out_cfg.get("naming", "slug-nn"), out_cfg.get("fileType", "png"))
        for n, im in enumerate(pil):
            self.db.set("carousels/%s/previews/%02d" % (cid, n), {"img": data_url(F.jpeg_pil(im, (720, 900), 78))})
        checks = dict(c.get("checks") or {})
        checks["faces"] = [{"slide": i, "panel": pos, "ok": bool(sl[pos].get("face_ok")), "label": sl[pos].get("face_label", "")}
                           for i, sl in enumerate(slides) for pos in ("top", "bottom")]
        checks["claude"] = face_checks
        self.cset(cid, status="review", slides=slides, checks=checks, files=[os.path.basename(p) for p in paths],
                  localDir=out, slideCount=len(pil), hash=P.slides_hash(slides), approved=None, error=None)

    def panel_check(self, slides, path, data, ccfg, cands=None, rounds=2, swap=None):
        """Claude looks at every pinned panel as it will be cropped: calm face, and is there a gesture (pointing,
        counting, holding something up)? A gesture is fine on a frame from near its line, since it goes with the
        words; on a frame from elsewhere in the video it could contradict them, so that panel takes the next calm
        candidate and is looked at again. Returns the hub's checks.claude list."""
        import pipeline as P
        import render as R
        import faces as F
        import stories as SY
        import cv2
        cap = cv2.VideoCapture(path)
        ph = R.panel_height(R.merged_look(ccfg.get("look")))
        verdicts, tried = {}, {}
        todo = [(i, pos) for i, sl in enumerate(slides) for pos in ("top", "bottom")
                if sl[pos].get("frame") is not None and sl[pos].get("box")]
        for rnd in range(rounds):
            imgs, keys = [], []
            for i, pos in todo:
                try:
                    im = P._panel_image(cap, data, slides[i][pos], ph)
                except Exception:  # noqa: unreadable frame, skip the look
                    continue
                imgs.append(base64.b64encode(F.jpeg_pil(im, (480, int(480 * ph / R.W)), 78)).decode())
                keys.append((i, pos))
            if not imgs:
                break
            redo = []
            for r in SY.face_check(self.api_key, imgs):
                if not 0 <= r["index"] < len(keys):
                    continue
                i, pos = keys[r["index"]]
                p = slides[i][pos]
                clash = bool(r.get("gesture")) and not p.get("near", True)
                verdicts[(i, pos)] = {"slide": i, "panel": pos, "ok": bool(r["ok"]) and not clash,
                                      "issue": r["issue"] or ("Gesture from another moment" if clash else "")}
                # anything Claude turns down on a panel the Mac picked (framing, blink, a gesture from another
                # moment) takes the next good candidate and gets looked at again
                if not verdicts[(i, pos)]["ok"] and cands and rnd < rounds - 1 and (swap is None or "%d-%s" % (i, pos) in swap):
                    tried.setdefault((i, pos), set()).add(p["frame"])
                    used = [sl[q]["frame"] for sl in slides for q in ("top", "bottom") if sl[q].get("frame") is not None]
                    nxt = next((c for c in cands.get("%d-%s" % (i, pos), []) if c["ok"] and c["t"] not in tried[(i, pos)]
                                and all(abs(c["t"] - u) >= 4 for u in used)), None)
                    if nxt:
                        p.update({"frame": nxt["t"], "person": nxt["person"], "angle": nxt["angle"], "box": nxt["box"],
                                  "face_ok": nxt["ok"], "face_label": nxt["label"], "near": nxt.get("near", True)})
                        redo.append((i, pos))
            if redo:
                log("swapped %d frame(s) Claude turned down (framing, face or a gesture from another moment)" % len(redo))
            todo = redo
            if not todo:
                break
        return list(verdicts.values())

    def out_dir(self, ccfg, c):
        import pipeline as P
        v = self.db.get("carouselVideos/" + c["videoId"]) or {}
        vname = P.topic_slug(os.path.splitext(os.path.basename(v.get("localPath") or v.get("title") or "video"))[0])
        return os.path.join(self.video_dir(ccfg), vname, P.topic_slug(c["topic"]))

    def load_video(self, c):
        import pipeline as P
        import scan as S
        v = self.db.get("carouselVideos/" + c["videoId"])
        path = v.get("localPath")
        if not path or not os.path.exists(path):
            raise RuntimeError("The source video isn't on this Mac any more. Run the video again to download it.")
        data, _ = S.scan(path)
        self.vet_angles(c["videoId"], v, path, data)
        return v, path, data, P.transcribe(path)

    def vet_angles(self, vid, v, path, data):
        """Mark each camera angle usable or not (sets angle["usable"]). Claude looks once per video at two panels
        per angle, cropped exactly as the carousel would crop them, and turns down any camera where the person ends
        up small in a corner with a desk or paper filling the panel, plus writing, whiteboard and cutaway shots.
        (Judging the whole frame isn't enough: a seated desk shot looks fine until the crop hits the frame edge.)
        The answer is kept on the video. Without a key, or if the look fails, the scan's framing rule decides."""
        import scan as S
        import faces as F
        import stories as SY
        import pipeline as P
        import render as R
        import cv2
        seen = dict(v.get("angleOk") or {})
        key = lambda a: "crop:v%s:%s" % (S.SCAN_VERSION, a["id"])     # "crop:": earlier whole-frame answers don't count
        angles = [a for p in data.get("people", []) for a in p.get("angles", [])]
        todo = [a for a in angles if key(a) not in seen]
        if todo and self.api_key and len(angles) >= 2:
            try:
                cap = cv2.VideoCapture(path)
                ph = R.panel_height(R.merged_look(None))
                pairs, asked = [], []
                for a in todo:
                    fs = sorted((f for f in data.get("faces", []) if f.get("angle") == a["id"]), key=lambda f: f["t"])
                    shots = []
                    for f in [fs[len(fs) // 3], fs[2 * len(fs) // 3]] if fs else []:
                        try:
                            im = P._panel_image(cap, data, {"frame": f["t"], "box": f["box"], "person": f.get("person"), "angle": a["id"]}, ph)
                        except Exception:  # noqa: unreadable frame
                            continue
                        shots.append(base64.b64encode(F.jpeg_pil(im, (540, int(540 * ph / R.W)), 78)).decode())
                    if shots:
                        pairs.append(shots)
                        asked.append(a)
                if pairs:
                    for r in SY.angle_check(self.api_key, pairs):
                        if 0 <= r["index"] < len(asked):
                            seen[key(asked[r["index"]])] = {"ok": bool(r["ok"]), "issue": r.get("issue", "")}
                    self.vset(vid, angleOk=seen)
                    log("camera angles checked: %s" % ", ".join("%s %s" % (k.rsplit(":", 1)[1], "ok" if x["ok"] else "skip (%s)" % x["issue"])
                                                               for k, x in seen.items() if k.startswith("crop:")))
            except Exception as e:  # noqa: fall back to the framing rule
                log("camera angle check skipped: %s" % e)
        for a in angles:
            verdict = seen.get(key(a))
            a["usable"] = verdict["ok"] if verdict else a.get("framed", True)
        if angles and not any(a["usable"] for a in angles):
            for a in angles:              # never leave a video with nothing to pick from
                a["usable"] = True

    def job_render(self, job):
        """After an edit in the hub: re-check copy, re-pick frames where text changed or asked, render."""
        import textcheck as T
        import render as R
        cid = job["carouselId"]
        c = self.db.get("carousels/" + cid)
        v, path, data, tr = self.load_video(c)
        ccfg = self.client(c["client"])
        look = R.merged_look(ccfg.get("look"))
        report, lint = T.check_carousel(c["slides"], T.words_of(tr), look, {"people": v["cast"]["people"]}, ccfg.get("glossary"))
        checks = dict(c.get("checks") or {}, accuracy=report, lint=lint, hard=hard_checks(report, lint, len(c["slides"])))
        self.cset(cid, slides=c["slides"], checks=checks)
        reframe = job.get("reframe")       # list of '<slide>-<pos>' or None for frames-only
        self.frames_and_render(cid, path, data, ccfg, v["cast"], only=reframe if reframe else [])
        return {"rendered": cid}

    def job_grade(self, job):
        """Rate carousels that have no score yet (made before Carousel Studio) with the same grader."""
        import pipeline as P
        import stories as SY
        vid = job["videoId"]
        v = self.db.get("carouselVideos/" + vid)
        ccfg = self.client(v["client"])
        path = v.get("localPath")
        if not path or not os.path.exists(P.transcript_path(path)):
            raise RuntimeError("This video's transcript isn't on this Mac, so its carousels can't be rated here.")
        if not self.api_key:
            raise RuntimeError("No Claude API key on this Mac yet. Add it in the runner's Settings.")
        tr = json.load(open(P.transcript_path(path)))
        cs = [(cid, c) for cid, c in self.db.query("carousels", "videoId", vid) if not (c.get("score") or {}).get("total")]
        if not cs:
            return {"rated": 0}
        drafts = [{"topic": c["topic"], "thread": c.get("thread"), "slides": c["slides"]} for _, c in cs]
        examples = sorted([d for _, d in self.db.query("carouselLearning", "client", v["client"])], key=lambda d: d.get("at") or 0)
        SY.grade_existing(self.api_key, ccfg, tr["segments"], "as in the transcript", drafts, examples=examples)
        for (cid, _), d in zip(cs, drafts):
            self.cset(cid, score=d["score"], reason=d["reason"])
        ranked = sorted(self.db.query("carousels", "videoId", vid), key=lambda x: -((x[1].get("score") or {}).get("total") or 0))
        for rank, (cid, _) in enumerate(ranked, 1):
            self.cset(cid, rank=rank)
        return {"rated": len(cs)}

    def job_rescue(self, job):
        """Bring a story that missed the bar into Review: check the copy again under today's rules, then frames and render."""
        import textcheck as T
        import render as R
        c = self.db.get("carousels/" + job["carouselId"])
        v, path, data, tr = self.load_video(c)
        ccfg = self.client(c["client"])
        report, lint = T.check_carousel(c["slides"], T.words_of(tr), R.merged_look(ccfg.get("look")),
                                        {"people": v["cast"]["people"]}, ccfg.get("glossary"))
        checks = dict(c.get("checks") or {}, accuracy=report, lint=lint, hard=hard_checks(report, lint, len(c["slides"])))
        self.cset(job["carouselId"], slides=c["slides"], checks=checks)
        self.frames_and_render(job["carouselId"], path, data, ccfg, v["cast"])
        return {"rescued": job["carouselId"]}

    # ---------------------------------------------------------- Frame.io + Slack
    def job_list_source(self, job):
        """List the client's source folders so the hub can offer the newest videos."""
        key = job["client"]
        ccfg = self.client(key)
        src = ccfg.get("source") or {}
        fio = frameio()
        files = []
        if job.get("url"):                           # a pasted folder link: list that folder instead
            folder = fio.resolve_link(job["url"])
            for k in fio.children(folder["account_id"], folder["folder_id"]):
                if k.get("type") == "file" and (k.get("media_type") or "").startswith("video"):
                    files.append({"fileId": k["id"], "accountId": folder["account_id"], "name": k.get("name"),
                                  "size": k.get("file_size"), "created": k.get("created_at"), "folder": folder["path"]})
            files.sort(key=lambda f: f.get("created") or "", reverse=True)
            self.db.set("carouselClients/%s/meta/source" % key, {"files": files[:60], "at": stamp(),
                                                                "link": job["url"], "linkPath": folder["path"]})
            return {"files": len(files), "folder": folder["path"]}
        for path_tpl in src.get("paths", []):
            path = path_tpl.replace("{Month YYYY}", month_name())
            folder = self.find_folder(fio, src.get("project") or ccfg["name"], path, create=False)
            if not folder:
                continue
            for k in fio.children(folder["account_id"], folder["folder_id"]):
                if k.get("type") == "file" and (k.get("media_type") or "").startswith("video"):
                    files.append({"fileId": k["id"], "accountId": folder["account_id"], "name": k.get("name"),
                                  "size": k.get("file_size"), "created": k.get("created_at"), "folder": folder["path"]})
        files.sort(key=lambda f: f.get("created") or "", reverse=True)
        self.db.set("carouselClients/%s/meta/source" % key, {"files": files[:40], "at": stamp()})
        return {"files": len(files)}

    def fio_file(self, fio, any_id):
        """A file id or version-stack id from a pasted link -> (account id, file with its download link)."""
        q = "?include=media_links.original"
        for a in fio.accounts():
            try:
                return a["id"], fio.unwrap(fio.call("GET", "/accounts/%s/files/%s%s" % (a["id"], any_id, q)))
            except Exception:  # noqa: not a file in this account
                pass
            try:
                kids = fio.list_all("/accounts/%s/version_stacks/%s/children?page_size=50" % (a["id"], any_id))
            except Exception:  # noqa
                continue
            files = sorted([k for k in kids if k.get("type") == "file"], key=lambda k: k.get("created_at") or "")
            if files:
                return a["id"], fio.unwrap(fio.call("GET", "/accounts/%s/files/%s%s" % (a["id"], files[-1]["id"], q)))
        raise RuntimeError("Couldn't open that Frame.io link from this Mac. Is it in a workspace MLS Studio's Frame.io account can see?")

    def job_resolve_folder(self, job):
        res = frameio().resolve_link(job["url"])
        self.db.update("carouselClients/" + job["client"], {"output": dict(self.client(job["client"]).get("output") or {},
                                                                             folder=job["url"], folderPath=res["path"])})
        return {"path": res["path"]}

    def find_folder(self, fio, project_name, path, create=False):
        accounts = fio.accounts()
        for a in accounts:
            for w in fio.workspaces(a["id"]):
                for p in fio.projects(a["id"], w["id"]):
                    if (p.get("name") or "").lower() != project_name.lower() or p.get("status") == "inactive":
                        continue
                    fid, trail = p["root_folder_id"], [p["name"]]
                    for name in [x.strip() for x in path.split("/") if x.strip()]:
                        kids = fio.children(a["id"], fid)
                        nxt = next((k for k in kids if k.get("type") == "folder" and (k.get("name") or "").lower() == name.lower()), None)
                        if not nxt:
                            if not create:
                                return None
                            nxt = fio.create_folder(a["id"], fid, name)
                        fid, trail = nxt["id"], trail + [nxt.get("name") or name]
                    return {"account_id": a["id"], "project_id": p["id"], "folder_id": fid, "path": " / ".join(trail)}
        return None

    def output_folder(self, fio, ccfg):
        out = ccfg.get("output") or {}
        target = (out.get("folder") or "").strip()
        if not target:
            raise RuntimeError("No output folder set for %s" % ccfg["name"])
        if target.startswith("http"):
            r = fio.resolve_link(target)
            return {"account_id": r["account_id"], "project_id": r["project_id"], "folder_id": r["folder_id"], "path": r["path"]}
        parts = [x.strip() for x in target.replace("{Month YYYY}", month_name()).split("/")]
        f = self.find_folder(fio, parts[0], "/".join(parts[1:]), create=True)
        if not f:
            raise RuntimeError("No Frame.io project named " + parts[0])
        return f

    def sweep_approved(self):
        """Approved carousels upload one at a time. A failed upload keeps its error and waits for
        someone to press Retry upload (a queued 'upload' job), so it can't hold up the line."""
        for cid, c in self.db.query("carousels", "status", "approved"):
            if c.get("error"):
                continue
            ccfg = self.client(c["client"])
            if (ccfg.get("output") or {}).get("when", "approve") == "approve":
                try:
                    self.upload(cid, c, ccfg)
                except Exception as e:  # noqa: upload() already recorded the error on the carousel
                    log("upload failed for %s: %s" % (cid, e))

    def job_upload(self, job):
        c = self.db.get("carousels/" + job["carouselId"])
        if c.get("status") != "approved":       # already uploaded (a second press of Retry upload), or un-approved
            return {"skipped": c.get("status")}
        self.cset(job["carouselId"], error=None)  # Retry upload: clear the old error so upload() takes it
        self.upload(job["carouselId"], c, self.client(c["client"]))

    def upload(self, cid, c, ccfg):
        with UPLOAD_LOCK:
            c = self.db.get("carousels/" + cid) or {}
            if c.get("status") != "approved" or c.get("error"):
                return                       # already taken care of, or waiting for someone to press Retry upload
            self._upload(cid, c, ccfg)

    def _upload(self, cid, c, ccfg):
        import pipeline as P
        if (c.get("approved") or {}).get("hash") != c.get("hash"):
            self.cset(cid, status="review", approved=None, error="Changed after approval; approve again.")
            return
        files = [os.path.join(c.get("localDir") or "", f) for f in c.get("files") or []]
        if not files or not all(os.path.exists(f) for f in files):
            raise RuntimeError("Rendered slides are missing on this Mac; render again.")
        self.cset(cid, status="uploading")
        if self.local:
            # test mode never touches Frame.io: record what would have happened
            out = (ccfg.get("output") or {})
            path = (out.get("folderPath") or out.get("folder") or "?").replace("{Month YYYY}", month_name())
            name = P.topic_title(c["topic"])
            log("[local test] would upload %d files to %s / %s" % (len(files), path, name))
            self.cset(cid, status="uploaded", uploaded={"at": stamp(), "path": "TEST, not uploaded: %s / %s" % (path, name), "url": None, "folder": name})
            q = self.db.get("carouselSlackQueue/" + c["client"]) or {"items": []}
            q["items"].append({"topic": name, "at": stamp()})
            q.update({"path": path, "url": "https://next.frame.io", "last": stamp()})
            self.db.set("carouselSlackQueue/" + c["client"], q)
            return
        try:
            fio = frameio()
            base = self.output_folder(fio, ccfg)
            target, name = base, None
            if (ccfg.get("output") or {}).get("perCarousel", "topic") == "topic":
                name = P.topic_title(c["topic"])
                kids = fio.children(base["account_id"], base["folder_id"])
                taken = {k.get("name") for k in kids if k.get("type") == "folder"}
                k = 2
                while name in taken:
                    name = "%s %d" % (P.topic_title(c["topic"]), k)
                    k += 1
                f = fio.create_folder(base["account_id"], base["folder_id"], name)
                target = dict(base, folder_id=f["id"], path=base["path"] + " / " + name)
            for p in files:
                fio.upload_file(target["account_id"], target["folder_id"], p, existing_names=None)
            url = "https://next.frame.io/project/%s/%s" % (target["project_id"], target["folder_id"])
            self.cset(cid, status="uploaded", error=None, uploaded={"at": stamp(), "path": target["path"], "url": url, "folder": name})
            log("uploaded %s to %s" % (c["topic"], target["path"]))
            q = self.db.get("carouselSlackQueue/" + c["client"]) or {"items": []}
            q["items"].append({"topic": name or c["topic"], "at": stamp()})
            q.update({"path": base["path"], "url": "https://next.frame.io/project/%s/%s" % (base["project_id"], base["folder_id"]), "last": stamp()})
            self.db.set("carouselSlackQueue/" + c["client"], q)
        except Exception as e:  # noqa
            self.cset(cid, status="approved", error="Upload failed: %s" % str(e)[:300])
            raise

    def flush_slack(self):
        for key, q in self.db.list("carouselSlackQueue"):
            if not q.get("items") or stamp() - (q.get("last") or 0) < self.c["slack_quiet_s"] * 1000:
                continue
            ccfg = self.client(key)
            sl = dict(ccfg.get("slack") or {})
            n = len(q["items"])
            text = "%d carousel%s %s been uploaded to <%s|%s>:\n%s" % (
                n, "" if n == 1 else "s", "has" if n == 1 else "have", q["url"], q["path"],
                "\n".join("• " + i["topic"] for i in q["items"]))
            # the studio's Slack channel (one setting for every hub app: hub → Settings → Connections),
            # unless Carousel Studio is set to use each client's own channel
            note = self.db.get("carouselSettings/notify") or {}
            everyone = note.get("slackChannel") != ""
            if everyone:
                sl["channel"] = "default"
                text = "*Carousel Studio · %s*\n%s" % (ccfg.get("name") or key, text)
            err = None
            if sl.get("mode", "batch") == "off" or not sl.get("channel"):
                pass                         # Slack off for this client: nothing to send
            elif not self.local and not (self.slack_ready or self.ensure_studio_key() or self.slack_ready):
                err = "The studio Mac isn't connected to the studio's Slack yet (it connects itself once it is signed in to the hub)"
            elif self.local:
                log("[local test] would post to %s: %s" % (sl["channel"], text.replace("\n", " | ")))
            else:
                why = self.slack_post(sl["channel"], text)
                if why:
                    err = "Slack didn't post to %s: %s" % ("the studio channel" if everyone else sl["channel"], why)
            if err:
                # keep the batch and try again after the next quiet spell; the hub shows why
                log(err)
                self.db.set("carouselSlackQueue/" + key, dict(q, last=stamp(), error=err, errorAt=stamp()))
            else:
                self.db.set("carouselSlackQueue/" + key, {"items": [], "last": stamp(), "sent": stamp(), "lastText": text, "error": None})

    def slack_post(self, channel, text):
        """Through the hub's shared connection. Returns None when posted, else why not (plain words)."""
        sc = studio()
        try:
            res = sc.slack_post(text, channel=None if channel == "default" else channel)
        except sc.ConnectError as e:
            return str(e)
        log("posted to %s" % res.get("posted_to", "Slack"))
        return None

    # ---------------------------------------------------------- storage
    def room_for(self, size):
        need = size / 1e9
        for _ in range(50):
            used = folder_size(self.c["workdir"]) / 1e9
            free = shutil.disk_usage(os.path.expanduser("~")).free / 1e9
            if used + need <= self.c["cap_gb"] and free - need >= self.c["min_free_gb"]:
                return
            if not self.delete_oldest_idle():
                raise RuntimeError("Not enough room on this Mac for a %.1f GB video (cap %d GB, keep %d GB free)."
                                   % (need, self.c["cap_gb"], self.c["min_free_gb"]))

    def idle_videos(self):
        out = []
        for vid, v in self.db.list("carouselVideos"):
            p = v.get("localPath")
            if not p or not os.path.exists(p) or v.get("source", {}).get("kind") == "local":
                continue
            cs = self.db.query("carousels", "videoId", vid)
            # a video ticked complete (or archived) on Home no longer waits on carousels nobody reviewed
            open_ = ("kept", "framing", "rendering", "approved", "uploading") + (("review",) if v.get("status") == "ready" else ())
            busy = any(c.get("status") in open_ for _, c in cs)
            if busy or v.get("status") not in FINISHED + ("error",):
                continue
            done = max([c.get("updatedAt") or 0 for _, c in cs] + [v.get("updatedAt") or 0])
            out.append((done, vid, v))
        out.sort()
        return out

    def delete_source(self, vid, v, why):
        p = v.get("localPath")
        if p and os.path.exists(p) and p.startswith(self.c["workdir"]):
            size = os.path.getsize(p)
            os.remove(p)
            self.vset(vid, sourceDeleted=stamp())
            self.log_deletion(v, size, why)
            return True
        return False

    def delete_oldest_idle(self):
        for _, vid, v in self.idle_videos():
            if self.delete_source(vid, v, "making room"):
                return True
        return False

    def log_deletion(self, v, size, why):
        d = self.db.get("carouselRunner/storage") or {"deleted": []}
        d["deleted"] = (d.get("deleted") or [])[-60:] + [{"name": os.path.basename(v.get("localPath") or ""), "client": v.get("client"),
                                                        "gb": round(size / 1e9, 2), "why": why, "at": stamp()}]
        self.db.set("carouselRunner/storage", d)
        log("deleted %s (%s)" % (os.path.basename(v.get("localPath") or ""), why))

    def cleanup(self):
        keep_ms = self.c["keep_days"] * 86400 * 1000
        for done, vid, v in self.idle_videos():
            if stamp() - done > keep_ms:
                self.delete_source(vid, v, "all its carousels finished %d days ago" % self.c["keep_days"])
        for p in glob.glob(os.path.join(self.c["workdir"], "*", "source", "*.part")):
            os.remove(p)
        # face choices leave the hub once a carousel is uploaded (or declined for 30 days);
        # full-size slides 90 days after upload
        for status in ("uploaded", "declined"):
            for cid, c in self.db.query("carousels", "status", status):
                if status == "declined" and stamp() - (c.get("updatedAt") or 0) < 30 * 86400 * 1000:
                    continue
                if not c.get("facesCleared"):
                    for fid, _ in self.db.list("carousels/%s/faces" % cid):
                        self.db.delete("carousels/%s/faces/%s" % (cid, fid))
                    self.cset(cid, facesCleared=stamp())
                if status == "uploaded" and stamp() - (c.get("updatedAt") or 0) > 90 * 86400 * 1000 and c.get("localDir") and os.path.isdir(c["localDir"]):
                    shutil.rmtree(c["localDir"])
                    self.cset(cid, localDir=None)
        self.storage_report()

    def storage_report(self):
        rows = []
        for vid, v in self.db.list("carouselVideos"):
            p = v.get("localPath")
            if (v.get("source") or {}).get("kind") == "local" or not p or not p.startswith(self.c["workdir"]):
                continue                     # not downloaded by the runner: never listed, never deleted
            if os.path.exists(p):
                rows.append({"videoId": vid, "client": v.get("client"), "name": os.path.basename(p),
                             "gb": round(os.path.getsize(p) / 1e9, 2), "status": v.get("status")})
        d = self.db.get("carouselRunner/storage") or {}
        d.update({"videos": rows, "at": stamp(), "capGb": self.c["cap_gb"], "minFreeGb": self.c["min_free_gb"], "keepDays": self.c["keep_days"]})
        self.db.set("carouselRunner/storage", d)

    def job_delete(self, job):
        if job.get("all"):
            return self.delete_video(job)
        v = self.db.get("carouselVideos/" + job["videoId"])
        if v and self.delete_source(job["videoId"], v, "deleted from the hub by %s" % (job.get("by") or "an owner")):
            self.storage_report()
            return {"deleted": True}
        return {"deleted": False}

    def delete_video(self, job):
        """Home → Delete, for a video with no good pulls: its carousels, transcript, the video's own record and
        its files on this Mac. Never if anything from it was approved or uploaded (archive that instead)."""
        import pipeline as P
        vid = job["videoId"]
        v = self.db.get("carouselVideos/" + vid)
        if not v:
            return {"deleted": False}
        cars = self.db.query("carousels", "videoId", vid)
        kept = [c.get("topic") for _, c in cars if c.get("status") in ("approved", "uploading", "uploaded")]
        if kept:
            self.vset(vid, status="ready", step="")
            raise RuntimeError("Not deleted: %s was approved or uploaded. Archive the video instead." % kept[0])
        for cid, _ in cars:
            for sub in ("previews", "faces"):
                for did, _ in self.db.list("carousels/%s/%s" % (cid, sub)):
                    self.db.delete("carousels/%s/%s/%s" % (cid, sub, did))
            self.db.delete("carousels/" + cid)
        for did, _ in self.db.list("carouselVideos/%s/transcript" % vid):
            self.db.delete("carouselVideos/%s/transcript/%s" % (vid, did))
        # files on this Mac: the source download and the rendered slides, only ever inside the work folder
        self.delete_source(vid, v, "video deleted from the hub by %s" % (job.get("by") or "an owner"))
        try:
            ccfg = self.client(v["client"])
            vname = P.topic_slug(os.path.splitext(os.path.basename(v.get("localPath") or v.get("title") or "video"))[0])
            out = os.path.realpath(os.path.join(self.video_dir(ccfg), vname))
            if out.startswith(os.path.realpath(self.c["workdir"]) + os.sep) and os.path.isdir(out):
                shutil.rmtree(out)
        except Exception as e:  # noqa: the records are gone either way
            log("couldn't remove rendered slides for %s: %s" % (vid, e))
        self.db.delete("carouselVideos/" + vid)
        self.storage_report()
        log("deleted video %s and %d carousels (by %s)" % (vid, len(cars), job.get("by")))
        return {"deleted": True, "carousels": len(cars)}

    # ---------------------------------------------------------- import existing carousels
    def import_folder(self, client_key, folder):
        """Bring carousels made with the old tool into the hub (review queue). Caption keys are dropped."""
        import pipeline as P
        import textcheck as T
        import faces as F
        import render as R
        from PIL import Image
        ccfg = self.client(client_key)
        look = R.merged_look(ccfg.get("look"))
        n = 0
        for plan_path in sorted(glob.glob(os.path.join(folder, "*", "plan.json"))):
            d = os.path.dirname(plan_path)
            slug = os.path.basename(d)
            if slug.startswith(("_", "source")):
                continue
            plan = json.load(open(plan_path))
            plan.pop("caption", None)
            frames = {}
            for line in open(os.path.join(d, "_frames.txt")) if os.path.exists(os.path.join(d, "_frames.txt")) else []:
                m = re.match(r"slide (\d+) (top|bottom)\s+@\s*([\d.]+)s\s+\[(.+?)\]", line)
                if m:
                    frames[(int(m.group(1)) - 1, m.group(2))] = (float(m.group(3)), m.group(4))
            video_name = next((v for _, v in frames.values()), None)
            src = next(iter(glob.glob(os.path.join(folder, "source", "**", video_name), recursive=True)), None) if video_name else None
            vid = "imp-" + P.topic_slug(os.path.splitext(video_name or slug)[0])
            if src and not self.db.get("carouselVideos/" + vid):
                self.db.set("carouselVideos/" + vid, {"client": client_key, "title": video_name, "status": "ready",
                                                      "source": {"kind": "local", "path": src}, "localPath": src,
                                                      "imported": True, "createdAt": stamp(), "updatedAt": stamp(), "mac": self.c["mac"]})
            slides = []
            for i, s in enumerate(plan["slides"]):
                sl = {}
                for pos in ("top", "bottom"):
                    p = {k: s[pos][k] for k in ("text", "start", "end", "image", "focus", "zoom") if k in s[pos]}
                    if p.get("image"):
                        p["image"] = os.path.normpath(os.path.join(d, p["image"]))
                    if (i, pos) in frames:
                        p["frame"] = frames[(i, pos)][0]
                    p["speaker"] = "main"
                    sl[pos] = p
                slides.append(sl)
            report, lint = [], T.lint_carousel(slides, look)
            if src and os.path.exists(P.transcript_path(src)):
                report, lint = T.check_carousel(slides, T.words_of(json.load(open(P.transcript_path(src)))), look, None, ccfg.get("glossary"))
            imgs = sorted(glob.glob(os.path.join(d, "[0-9][0-9].jpg")))
            cid = "%s-%s" % (vid, slug)
            topic = slug.replace("qna-", "").replace("pod-", "").replace("-", " ").title()
            self.db.set("carousels/" + cid, {
                "client": client_key, "videoId": vid, "topic": topic, "thread": topic, "status": "review", "imported": True,
                "score": None, "reason": "Made with the old tool before Carousel Studio", "slides": slides,
                "checks": {"accuracy": report, "lint": lint, "hard": []}, "files": [os.path.basename(x) for x in imgs],
                "localDir": d, "slideCount": len(imgs), "hash": P.slides_hash(slides),
                "createdAt": int(os.path.getmtime(plan_path) * 1000), "updatedAt": stamp()})
            for k, im in enumerate(imgs):
                self.db.set("carousels/%s/previews/%02d" % (cid, k), {"img": data_url(F.jpeg_pil(Image.open(im).convert("RGB"), (720, 900), 78))})
            n += 1
            log("imported %s" % cid)
        return n


def youtube_title(url):
    """A YouTube video's title from YouTube's public oEmbed endpoint (no key, no download)."""
    q = "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe="")
    req = urllib.request.Request(q, headers={"User-Agent": "Mozilla/5.0 (Macintosh) CarouselStudio/" + VERSION})
    with urllib.request.urlopen(req, timeout=15) as r:
        return (json.load(r).get("title") or "").strip() or None


MEDIA_EXT = (".mp4", ".m4a", ".webm", ".opus", ".mp3", ".mkv", ".aac", ".ogg", ".wav", ".mov")


def youtube_id(url):
    m = re.search(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})", url or "")
    return m.group(1) if m else None


def hard_checks(report, lint, n_slides):
    """What keeps a story out of Review no matter its score: words, numbers or names never said (light rewording is
    fine and doesn't count), slide 1 breaking a rule, too few slides."""
    import stories as SY
    hard = []
    bad_copy = [r for r in report if r.get("added") or r.get("error")]
    if bad_copy:
        hard.append("Words never said (%s)" % ", ".join(
            "slide %d: %s" % (r["slide"] + 1, " ".join(r.get("added") or [r.get("error", "")])) for r in bad_copy[:3]))
    hard += [i["msg"] for i in lint if i["level"] == "error" and "Slide 1" in i["msg"]]
    if n_slides < SY.MIN_SLIDES:
        hard.append("Only %d slides; a carousel needs at least %d" % (n_slides, SY.MIN_SLIDES))
    return hard


KEPT = " The download, transcript and scan are kept, so Try again picks up where it stopped."


def plain_error(e):
    """What the hub shows when a job fails: Claude's API errors in plain words, anything else as it came."""
    raw = str(e) or e.__class__.__name__
    kind, low = e.__class__.__name__, raw.lower()
    if "credit balance is too low" in low:
        return "The studio Mac's Claude account is out of credits. Add credits in the Claude Console under Billing, then press Try again." + KEPT
    if kind == "AuthenticationError" or "invalid x-api-key" in low:
        return "Claude refused the studio Mac's key. Put a working key on the studio Mac's settings page (localhost:8767), then press Try again." + KEPT
    if kind == "PermissionDeniedError":
        return "Claude's key on the studio Mac isn't allowed to do this. Check the key's workspace in the Claude Console, then press Try again." + KEPT
    if kind in ("RateLimitError", "OverloadedError", "InternalServerError", "APIConnectionError", "APITimeoutError") \
            or "overloaded" in low:
        return "Claude was busy or couldn't be reached. Press Try again in a few minutes." + KEPT
    if isinstance(e, (IndexError, KeyError, TypeError, ValueError, AttributeError, ZeroDivisionError)):
        # a bug, not a setup problem: say where, so the hub's error is enough to fix it
        tb = traceback.extract_tb(e.__traceback__) if e.__traceback__ else []
        ours = [f for f in tb if os.path.dirname(os.path.abspath(f.filename)).startswith(HERE)] or tb
        if ours:
            f = ours[-1]
            return "%s: %s (%s line %d, in %s)" % (kind, raw, os.path.basename(f.filename), f.lineno, f.name)
    return raw


HEAVY_JOBS = ("process", "resume")     # a whole video: download, transcribe, scan, draft, render
LANE_JOBS = ("download",)              # handled by their own thread (courier), never by the job line
DL_PART = 700_000                      # base64 characters per Firestore document (documents max out at 1 MB)
DL_KEEP_MS = 30 * 60 * 1000            # downloaded slides leave Firestore after half an hour


def job_sort_key(item):
    job = item[1]
    heavy = job.get("type") in HEAVY_JOBS
    order = job.get("order") if heavy else None
    return (1 if heavy else 0, order if isinstance(order, (int, float)) else (job.get("createdAt") or 0), job.get("createdAt") or 0)


def folder_size(path):
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


# ---------------------------------------------------------------- HTTP: settings page + local test database
SETTINGS_HTML = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Carousel Studio runner</title><style>
body{margin:0;background:#0C0D0E;color:#F2F3F3;font:15px/1.5 -apple-system,system-ui,sans-serif}
main{max-width:720px;margin:0 auto;padding:24px 16px}h1{font-size:26px;margin:0 0 4px}.m{color:#9BA1A5}
.c{background:#161819;border-radius:16px;padding:16px 18px;margin:14px 0}label{display:block;font-weight:600;margin:12px 0 4px}
input,textarea{width:100%;box-sizing:border-box;background:#1E2123;border:1px solid #333;border-radius:10px;color:inherit;padding:10px;font:14px ui-monospace,Menlo,monospace}
button{background:#F7C531;color:#111;border:0;border-radius:999px;padding:10px 18px;font-weight:700;margin-top:12px;cursor:pointer}
.ok{color:#8FB3AC}.no{color:#E0785C}pre{white-space:pre-wrap;font-size:12px;color:#9BA1A5;max-height:300px;overflow:auto}
</style></head><body><main><h1>Carousel Studio runner</h1><p class="m" id="st">Loading...</p>
<div class="c"><b>Keys</b><p class="m">Saved in this Mac's Keychain. Leave a box empty to keep what's there.</p>
<label for="ak">Anthropic API key (drafting and the face check)</label><input id="ak" type="password" autocomplete="off">
<label>Studio Hub account this Mac works as</label><div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap"><button id="gsign" type="button" style="margin-top:0">Sign in with Google</button><span class="m" id="acct"></span></div>
<p class="m" style="font-size:13px;margin:6px 0 0">Use an owner account (info@ or daniel@). The runner reads and writes Carousel Studio's data as that account; the hub's rules still apply. No key file needed.</p>
<details style="margin-top:8px"><summary class="m">Or a Firestore service account key (only if your organization allows keys)</summary><textarea id="sa" rows="3"></textarea></details>
<label for="wd">Work folder for videos and slides</label><input id="wd">
<button id="save">Save</button> <span id="msg" class="m"></span></div>
<div class="c"><b>Slack and Frame.io</b><p class="m">Both go through the Studio Hub's shared connection (hub → Settings → Connections). This Mac connects itself once it is signed in above.</p></div>
<div class="c"><b>Log</b><pre id="log"></pre></div></main>
<script>
const $=s=>document.querySelector(s);
async function load(){const r=await fetch('/api/status',{headers:{'X-Carousel-Runner':'1'}});const s=await r.json();
$('#st').innerHTML='';const t=document.createElement('span');t.textContent=`Version ${s.version} on ${s.mac} · ${s.mode==='firestore'?'connected to the hub':'local test database'} · Claude ${s.claude?'ready':'not set'} · Slack and Frame.io ${s.slack?'connected':'not connected yet'}`;$('#st').append(t);
$('#acct').textContent=s.account?('Signed in as '+s.account):'Not signed in';
if(!$('#wd').value)$('#wd').value=s.workdir;$('#log').textContent=(s.log||[]).join('\\n');}
$('#save').onclick=async()=>{const body={anthropic_key:$('#ak').value.trim(),firestore_sa:$('#sa').value.trim(),workdir:$('#wd').value.trim()};
const r=await fetch('/api/settings',{method:'POST',headers:{'Content-Type':'application/json','X-Carousel-Runner':'1'},body:JSON.stringify(body)});
$('#msg').textContent=r.ok?'Saved. Restart the runner to switch databases.':'Could not save';$('#ak').value=$('#sa').value='';load();};
load();setInterval(load,5000);
</script>
<script type="module">
import {initializeApp} from "https://www.gstatic.com/firebasejs/10.12.2/firebase-app.js";
import {getAuth,signInWithPopup,GoogleAuthProvider} from "https://www.gstatic.com/firebasejs/10.12.2/firebase-auth.js";
const app=initializeApp({apiKey:"AIzaSyDqSNiF9EP_rV2rDRo1lf7IFqrKVPQ6tgw",authDomain:"anomaly-post-pipeline.firebaseapp.com",projectId:"anomaly-post-pipeline",appId:"1:657647176747:web:cee710794e2b04a3572e6e"});
const auth=getAuth(app);
document.querySelector('#gsign').onclick=async()=>{
  const m=document.querySelector('#msg');
  try{const r=await signInWithPopup(auth,new GoogleAuthProvider());const u=r.user;
    if(!/@anomalycreativestudio[.]com$/i.test(u.email||'')){m.textContent='Use a studio account (@anomalycreativestudio.com).';return;}
    const res=await fetch('/api/settings',{method:'POST',headers:{'Content-Type':'application/json','X-Carousel-Runner':'1'},body:JSON.stringify({firebase_refresh:u.refreshToken,firebase_email:u.email})});
    m.textContent=res.ok?('Signed in as '+u.email+'. Restart the runner to connect.'):'Could not save the sign-in';
  }catch(e){m.textContent='Sign-in failed: '+(e.code||e.message);}
};
</script></body></html>"""


def make_handler(runner):
    allowed_origins = {"https://anomalycreativeco.github.io", "http://localhost:%d" % PORT, "http://127.0.0.1:%d" % PORT}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _cors(self):
            o = self.headers.get("Origin")
            if o in allowed_origins:
                self.send_header("Access-Control-Allow-Origin", o)
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Carousel-Runner")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Private-Network", "true")

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else (json.dumps(body) if ctype == "application/json" else body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors()
            self.end_headers()

        def _guard(self):
            """Every API call carries a custom header, so another website can't drive this runner."""
            if self.headers.get("X-Carousel-Runner") != "1":
                self._send(403, {"error": "missing header"})
                return False
            return True

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            if u.path == "/" or u.path == "/settings":
                return self._send(200, SETTINGS_HTML, "text/html; charset=utf-8")
            if u.path == "/api/status":
                if not self._guard():
                    return
                return self._send(200, {"version": VERSION, "mac": runner.c["mac"], "mode": runner.mode, "workdir": runner.c["workdir"],
                                        "account": getattr(runner.db, "email", None) or kc_get("firebase_email") or None,
                                        "claude": bool(runner.api_key), "slack": bool(runner.slack_ready), "job": STATE["job"], "log": LOG[-80:]})
            if u.path.startswith("/db/") and runner.mode == "local":
                if not self._guard():
                    return
                path = urllib.parse.unquote(u.path[4:])
                parts = [p for p in path.split("/") if p]
                if len(parts) % 2:
                    return self._send(200, {"docs": [{"id": i, "data": d} for i, d in runner.db.list(path)]})
                return self._send(200, {"doc": runner.db.get(path)})
            if True:
                # the hub page and its assets, so the studio Mac can try the page before it's on the hub
                # (Firestore mode still needs Google sign-in; test mode uses the local database)
                rel = os.path.normpath(urllib.parse.unquote(u.path)).lstrip("/")
                f = os.path.join(REPO, rel)
                if rel and not rel.startswith("..") and os.path.isfile(f) and os.path.realpath(f).startswith(os.path.realpath(REPO)):
                    ctype = {"html": "text/html; charset=utf-8", "js": "text/javascript", "css": "text/css", "png": "image/png",
                             "jpg": "image/jpeg", "json": "application/json", "svg": "image/svg+xml"}.get(f.rsplit(".", 1)[-1], "application/octet-stream")
                    return self._send(200, open(f, "rb").read(), ctype)
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._guard():
                return
            u = urllib.parse.urlparse(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            if u.path == "/api/settings":
                for k in ("anthropic_key", "firestore_sa", "firebase_refresh", "firebase_email"):
                    if body.get(k):
                        if k == "firestore_sa":
                            json.loads(body[k])
                        kc_set(k, body[k])
                c = cfg()
                if body.get("workdir"):
                    c["workdir"] = os.path.expanduser(body["workdir"])
                save_cfg(c)
                runner.c = cfg()
                runner.refresh_keys()
                return self._send(200, {"ok": True})
            if u.path.startswith("/db/") and runner.mode == "local":
                path = urllib.parse.unquote(u.path[4:])
                op = body.get("op")
                try:
                    if op == "set":
                        runner.db.set(path, body["data"], merge=bool(body.get("merge")))
                    elif op == "update":
                        runner.db.update(path, body["data"])
                    elif op == "add":
                        return self._send(200, {"id": runner.db.add(path, body["data"])})
                    elif op == "delete":
                        runner.db.delete(path)
                    else:
                        return self._send(400, {"error": "bad op"})
                except ST.StoreError as e:
                    return self._send(400, {"error": str(e)})
                return self._send(200, {"ok": True})
            self._send(404, {"error": "not found"})
    return H


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def keep_awake():
    """Keep the Mac awake while the runner is up (lid open, plugged in)."""
    try:
        return subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
    except OSError:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--local", action="store_true", help="local test database instead of Firestore; serves the hub page")
    ap.add_argument("--stub", action="store_true", help="no Claude calls (uses imported carousels as drafts)")
    ap.add_argument("--open", action="store_true")
    ap.add_argument("cmd", nargs="*")
    a = ap.parse_args()
    r = Runner(local=a.local, stub=a.stub)
    if a.cmd and a.cmd[0] == "import":
        r.seed()
        print("imported", r.import_folder(a.cmd[1], a.cmd[2]))
        return
    if a.cmd and a.cmd[0] == "seed":
        r.seed()
        return
    srv = Server(("127.0.0.1", PORT), make_handler(r))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    keep_awake()
    if a.open:
        subprocess.run(["open", "http://localhost:%d/%s" % (PORT, "carousels.html?local=1" if r.mode == "local" else "")])
    try:
        r.loop()
    except KeyboardInterrupt:
        r.stop = True


if __name__ == "__main__":
    main()
