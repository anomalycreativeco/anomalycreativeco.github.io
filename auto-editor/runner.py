#!/usr/bin/python3
"""Cody runner (the Auto Editor of the hub; called The Darkroom for one day): runs on the studio Mac (the M3) and works the edit queue.

The hub page (cody.html) is the front end. It writes one record per raw video and the runner
takes it from there: listen, fix the client's terms, pick the moments, cut each one, add the
graphics in the client's look, draw captions with the Captioning Bot's engine, and leave the
result waiting as "Ready to check". Nothing goes to Frame.io until a person presses Approve and
then chooses to send it. One video failing never stops the rest.

  /usr/bin/python3 runner.py            the runner, and its page on http://localhost:8772
  AUTOEDIT_LOCAL=1 ... runner.py        keep everything on this Mac (no hub), for trying things out

Records (in the hub's Firestore, or on disk when run locally):
  captionClients/<key>       READ ONLY here: the client tag, caption look, terms, Frame.io folders
  autoEditClients/<key>      the client's animation brand: colors, fonts, look, tier (same key)
  autoEditJobs/<id>          kind "video": one raw video.   kind "clip": one edit cut from it.
                             kind "list": a Frame.io folder to look in.
  autoEditJobs/<id>/data/words        video: corrected words, source time. clip: caption words, clip time.
  autoEditJobs/<id>/data/spec         clip: the edit as JSON text (range, title, graphics)
  autoEditJobs/<id>/data/storyboard   clip: one small picture of every graphic
  autoEditSettings/runner    heartbeat: what this Mac is doing and what is connected

  autoEditFeedback/<id>      one send-back, skip or hand edit: who, why, and what the clip looked like
  autoEditSettings/queue     the line on this Mac, in the order it will be worked

A clip's status says which page it sits on (Clips, Edit, Caption, Deliver):
  suggested (Clips: approve or skip) > (stripping) > picked (Edit: not rendered yet)
  > (writing/rendering/captioning) > edit-check (Edit: version N ready to review)
  > review (Caption: words and the final Approve) > approved > (sending) > delivered.
  Also: failed, skipped.   `todo` is one of: pick, strip, preview, edit, render, caption, send, link.
Every finished render is a numbered version (v1, v2 ...) kept beside the work files. Comments on a
version go to Claude on the next render.
The runner only ever picks up records whose status is "queued"; `todo` says what to do with one."""
import base64, tempfile
import datetime as dt
import http.server
import io
import json
import os
import re
import shutil
import signal
import socketserver
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
# The Captioning Bot's code is used as it is, never copied: its door to keys and Frame.io, its
# store, and its listen / fix / draw engine. In the repo it sits beside this folder.
CAPTION = os.environ.get("AUTOEDIT_CAPTION_DIR") or os.path.join(os.path.dirname(HERE), "captioning-bot")
BIN = os.environ.get("AUTOEDIT_BIN") or os.path.join(HERE, "bin")
os.environ.setdefault("CAPTION_FFMPEG", os.path.join(BIN, "ffmpeg"))      # this app's own FFmpeg build
os.environ.setdefault("CAPTION_FFPROBE", os.path.join(BIN, "ffprobe"))
if os.environ.get("AUTOEDIT_LOCAL"):
    os.environ["CAPTION_LOCAL"] = "1"
sys.path.insert(0, CAPTION)
sys.path.insert(0, HERE)

import shared                      # noqa: E402  (the only door to keys, Frame.io and Slack)
import store as ST                 # noqa: E402
from engine import correct, layout, looks, render, transcribe   # noqa: E402
import brain                       # noqa: E402

shared.sc.APP = "auto-editor"
VERSION = "3.9.0"
SAFE_WIDTH = 72        # percent of the frame width inside the Instagram Reel safe sides
CAPTION_BAND = 71.5    # percent down the frame: the middle of the caption band the graphics are laid out around
PORT = int(os.environ.get("AUTOEDIT_PORT", "8772"))
DATA = os.environ.get("AUTOEDIT_DATA") or os.path.expanduser("~/Library/Application Support/Anomaly Studio Hub/auto-editor")
T9_WORK = "/Volumes/T9/Studio Hub/Cody"      # where the working files are meant to live (Daniel, Dec 28)
WORK = os.environ.get("AUTOEDIT_WORK") or T9_WORK      # every working file lives on the T9 drive: source, work, finished, inbox, temp. The runner must be started by the real Python program (see install.sh) with Full Disk Access, or macOS refuses it the drive
OLD_WORK = os.path.expanduser("~/Movies/Auto Editor")      # where they lived before: records made then still name it
DRIVE = "/".join(WORK.split("/")[:3]) if WORK.startswith("/Volumes/") else ""      # the drive that must be plugged in
UNPLUGGED = "The %s drive is unplugged from the studio Mac, so Cody has nowhere to work. Plug it back in, then press Try again." % (DRIVE.split("/")[-1] or "work")


def drive_ready():
    """True when the drive holding the work folder is mounted. Cody never falls back to the Mac's own disk and never
    makes a stand-in folder under /Volumes."""
    return not DRIVE or os.path.ismount(DRIVE)


def t9_usable():
    """Whether this background program may list and make folders on the T9 drive: the test for moving the work there.
    True, or what was refused at each step."""
    out = {}

    def tried(name, fn):
        try:
            fn(); out[name] = "ok"
        except Exception as e:  # noqa
            out[name] = "%s %s" % (type(e).__name__, getattr(e, "errno", ""))
    p = os.path.join(T9_WORK, "temp", "access-test-%d" % os.getpid())
    tried("list /Volumes/T9", lambda: os.listdir("/Volumes/T9"))
    tried("list Cody", lambda: os.listdir(T9_WORK))
    tried("list source", lambda: os.listdir(os.path.join(T9_WORK, "source")))
    tried("make folder", lambda: (os.makedirs(p, exist_ok=True), os.rmdir(p)))
    tried("write file", lambda: (open(p + ".txt", "w").write("x"), os.remove(p + ".txt")))
    tried("ls by a child program", lambda: subprocess.run(["/bin/ls", os.path.join(T9_WORK, "source")], check=True, capture_output=True))
    return True if all(v == "ok" for v in out.values()) else out


def make_room():
    """The work folders, and this app's temp folder beside them. Raises when the drive is unplugged."""
    if not drive_ready():
        raise RuntimeError(UNPLUGGED)
    for d in ("inbox", "source", "work", "finished", "temp"):
        os.makedirs(os.path.join(WORK, d), exist_ok=True)
    tempfile.tempdir = os.environ["TMPDIR"] = os.path.join(WORK, "temp")      # the renderer's scratch files go there too


def moved(path):
    """A file path saved before the move to the drive, as it is now."""
    return WORK + path[len(OLD_WORK):] if path and (path + os.sep).startswith(OLD_WORK + os.sep) else path
PY = "/usr/bin/python3"
REEL = os.path.join(HERE, "edit", "reel_edit.py")
ORIGINS = ("https://anomalycreativeco.github.io", "http://localhost:8646", "http://localhost:8647",
           "http://localhost:%d" % PORT, "http://127.0.0.1:%d" % PORT)
VIDEO_EXT = (".mp4", ".mov", ".m4v")
PRICE_IN, PRICE_OUT = 4.0 / 1e6, 20.0 / 1e6     # Claude Opus 5.5, dollars per token
KEEP_DAYS = 7
JOBS, CLIENTS, BRANDS, SETTINGS, FEEDBACK = "autoEditJobs", "captionClients", "autoEditClients", "autoEditSettings", "autoEditFeedback"
HUB_PAGE = "https://anomalycreativeco.github.io/cody.html"
ABOUT_SECONDS = {"video": 90, "edit": 150, "render": 90, "caption": 30, "send": 20, "link": 20, "list": 10, "pick": 10, "strip": 25, "preview": 60, "archive": 5, "restore": 5, "delete": 10}      # rough, for the line's wait times
WORKING = ("fetching", "listening", "fixing", "picking", "writing", "rendering", "captioning", "sending", "listing", "stripping", "previewing")
SHELF = ("archive", "restore", "delete")      # asked for on Ingest: put a video and its clips away, bring them back, or remove them for good
QUICK = SHELF + ("list", "send", "link", "caption", "pick", "strip", "preview")      # short jobs that go ahead of the long ones
DEFAULT_BRAND = {"accent": "#3A86FF", "warning": "#F2994A", "title1": "#FFFFFF", "title2": "#3A86FF", "background": "#000000",
                 "titleFont": "Inter Tight Bold", "animationFont": "Inter Tight Bold", "look": "clinical-flat",
                 "variant": "light", "tier": "basic", "titleOn": False, "favor": "", "avoid": "", "titleStyle": "howto",
                 # Captions sit where the client's caption look puts them (Anomaly's safe-zone caption band is
                 # 67 to 76 percent down; the graphics and the clip title are drawn clear of it). A number
                 # here moves one client's captions in edits only; empty means "as the look says".
                 "captionPosition": ""}
# What this runner can build: every look at every tier. Light or dark only changes Clinical Flat; the other looks own their palette.
READY_LOOKS = {(l, v, t) for l in ("clinical-flat", "glass-lab", "3d-science", "signal", "explainer") for v in ("light", "dark") for t in ("basic", "moderate", "premium")}
# The Fifth Horseman: hook text over the opening seconds, then the client's captions. Its "variant" is the type pairing.
HOOK_LOOK, HOOK_PAIRINGS = "fifth-horseman", ("signature", "elegant", "bold", "clean")
READY_LOOKS |= {(HOOK_LOOK, v, t) for v in HOOK_PAIRINGS + ("light", "dark") for t in ("basic", "moderate", "premium")}
BARS_LOOK = "black-bars"            # footage in a band across the middle, black above and below, the title in the top bar
READY_LOOKS |= {(BARS_LOOK, v, t) for v in HOOK_PAIRINGS + ("light", "dark") for t in ("basic", "moderate", "premium")}
SQUARE_LOOK = "black-bars-square"   # Black Bars with a square band: the footage is cropped closer, on whoever is speaking
READY_LOOKS |= {(SQUARE_LOOK, v, t) for v in HOOK_PAIRINGS + ("light", "dark") for t in ("basic", "moderate", "premium")}
BARRED = (BARS_LOOK, SQUARE_LOOK)
FULL_LOOK = "full-screen"           # the footage fills the frame and the Black Bars captions are the only thing drawn on it
READY_LOOKS |= {(FULL_LOOK, v, t) for v in HOOK_PAIRINGS + ("light", "dark") for t in ("basic", "moderate", "premium")}


OFFERED = (BARS_LOOK, SQUARE_LOOK, FULL_LOOK)     # Daniel, Dec 28: only these two looks for now. The others stay built; add them here to offer them again


def title_at(job):
    """Where a person put the Full Screen title: percent down the frame to its middle (15 to 80), or "" for the recommended place on the chest."""
    at = (job.get("request") or {}).get("titleAt")
    return min(80, max(15, int(round(at)))) if isinstance(at, (int, float)) and not isinstance(at, bool) and at else ""


def bold_marks(job):
    """The title words a person made bold on Edit, as positions in the title. Empty: Cody picks the bold phrase."""
    return sorted({int(i) for i in ((job.get("request") or {}).get("bold") or []) if isinstance(i, (int, float)) and 0 <= int(i) < 14})


class Stopped(Exception):
    """A person pressed Stop on the job in hand."""


class Lane:
    """One line of work on this Mac. There are two: the long jobs (an ingest, a render) and the short ones (cutting an
    approved clip, a preview, a caption redraw, a send). Each does one job at a time, and the two run side by side, so
    a short job never waits for a long one."""
    def __init__(self, name):
        self.name, self.job, self.video, self.current = name, None, None, None
        self.stop_now, self.stop_by, self.last_p, self.pids = False, "", 0, set()


_HERE = threading.local()            # which lane the running thread belongs to
BURN_LOCK = threading.Lock()         # captions are drawn one video at a time (the footage finder is swapped while Black Bars is drawn)
_popen_init = subprocess.Popen.__init__


def _tracked_popen(self, *a, **k):
    """Every program a lane starts is noted against that lane, so Stop ends that lane's work and not the other's."""
    _popen_init(self, *a, **k)
    lane = getattr(_HERE, "lane", None)
    if lane is not None:
        lane.pids.add(self.pid)


subprocess.Popen.__init__ = _tracked_popen


def log(msg):
    print("%s  %s" % (dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def safe(name):
    return re.sub(r"[^A-Za-z0-9 ._()+-]+", "_", name or "").strip(" .") or "video"


def plain_error(e):
    if not drive_ready():                                    # pulled out part-way through a job, or never plugged in
        return UNPLUGGED
    if isinstance(e, PermissionError) and DRIVE and str(e.filename or "").startswith(DRIVE):
        return "The studio Mac has not been allowed to use the %s drive yet. On the studio Mac, open System Settings, Privacy & Security, Files and Folders, and turn on Removable Volumes for python3." % DRIVE.split("/")[-1]
    if isinstance(e, (shared.NotConnected, render.RenderError, brain.BrainError)):
        return str(e)
    if isinstance(e, ST.StoreError):
        return "The studio Mac could not save to the hub: %s" % e
    if isinstance(e, FileNotFoundError):
        return "A file this video needs is missing on the studio Mac (%s)." % os.path.basename(str(e.filename or ""))
    if isinstance(e, (RuntimeError, ValueError)):
        return str(e)
    return "Something unexpected went wrong on the studio Mac (%s). The log has the details." % type(e).__name__


def map_time(t, ranges):
    acc = 0.0
    for a, b in ranges:
        if t < a:
            return acc
        if t <= b:
            return acc + t - a
        acc += b - a
    return acc


class Runner:
    def __init__(self):
        try:
            make_room()
        except Exception as e:  # noqa: the runner still starts, so the page can say what is wrong
            log("work folder not ready: %s" % plain_error(e))
        os.makedirs(os.path.join(DATA, "logs"), exist_ok=True)
        self.db, self.mode = shared.hub_store(os.path.join(DATA, "localdb"))
        self.last_beat = 0
        self.lanes = {"long": Lane("long"), "quick": Lane("quick")}
        self.to_note = {}                           # long-form videos with a Slack note owed, and for which moment
        self.served, self.queue_sig = {}, None      # when each client last had a heavy job; what the queue record last held
        render.FONT_DIRS.insert(0, os.path.join(HERE, "fonts"))
        try:
            self.private_seed()
        except Exception as e:  # noqa: a seed problem never stops the runner
            log("private client notes not applied: %s" % e)
        if self.mode == "local" and not self.db.list(CLIENTS):                      # an empty try-out store: one client to test with
            self.db.set(CLIENTS + "/general", {"name": "General", "look": dict(looks.GENERAL), "updatedAt": ST.now_ms()})

    def private_seed(self):
        """Client notes that must not be in the public repo live in a file on this Mac, keyed by the
        client's name. They are written once, to a client that has none yet, and never overwrite."""
        path = os.path.join(DATA, "seed-brands.json")
        if not os.path.exists(path):
            return
        seeds = json.load(open(path))
        for key, c in self.db.list(CLIENTS):
            notes = seeds.get(c.get("name") or "")
            have = self.db.get("%s/%s" % (BRANDS, key)) or {}
            if notes and not have.get("favor") and not have.get("avoid"):
                self.db.set("%s/%s" % (BRANDS, key), dict(notes, updatedAt=ST.now_ms(), updatedBy="studio-mac"), merge=True)
                log("added clip-picking notes for %s" % c.get("name"))

    # ---------------------------------------------------------- records
    def jset(self, jid, **f):
        self.db.update("%s/%s" % (JOBS, jid), dict(f, updatedAt=ST.now_ms()))

    def lane(self):
        return getattr(_HERE, "lane", None) or self.lanes["long"]

    def step(self, jid, status, p=0.0, force=True, lane=None):
        lane = lane or self.lane()                           # a progress call can come from a helper thread: it is told its lane
        if lane.stop_now:                                    # Stop was pressed: the job ends here, between two pieces of work
            raise Stopped()
        now = time.time()
        if force or now - lane.last_p > (1.0 if self.mode == "local" else 4.0):
            lane.last_p = now
            self.db.update("%s/%s" % (JOBS, jid), {"status": status, "progress": round(float(p), 3)})
        self.heartbeat()                      # a long job must not make the page think this Mac has gone quiet

    def client(self, key):
        c = self.db.get("%s/%s" % (CLIENTS, key)) or self.db.get(CLIENTS + "/general") or {}
        c.setdefault("name", "General")
        return c

    def brand(self, key):
        b = dict(DEFAULT_BRAND)
        b.update({k: v for k, v in (self.db.get("%s/%s" % (BRANDS, key)) or {}).items() if v not in (None, "")})
        if str(b.get("warning")).lower() in ("none", "off"):
            b["warning"] = None
        return b

    def heartbeat(self, force=False):
        if not force and time.time() - self.last_beat < 20:
            return
        self.last_beat = time.time()
        try:
            self.db.set(SETTINGS + "/runner", {
                "at": ST.now_ms(), "version": VERSION, "mode": self.mode,
                "state": "working" if any(l.current for l in self.lanes.values()) else "idle",
                "job": self.lanes["long"].current or self.lanes["quick"].current, "quick": self.lanes["quick"].current,
                "mac": subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True).stdout.strip(),
                "connections": shared.status(), "looks": ["%s/%s/%s" % x for x in sorted(READY_LOOKS)],
                "fonts": render.font_names()[:400]})
        except Exception as e:  # noqa: a missed heartbeat must not stop the work
            log("heartbeat not saved: %s" % e)

    # ---------------------------------------------------------- the queue
    def loop(self):
        log("Cody runner %s · %s · page on http://localhost:%d" % (VERSION, self.mode, PORT))
        try:
            for status in WORKING:           # a job that was mid-flight when the Mac restarted goes back in the queue
                for jid, j in self.db.query(JOBS, "status", status):
                    self.jset(jid, status="queued", progress=0)
                    log("requeued after restart: %s" % j.get("name"))
        except Exception as e:  # noqa
            log("could not check for interrupted jobs: %s" % e)
        self.shelf_lock = threading.Lock()
        threading.Thread(target=self.shelf_watch, daemon=True).start()
        threading.Thread(target=self.work, args=("quick",), daemon=True).start()      # the fast lane, beside the long jobs
        self.work("long")

    def work(self, name):
        """One lane's loop. The long lane takes ingests and renders; the quick lane takes everything short. Archive,
        restore and delete belong to the side watcher, which knows which videos are being worked on."""
        lane = _HERE.lane = self.lanes[name]
        idle = 0
        while True:
            try:
                self.heartbeat()
                jobs = self.in_order([j for j in self.db.query(JOBS, "status", "queued") if not j[1].get("archived") or j[1].get("todo") in SHELF])      # archived work waits
                mine = [j for j in jobs if j[1].get("todo") not in SHELF and (self.what(j[1]) in QUICK) == (name == "quick")]
                if name == "long":
                    self.save_queue(jobs)
                if not mine:
                    idle += 1
                    if name == "long" and idle % 300 == 1 and not any(l.job for l in self.lanes.values()):
                        self.cleanup()
                    time.sleep(2 if self.mode == "local" else 6)
                    continue
                idle = 0
                self.run_job(*mine[0])
                if name == "long":
                    self.save_queue(self.in_order(self.db.query(JOBS, "status", "queued")))
            except Exception:  # noqa: the loop itself never dies
                log("loop error (%s lane):\n%s" % (name, traceback.format_exc()))
                time.sleep(10)

    def what(self, job):
        if job.get("kind") == "video" and job.get("todo") in SHELF:
            return job["todo"]
        return job.get("todo") or "edit" if job.get("kind") == "clip" else job.get("kind") or "video"

    def in_order(self, jobs):
        """Quick things first (a folder look-up, a send, a caption re-draw). Then the heavy work, with
        the clients taking turns: one client's fifteen clips never hold up another client's two."""
        quick = sorted([j for j in jobs if self.what(j[1]) in QUICK],
                       key=lambda x: (QUICK.index(self.what(x[1])), x[1].get("createdAt") or 0))
        front = sorted([j for j in jobs if j not in quick and j[1].get("priority")], key=lambda x: -(x[1].get("priority") or 0))      # "Do this next" was pressed: newest press first
        heavy, by_client = [j for j in jobs if j not in quick and j not in front], {}
        for j in sorted(heavy, key=lambda x: ((x[1].get("priority") or 0) * -1, x[1].get("createdAt") or 0)):
            by_client.setdefault(j[1].get("client") or "general", []).append(j)
        turn = sorted(by_client, key=lambda c: (self.served.get(c, 0), by_client[c][0][1].get("createdAt") or 0))
        out = []
        while any(by_client.values()):
            for c in turn:
                if by_client[c]:
                    out.append(by_client[c].pop(0))
        return quick + front + out

    def save_queue(self, jobs):
        sig = [j[0] for j in jobs]
        if sig == self.queue_sig:
            return
        self.queue_sig, wait, items = sig, 0, []
        for jid, j in jobs[:40]:
            items.append({"id": jid, "name": j.get("name"), "client": j.get("client"), "video": j.get("video") or "", "do": self.what(j), "wait": wait})
            wait += ABOUT_SECONDS.get(self.what(j), 60)
        try:
            self.db.set(SETTINGS + "/queue", {"at": ST.now_ms(), "items": items, "seconds": wait})
        except Exception as e:  # noqa
            log("queue not saved: %s" % e)

    def shelf_safely(self, jid):
        """Carry out one archive, restore or delete, once. The line and the side watcher both come through here."""
        with self.shelf_lock:
            job = self.db.get("%s/%s" % (JOBS, jid)) or {}
            if job.get("kind") != "video" or job.get("todo") not in SHELF or job.get("status") != "queued":
                return                                           # already done by the other one
            try:
                make_room()
                self.job_shelf(jid, job, job["todo"])
            except Exception as e:  # noqa
                log("FAILED %s %s:\n%s" % (job.get("todo"), job.get("name"), traceback.format_exc()))
                self.jset(jid, status="failed", error=plain_error(e), progress=0, failedAt=job.get("todo"), todo="")

    def shelf_watch(self):
        """Archive, restore and delete do not wait for the job in hand: this looks for them every few seconds and does
        them at once. The videos left alone are the ones being worked on right now."""
        while True:
            time.sleep(3 if self.mode == "local" else 6)
            try:
                for jid, job in self.db.query(JOBS, "status", "queued"):
                    if job.get("kind") == "video" and job.get("todo") in SHELF and jid not in [l.video for l in self.lanes.values()]:
                        self.shelf_safely(jid)
                    elif job.get("stopAsked") and jid not in [l.job for l in self.lanes.values()] and job.get("todo") not in SHELF:
                        self.mark_stopped(jid, job)              # stopped while still waiting in line
                self.stop_watch()
            except Exception as e:  # noqa: the watcher never dies
                log("shelf watch: %s" % plain_error(e))

    def mark_stopped(self, jid, job):
        """Put a stopped job to one side. Try again on the page puts it back in line, from the start of the step it was on."""
        who = (job.get("stopBy") or "").split("@")[0]
        self.jset(jid, status="failed", stopped=True, stopAsked=0, progress=0, failedAt=job.get("todo") or job.get("kind") or "video",
                  error="Stopped%s. Press Try again to put it back in line." % (" by " + who if who else ""))
        log("stopped %s" % job.get("name"))

    def stop_watch(self):
        """Has Stop been pressed on a job in hand? Then end the programs doing that job's work (FFmpeg, the renderer), so
        it gives way within a few seconds. The other lane's job, and the program that keeps this Mac awake, are left alone."""
        for lane in self.lanes.values():
            jid = lane.job
            if not jid:
                continue
            if not lane.stop_now:
                asked = self.db.get("%s/%s" % (JOBS, jid)) or {}
                if not asked.get("stopAsked") or lane.job != jid:
                    continue
                lane.stop_by, lane.stop_now = asked.get("stopBy") or "", True

            def end(pid):
                for k in subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split():
                    end(int(k))
                try:
                    os.kill(int(pid), signal.SIGTERM)
                except OSError:
                    pass
            for pid in list(lane.pids):                       # only programs this lane started, and only while they are still ours
                if subprocess.run(["ps", "-p", str(pid), "-o", "ppid="], capture_output=True, text=True).stdout.strip() == str(os.getpid()):
                    end(pid)

    def run_job(self, jid, job):
        kind, todo = job.get("kind") or "video", job.get("todo")
        if job.get("stopAsked") and todo not in SHELF:
            return self.mark_stopped(jid, job)
        if job.get("priority"):
            self.jset(jid, priority=0)                       # "Do this next" is used up once the job starts
        lane = self.lane()
        lane.stop_now, lane.stop_by, lane.job, lane.pids = False, "", jid, set()
        lane.video = job.get("video") or jid
        if self.what(job) in ("video", "edit", "render"):
            self.served[job.get("client") or "general"] = time.time()
        lane.current = job.get("name") or jid
        self.heartbeat(force=True)
        log("start %s (%s %s)" % (job.get("name"), kind, todo or ""))
        stopped = False
        try:
            make_room()                                      # fails this job, in plain words, when the drive is unplugged
            if kind == "video" and todo in SHELF:
                lane.video = None
                self.shelf_safely(jid)
            elif kind == "list":
                self.job_list(jid, job)
            elif kind == "video":
                self.job_video(jid, job)
            elif todo == "send":
                self.job_send(jid, job)
            elif todo == "link":
                self.job_link(jid, job)
            elif todo == "caption":
                self.job_caption(jid, job)
            elif todo == "pick":
                self.pick_copy(jid, job)
                self.jset(jid, status="suggested", todo="", progress=1, error="")
            elif todo == "strip":
                self.job_strip(jid, job)
            elif todo == "preview":
                self.job_preview(jid, job)
            else:
                self.job_edit(jid, job, rewrite=todo != "render")
        except Exception as e:  # noqa: this one failed; the next still runs
            if lane.stop_now or isinstance(e, Stopped):
                stopped = True
                self.mark_stopped(jid, dict(job, stopBy=lane.stop_by or job.get("stopBy") or ""))
            else:
                log("FAILED %s:\n%s" % (job.get("name"), traceback.format_exc()))
                self.jset(jid, status="failed", stopped=False, error=plain_error(e), progress=0, failedAt=todo or kind)
        if lane.stop_now and not stopped:                    # Stop came too late: the job had already finished
            self.jset(jid, stopAsked=0)
        lane.job, lane.stop_now, lane.current, lane.video, lane.pids = None, False, None, None, set()
        try:
            if (kind == "clip" or kind == "video") and todo not in SHELF and not stopped:
                self.video_note(job.get("video") or jid, self.what(job))
        except Exception as e:  # noqa: a Slack problem never fails a clip
            log("note not sent: %s" % e)
        self.heartbeat(force=True)

    # ---------------------------------------------------------- archive, restore, delete
    def job_shelf(self, jid, job, todo):
        """Archive hides a long-form video and its clips from every page and keeps everything. Restore brings
        them back. Delete removes the records, the small copies in the hub's storage and this Mac's source and
        work files. Finished videos in the finished folder, and anything already sent to Frame.io, are kept."""
        req = dict(job.get("request") or {})
        was = req.pop("was", None) or "done"
        kids = self.db.query(JOBS, "video", jid)
        if todo != "delete":
            for cid, c in kids:
                self.db.update("%s/%s" % (JOBS, cid), {"archived": todo == "archive", "updatedAt": ST.now_ms()})
            self.jset(jid, status=was, todo="", archived=todo == "archive", request=req)
            log("%s %s and %d clips" % ("archived" if todo == "archive" else "restored", job.get("name"), len(kids)))
            return
        def gone(path):
            if os.path.isdir(path) and os.path.realpath(path).startswith(os.path.realpath(WORK) + os.sep):      # only ever inside the work folder
                shutil.rmtree(path, ignore_errors=True)
        for cid, c in kids:
            for key in (c.get("copies") or {}):
                self.drop_copy(cid, key)
            for sub in ("spec", "storyboard", "words"):
                try:
                    self.db.delete("%s/%s/data/%s" % (JOBS, cid, sub))
                except Exception:  # noqa: not every clip has every part
                    pass
            self.db.delete("%s/%s" % (JOBS, cid))
            gone(os.path.join(WORK, "work", safe(cid)))
        for sub in ("words", "spec", "storyboard"):
            try:
                self.db.delete("%s/%s/data/%s" % (JOBS, jid, sub))
            except Exception:  # noqa
                pass
        self.db.delete("%s/%s" % (JOBS, jid))
        gone(os.path.join(WORK, "source", safe(jid)))
        gone(os.path.join(WORK, "work", safe(jid)))
        log("deleted %s and %d clips" % (job.get("name"), len(kids)))

    # ---------------------------------------------------------- the Slack note
    # Three moments only, once each per long-form video and batch: the clips are picked, the approved
    # picks are cut and ready to edit, and the edits are rendered. It waits until none of that video's
    # clips is still in line or being worked, so a batch gets one note, not one per clip.
    NOTE_FOR = {"video": "suggested", "strip": "picked", "edit": "edit-check", "render": "edit-check"}
    NOTE_SAYS = {"suggested": ("picked and waiting for a yes or no", "clips"), "picked": ("cut and ready to edit", "edit"),
                 "edit-check": ("rendered and ready to review", "edit")}

    def video_note(self, vid, did=None):
        if did in self.NOTE_FOR:
            self.to_note[vid] = self.NOTE_FOR[did]
        stage = self.to_note.get(vid)
        if not stage:
            return
        clips = [(i, c) for i, c in self.db.query(JOBS, "video", vid) if c.get("kind") == "clip"]
        if any(c.get("status") in ("queued",) + WORKING for _, c in clips):
            return
        self.to_note.pop(vid, None)
        v = self.db.get("%s/%s" % (JOBS, vid)) or {}
        ready = [(i, c) for i, c in clips if c.get("status") == stage]
        sig = stage + ":" + ",".join(sorted("%s:%s" % (i, c.get("ver") or 0) for i, c in ready))
        if not ready or v.get("noted") == sig:
            return
        what, page = self.NOTE_SAYS[stage]
        look = sum(1 for _, c in ready if c.get("qa")) if stage == "edit-check" else 0
        base = os.path.splitext(v.get("name") or "a video")[0]
        lines = ["*Cody · %s*" % self.client(v.get("client") or "general")["name"],
                 "%d clip%s from *%s* %s %s." % (len(ready), "" if len(ready) == 1 else "s", base, "is" if len(ready) == 1 else "are", what)]
        if look:
            lines.append("%d %s something the checker wants a person to look at." % (look, "has" if look == 1 else "have"))
        failed = [c for _, c in clips if c.get("status") == "failed"]
        if failed:
            lines.append("%d could not be done." % len(failed))
        lines.append("<%s?video=%s&page=%s|Open them>" % (HUB_PAGE, vid, page))
        options = self.db.get(SETTINGS + "/options") or {}
        text, sent = "\n".join(lines), "Not sent: this is the try-out copy." if self.mode == "local" else "Not sent: Slack notes are switched off."
        if self.mode != "local" and options.get("slack") is not False:
            try:
                sent = "Sent to %s." % shared.slack_post(text)
            except Exception as e:  # noqa
                sent = "Not sent to Slack: %s" % plain_error(e)
        self.jset(vid, noted=sig, slackNote=text, slackStatus=sent)

    # ---------------------------------------------------------- what the team sent back for this client, for Claude
    def lessons(self, client):
        try:
            rows = sorted((f for _, f in self.db.query(FEEDBACK, "client", client)), key=lambda f: -(f.get("at") or 0))[:8]
        except Exception:  # noqa
            return ""
        lines = ["- %s%s" % (", ".join(f.get("reasons") or [f.get("kind") or ""]), ": " + f["note"] if f.get("note") else "") for f in rows if f.get("reasons") or f.get("note")]      # review comments are rows of kind "comment"
        return "What the team sent back or changed recently on this client's clips. Do not repeat these:\n" + "\n".join(lines) if lines else ""

    def with_notes(self, req, client, brand):
        req = dict(req or {})
        every = ((self.db.get(SETTINGS + "/rules") or {}).get("hooks") or "").strip()
        extra = [x for x in (req.get("notes"), "House rules for every client:\n%s" % every if every else "",
                             "Rules for this client only:\n%s" % brand["hooks"] if brand.get("hooks") else "",
                             "Topics to favor for this client: %s" % brand["favor"] if brand.get("favor") else "",
                             "Topics to pass on for this client: %s" % brand["avoid"] if brand.get("avoid") else "", self.lessons(client)) if x]
        req["notes"] = "\n".join(extra)
        req["titleStyle"] = brand.get("titleStyle") or "howto"
        return req

    # ---------------------------------------------------------- look in a Frame.io folder, or at a pasted link
    def fetcher(self):
        import glob
        for p in [shutil.which("yt-dlp"), os.path.expanduser("~/.local/bin/yt-dlp")] + glob.glob(os.path.expanduser("~/Applications/*/bin/yt-dlp")) + glob.glob(os.path.expanduser("~/Applications/*/*/bin/yt-dlp")):
            if p and os.path.exists(p):
                return p
        raise RuntimeError("The link fetcher is not on the studio Mac. Install the Content Grabber there first.")

    def link_kind(self, link):
        host = urllib.parse.urlparse(link or "").netloc.lower().split(":")[0]
        if host == "f.io" or host.endswith(".f.io"):
            return "fio"
        if host.endswith("frame.io"):
            return "frameio"
        if host in ("youtu.be",) or host.endswith("youtube.com"):
            return "YouTube"
        if host.endswith("vimeo.com"):
            return "Vimeo"
        return ""

    def look_at(self, link, deep):
        kind = self.link_kind(link)
        if kind == "fio":                                    # a short link: see where it leads
            try:
                with urllib.request.urlopen(urllib.request.Request(link, headers={"User-Agent": "Mozilla/5.0"}), timeout=30) as r:
                    link = r.geturl()
            except Exception:  # noqa
                raise RuntimeError("That f.io link could not be opened from the studio Mac. Open it in a browser and paste the next.frame.io address instead.")
            kind = self.link_kind(link)
            if kind != "frameio" or "/project/" not in link:
                raise RuntimeError("That f.io link is a share page, which Cody cannot read yet. Paste the next.frame.io link of the file or folder instead.")
        if kind == "frameio":
            try:
                found = shared.frameio_list(link, deep=deep)
                return found["account"], [dict(f, folder=link) for f in found["files"]]
            except Exception as e:  # noqa: a link to one video, not a folder, is fine too
                if "points at a file" not in str(e) and "not a folder" not in str(e):
                    if "-> 404" in str(e) or "-> 403" in str(e) or "-> 422" in str(e):
                        raise RuntimeError("Cody could not find that Frame.io link. Check it is a video or folder in an Anomaly project, copy the address from the browser, and paste it again.")
                    raise
            fid = [x for x in urllib.parse.urlparse(link).path.split("/") if x and x != "view"][-1]
            acc = shared._wrap(shared.sc.account_id)
            try:
                f = shared._wrap(shared.sc.fio, "GET", "/accounts/%s/files/%s" % (acc, fid)).get("data") or {}
            except Exception:  # noqa
                raise RuntimeError("That Frame.io link could not be read. Open the video or folder in Frame.io, copy the address from the browser, and paste it again.")
            if not (f.get("media_type") or "").startswith("video"):
                raise RuntimeError("That Frame.io link is not a video or a folder of videos.")
            return acc, [{"id": fid, "name": f.get("name") or "video.mp4", "size": f.get("file_size"), "where": "Frame.io · one video", "folder": link}]
        if kind in ("YouTube", "Vimeo"):
            r = subprocess.run([self.fetcher(), "-J", "--no-playlist", "--no-warnings", link], capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                if kind == "Vimeo" and "logged-in" in (r.stderr or ""):
                    raise RuntimeError("Vimeo now asks for a sign-in before it hands a video over, so Cody cannot fetch Vimeo links yet. Download the video and drop the file in instead.")
                raise RuntimeError("That %s video could not be opened. If it is private or needs a password, download it and drop the file in instead." % kind)
            meta = json.loads(r.stdout)
            return None, [{"id": link, "name": safe(meta.get("title") or kind + " video")[:90] + ".mp4", "size": meta.get("filesize_approx"), "_pic": meta.get("thumbnail"),
                           "where": "%s · %d min" % (kind, round((meta.get("duration") or 0) / 60)), "link": link}]
        raise RuntimeError("Cody takes links from Frame.io, f.io, YouTube and Vimeo. This one is from somewhere else.")

    def job_list(self, jid, job):
        self.jset(jid, status="listing")
        files, account, seen = [], None, set()
        for link in [x.strip() for x in (job.get("folders") or []) if x and x.strip()]:
            acc, found = self.look_at(link, bool(job.get("deep")))
            account = acc or account
            for f in found:
                if f["id"] not in seen:
                    seen.add(f["id"])
                    files.append(f)
        self.found_pics(files[:400], account)
        self.jset(jid, status="listed", files=files[:400], account=account)

    def found_pics(self, files, account, most=60):
        """A small picture of each found video, so the list on Ingest shows what each one is. Frame.io and YouTube
        each already have one. Only the first sixty get one: the list is stored as one record, which has a size limit."""
        from concurrent.futures import ThreadPoolExecutor
        from PIL import Image
        def one(f):
            url = f.pop("_pic", None)
            try:
                if not url and account and not f.get("link"):
                    d = shared._wrap(shared.sc.fio, "GET", "/accounts/%s/files/%s?include=media_links.thumbnail" % (account, f["id"])).get("data") or {}
                    link = (d.get("media_links") or {}).get("thumbnail") or {}
                    url = link.get("url") or link.get("download_url")
                if not url:
                    return
                with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=30) as r:
                    im = Image.open(io.BytesIO(r.read())).convert("RGB")
                im.thumbnail((176, 176))
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=58)
                f["thumb"], f["tall"] = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(), im.height > im.width
            except Exception as e:  # noqa: a list without a picture is still a list
                log("no picture for %s: %s" % (f.get("name"), plain_error(e)))
        with ThreadPoolExecutor(6) as ex:
            list(ex.map(one, files[:most]))
        for f in files:
            f.pop("_pic", None)

    # ---------------------------------------------------------- 1. ingest: one raw video
    def source_file(self, jid, job):
        src = job.get("source") or {}
        wdir = os.path.join(WORK, "source", safe(jid))
        os.makedirs(wdir, exist_ok=True)
        if src.get("kind") == "frameio":
            video = next((os.path.join(wdir, n) for n in os.listdir(wdir) if n.lower().endswith(VIDEO_EXT)), None)
            if not video:
                self.step(jid, "fetching")
                video = shared.frameio_download(src["account"], src["fileId"], wdir, safe(job.get("name")),
                                                lambda p, lane=self.lane(): self.step(jid, "fetching", p, force=False, lane=lane))
            return video, wdir
        if src.get("kind") == "link":                        # YouTube or Vimeo: the studio Mac fetches it, nobody's laptop does
            video = next((os.path.join(wdir, n) for n in os.listdir(wdir) if n.lower().endswith(".mp4")), None)
            if video and not self.cuttable(video):               # an earlier fetch in a format that cannot be cut: fetch it again as H.264
                os.remove(video)
                video = None
            if not video:
                self.step(jid, "fetching")
                if self.link_kind(src.get("url")) not in ("YouTube", "Vimeo"):
                    raise RuntimeError("Cody takes links from Frame.io, f.io, YouTube and Vimeo.")
                r = subprocess.run([self.fetcher(), "--no-playlist", "--no-warnings", "-f", "bv*[vcodec^=avc1][height<=1920]+ba[ext=m4a]/b[vcodec^=avc1]/bv*[ext=mp4][height<=1920]+ba[ext=m4a]/b[ext=mp4]/b",      # H.264 first: this Mac's video tool cannot cut AV1
                                    "--merge-output-format", "mp4", "--ffmpeg-location", os.path.dirname(render.FFMPEG),
                                    "-o", os.path.join(wdir, "source.%(ext)s"), src["url"]], capture_output=True, text=True, timeout=3600)
                video = next((os.path.join(wdir, n) for n in os.listdir(wdir) if n.lower().endswith(".mp4")), None)
                if r.returncode != 0 or not video:
                    raise RuntimeError("That video could not be fetched. If it is private or needs a password, download it and drop the file in instead.")
            if not self.cuttable(video):
                os.remove(video)
                raise RuntimeError("That video only comes in a format the studio Mac cannot cut. Download it as an MP4 and drop the file in instead.")
            return video, wdir
        video = os.path.join(WORK, "inbox", safe(src.get("batch") or "loose"), safe(src.get("file") or ""))
        if not os.path.exists(video):
            raise RuntimeError("The dropped file is no longer on the studio Mac. Drop it in again.")
        return video, wdir

    def cuttable(self, video):
        """Whether this Mac's video tool can cut the file. It cannot read AV1 or VP9, which YouTube often serves."""
        p = subprocess.run([render.FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name", "-of", "csv=p=0", video], capture_output=True, text=True)
        codec = p.stdout.strip().split("\n")[0] if p.stdout.strip() else ""
        return codec not in ("av1", "vp9", "vp8")

    def job_video(self, jid, job):
        ccfg, brand = self.client(job.get("client") or "general"), self.brand(job.get("client") or "general")
        req = job.get("request") or {}
        video, wdir = self.source_file(jid, job)
        info = render.probe(video)
        self.step(jid, "listening")
        heard = transcribe.transcribe(video, progress=lambda p, lane=self.lane(): self.step(jid, "listening", p, force=False, lane=lane),
                                      cache=os.path.join(wdir, "heard.json"))
        if not heard["words"]:
            raise RuntimeError("No speech was found in this video, so there is nothing to edit.")
        self.step(jid, "fixing")
        fixed = correct.correct(heard["words"], ccfg, shared.claude_key())
        words, cost = fixed["words"], self.cost(fixed["usage"])
        self.db.set("%s/%s/data/words" % (JOBS, jid), {"words": words, "breaks": fixed["breaks"], "at": ST.now_ms()})
        if req.get("captionOnly"):                               # a finished short: no picking, no edit, straight to captions
            return self.short_in(jid, job, video, info, words, fixed, cost)
        self.step(jid, "picking")
        if req.get("moments"):                                   # the editor gave the times
            picks = [{"range": [float(m["start"]), float(m["end"])], "hook": "", "why": "Times given by the editor.", "title": ["", ""]}
                     for m in req["moments"] if float(m.get("end") or 0) > float(m.get("start") or 0)]
            note = ""
        else:
            picks, usage = brain.pick_moments(words, self.with_notes(req, job.get("client") or "general", brand), ccfg["name"], shared.claude_key())
            cost += self.cost(usage)
            try:                                                 # a stronger opening line for each clip, checked before it is offered
                brief, used = brain.find_openers(words, picks, ccfg["name"], shared.claude_key(), topic=os.path.splitext(job.get("name") or "")[0],
                                                 research=bool(brand.get("research")))
                cost += sum(self.cost(u) for u in used)
            except Exception as e:  # noqa: the clips are still picked, each with its own opening
                log("no opening lines looked for: %s" % e)
            note = "" if shared.claude_key() else "There is no Claude key on the studio Mac, so the opening of the video was taken as the clip."
        if not picks:
            raise RuntimeError("No moment in this video could be picked as a clip.")
        if not req.get("moments") and locals().get("brief"):
            self.jset(jid, brief=brief)
        base = os.path.splitext(job.get("name") or "video")[0]
        fmt0 = brand.get("defaultFormat") or "full"
        for n, p in enumerate(picks, 1):
            title = " ".join(x for x in p["title"] if x) or base
            cid = self.db.add(JOBS, {
                "kind": "clip", "video": jid, "client": job.get("client") or "general", "n": n, "by": job.get("by"),
                "name": "%s_%s" % (safe(title), "full edit" if fmt0 == "full" else "caption clip"),
                "format": fmt0, "range": p["range"], "hook": p["hook"], "why": p["why"], "title": p["title"],
                "titles": p.get("titles") or [], "kindOf": p.get("kindOf") or "", "score": p.get("score") or {}, "below": bool(p.get("below")), "suggest": p.get("suggest") or "", "suggestWhy": p.get("suggestWhy") or "",
                "leads": p.get("leads") or [], "lead": p.get("lead"),
                "showTitle": fmt0 != "full" or bool(brand.get("titleOn")),
                "request": dict(req, format=fmt0), "seconds": round(p["range"][1] - p["range"][0], 1),
                "status": "skipped" if p.get("below") else "suggested", "todo": "", "progress": 0,      # below the bar: set aside on Clips until a person rescues it
                "createdAt": ST.now_ms() + n, "updatedAt": ST.now_ms()})
            try:
                self.step(jid, "picking", 0.5 + 0.5 * n / len(picks))
                self.pick_copy(cid, {"video": jid, "range": p["range"], "leads": p.get("leads") or [], "lead": p.get("lead")}, video=video, duration=info["duration"])
            except Exception as e:  # noqa: the clip is still picked; it just has no small copy to watch
                log("no small copy for clip %d: %s" % (n, e))
        self.jset(jid, status="done", progress=1, error="", clips=len([p for p in picks if not p.get("below")]), cost=round(cost, 4), note=note, thumb=self.thumb(video, info["duration"] * 0.12, 200),
                  info={"w": info["w"], "h": info["h"], "duration": round(info["duration"], 1)},
                  changes=fixed["changes"][:100], flags=fixed["flags"][:50], doneAt=ST.now_ms())
        log("picked %d clip(s) from %s" % (len(picks), job.get("name")))

    def short_in(self, jid, job, video, info, words, fixed, cost):
        """A short that is already cut and edited and only needs captions. It becomes one clip that
        skips Clips and Edit and waits on the Caption page."""
        base = os.path.splitext(job.get("name") or "video")[0]
        cid = self.db.add(JOBS, {
            "kind": "clip", "video": jid, "client": job.get("client") or "general", "n": 1, "by": job.get("by"),
            "name": "%s_captioned" % safe(base), "format": "short", "range": [0, round(info["duration"], 2)], "title": [base, ""],
            "hook": "", "why": "", "showTitle": False, "request": {}, "seconds": round(info["duration"], 1), "editOk": True,
            "thumb": self.thumb(video, min(1.0, info["duration"] / 2)), "status": "captioning", "todo": "caption", "progress": 0,
            "createdAt": ST.now_ms() + 1, "updatedAt": ST.now_ms()})
        self.db.set("%s/%s/data/words" % (JOBS, cid), {"words": words, "breaks": fixed["breaks"], "at": ST.now_ms()})
        cdir = os.path.join(WORK, "work", safe(cid))
        os.makedirs(cdir, exist_ok=True)
        edit = os.path.join(cdir, "edit.mp4")
        if os.path.exists(edit):
            os.remove(edit)
        try:
            os.link(video, edit)
        except OSError:
            shutil.copy2(video, edit)
        self.jset(jid, status="done", progress=1, error="", clips=1, cost=round(cost, 4), note="", captionOnly=True,
                  thumb=self.thumb(video, min(1.0, info["duration"] / 2), 200),
                  info={"w": info["w"], "h": info["h"], "duration": round(info["duration"], 1)},
                  changes=fixed["changes"][:100], flags=fixed["flags"][:50], doneAt=ST.now_ms())
        try:
            self.job_caption(cid, self.db.get("%s/%s" % (JOBS, cid)))
        except Exception as e:  # noqa: the short is in; its captions can be tried again from the Caption page
            self.jset(cid, status="failed", error=plain_error(e), progress=0, failedAt="caption")

    def cost(self, usage):
        u = usage or {}
        return u.get("in", 0) * PRICE_IN + u.get("out", 0) * PRICE_OUT

    # ---------------------------------------------------------- small pictures and small copies
    def thumb(self, video, t, width=120):
        """One frame as a small JPEG, kept on the record so every page can show a picture. '' if it fails."""
        try:
            png = os.path.join(WORK, "work", "thumb-%d.png" % os.getpid())
            subprocess.run([render.FFMPEG, "-y", "-v", "error", "-ss", "%.2f" % max(0, t), "-i", video, "-frames:v", "1",
                            "-vf", "scale=%d:-2" % width, png], capture_output=True, timeout=90)
            from PIL import Image
            buf = io.BytesIO()
            Image.open(png).convert("RGB").save(buf, "JPEG", quality=55)
            os.remove(png)
            return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
        except Exception:  # noqa
            return ""

    def hub_copy(self, jid, key, video, cdir, width=360, rate="700k"):
        """A small copy of `video` in the hub's storage, so a computer that is not the studio Mac can
        watch it. Returns its address, or '' in try-out mode or when it could not be stored."""
        if self.mode == "local":
            return ""
        try:
            small = os.path.join(cdir, "small-%s.mp4" % safe(key))
            made = subprocess.run([render.FFMPEG, "-y", "-v", "error", "-i", video, "-vf", "scale=%d:-2" % width, "-c:v", "h264_videotoolbox",
                                   "-b:v", rate, "-c:a", "aac_at", "-b:a", "96k", "-movflags", "+faststart", small], capture_output=True)
            if made.returncode != 0 or not os.path.exists(small):
                raise RuntimeError("the small copy could not be made")
            name = shared._preview_name("ae-%s-%s" % (jid, key))
            with open(small, "rb") as f:
                req = urllib.request.Request("%s?uploadType=media&name=%s" % (shared.PREVIEW_BUCKET, name), data=f.read(), method="POST",
                                             headers={"Authorization": "Firebase " + self.db.token(), "Content-Type": "video/mp4"})
            with urllib.request.urlopen(req, timeout=600) as r:
                tok = (json.load(r).get("downloadTokens") or "").split(",")[0]
            os.remove(small)
            return "%s/%s?alt=media&token=%s" % (shared.PREVIEW_BUCKET, name, tok) if tok else ""
        except Exception as e:  # noqa: the video is still made; it can be watched at the studio Mac
            log("no hub copy of %s %s: %s" % (jid, key, plain_error(e)))
            return ""

    def drop_copy(self, jid, key):
        if self.mode != "local":
            shared.preview_delete(self.db, "ae-%s-%s" % (jid, key))

    # ---------------------------------------------------------- 2. clips: a small copy of each picked moment
    def pick_copy(self, jid, job, video=None, duration=None):
        """The picked moment with three seconds either side, small, so Clips can play it and the
        start and end can be judged. Also the clip's picture."""
        if not video:
            vjob = self.db.get("%s/%s" % (JOBS, job["video"])) or {}
            video, _ = self.source_file(job["video"], vjob)
            duration = render.probe(video)["duration"]
        a, b = [float(x) for x in job["range"]]
        a0, b1 = max(0.0, a - 3), min(float(duration), b + 3)
        cdir = os.path.join(WORK, "work", safe(jid))
        os.makedirs(cdir, exist_ok=True)
        out = os.path.join(cdir, "pick.mp4")
        pre, gap, lead = 0.0, [], self.lead_of(job)
        size = "scale='if(gt(iw,ih),640,360)':-2"
        small = ["-c:v", "h264_videotoolbox", "-b:v", "900k", "-c:a", "aac_at", "-b:a", "96k", "-movflags", "+faststart"]
        if lead:                                             # an opening line is in place: it plays first in the small copy too, and is left out of its own place
            try:
                saved = self.db.get("%s/%s/data/words" % (JOBS, job["video"])) or {}
                wpath = os.path.join(cdir, "all-words.json")
                json.dump([[w["s"], w["e"], w["w"]] for w in saved.get("words") or []], open(wpath, "w"))
                l0, l1 = self.sound_bounds(video, wpath, *lead)
                rest = self.without(a0, b1, l0, l1)
                self.join(video, [(l0, l1)] + rest, out, small, size)
                pre = round(l1 - l0, 3)
                if len(rest) > 1 or rest[0] != (a0, b1):
                    gap = [round(max(l0, a0), 3), round(min(l1, b1), 3)]
            except Exception as e:  # noqa: the small copy is still made, without the line
                log("opening line left out of the small copy: %s" % e)
                pre, gap = 0.0, []
        if not pre:
            r = subprocess.run([render.FFMPEG, "-y", "-v", "error", "-ss", "%.3f" % a0, "-t", "%.3f" % (b1 - a0), "-i", video, "-vf", size] + small + [out], capture_output=True, text=True, timeout=900)
            if r.returncode != 0 or not os.path.exists(out):
                raise RuntimeError("The small copy of this moment could not be made.")
        old = self.db.get("%s/%s" % (JOBS, jid)) or {}
        url = ""
        if self.mode != "local":
            url = self.hub_copy(jid, "pick", out, cdir, 360, "700k")
        self.jset(jid, pick={"from": round(a0, 2), "to": round(b1, 2), "pre": pre, "gap": gap}, thumb=self.thumb(video, a + 1.0),
                  copies=dict(old.get("copies") or {}, pick=url))

    # ---------------------------------------------------------- 3. edit: cut, title, graphics
    def clip_parts(self, jid, job):
        vid = job["video"]
        vjob = self.db.get("%s/%s" % (JOBS, vid)) or {}
        video, _ = self.source_file(vid, vjob)
        saved = self.db.get("%s/%s/data/words" % (JOBS, vid)) or {}
        if not saved.get("words"):
            raise RuntimeError("This clip's video has not been listened to yet. Run the video again from Ingest.")
        cdir = os.path.join(WORK, "work", safe(jid))
        os.makedirs(cdir, exist_ok=True)
        words, breaks = saved["words"], saved.get("breaks") or []
        a, b = [float(x) for x in job["range"]]
        lead = self.lead_of(job)
        if lead and job.get("format") != "short":
            video, words, a, b = self.with_opening(video, words, cdir, lead, a, b)
            breaks = []
        if job.get("upto"):                                  # a preview of the look: only the opening seconds
            b = min(b, a + float(job["upto"]))
        return video, words, breaks, cdir, a, b

    def lead_of(self, job):
        """The opening line put in place on this clip, as [start, end] in the long-form video. None when the clip opens on its own first sentence."""
        leads, mine = job.get("leads") or [], (job.get("request") or {}).get("lead")      # a person's choice on Clips is kept on the request; -1 means no opening line
        try:
            i = int(job.get("lead") if mine is None else mine)
        except (TypeError, ValueError):
            return None
        if not 0 <= i < len(leads) or not leads[i].get("ok"):
            return None
        return [float(x) for x in leads[i]["range"]]

    def sound_bounds(self, video, words_json, a, b):
        """Where the words from a to b really start and stop in the sound, so a cut never lands on a word. The cutter's own rule, asked of the cutter."""
        code = ("import sys,json;sys.path.insert(0,sys.argv[1]);import reel_edit as r;"
                "print(json.dumps(r.kept_ranges(json.load(open(sys.argv[2])),float(sys.argv[3]),float(sys.argv[4]),False,sys.argv[5])))")
        r = subprocess.run([PY, "-c", code, os.path.dirname(REEL), words_json, "%.3f" % a, "%.3f" % b, video], capture_output=True, text=True,
                           env=dict(os.environ, FFMPEG=render.FFMPEG, FFPROBE=render.FFPROBE), timeout=600)
        try:
            x, y = json.loads(r.stdout.strip().splitlines()[-1])[0]
        except Exception:  # noqa
            raise RuntimeError("The opening line could not be found in the sound: %s" % ((r.stderr.strip().splitlines() or ["no answer"])[-1][:200]))
        return float(x), float(y)

    def with_opening(self, video, words, cdir, lead, a, b):
        """The clip with its opening line in front, as one file: (file, its words in the file's own time, start, end).
        Everything after this works on that file as if it were the footage, so the cutter, the graphics and the captions need no special case."""
        key = [round(float(x), 2) for x in (lead[0], lead[1], a, b)]
        out, note = os.path.join(cdir, "opening.mov"), os.path.join(cdir, "opening.json")
        try:
            old = json.load(open(note))
            if old["key"] == key and os.path.exists(out):
                return out, old["words"], old["a"], old["b"]
        except Exception:  # noqa: not made yet
            pass
        wpath = os.path.join(cdir, "all-words.json")
        json.dump([[w["s"], w["e"], w["w"]] for w in words], open(wpath, "w"))
        l0, l1 = self.sound_bounds(video, wpath, lead[0], lead[1])
        c0, c1 = self.sound_bounds(video, wpath, a, b)
        pieces = [(l0, l1)] + self.without(c0, c1, l0, l1)   # the line first, then the clip with the line taken out of its own place: never heard twice
        if len(pieces) < 2:
            raise RuntimeError("The opening line is the whole clip. Check the clip's start and end.")
        self.join(video, pieces, out, ["-c:v", "h264_videotoolbox", "-b:v", "45M", "-profile:v", "high", "-c:a", "pcm_s16le", "-ar", "48000"])
        is_line = lambda w: w["s"] >= lead[0] - 0.01 and (w["s"] + w["e"]) / 2 <= lead[1]
        made, at = [], 0.0
        for n, (x, y) in enumerate(pieces):
            for w in words:
                mid = (w["s"] + w["e"]) / 2
                if x - 0.02 <= mid <= y + 0.02 and (is_line(w) if n == 0 else (w["s"] >= a - 0.01 and mid <= b and not is_line(w))):
                    made.append(dict(w, s=round(max(0.0, w["s"] - x + at), 3), e=round(w["e"] - x + at, 3)))
            at += y - x
        if not made or not any(not is_line(w) for w in words if w["s"] >= a - 0.01 and (w["s"] + w["e"]) / 2 <= b):
            raise RuntimeError("There are no words in the opening line or in the clip. Check the clip's start and end.")
        a2, b2 = made[0]["s"], made[-1]["e"]
        json.dump({"key": key, "words": made, "a": a2, "b": b2}, open(note, "w"))
        return out, made, a2, b2

    def without(self, c0, c1, l0, l1):
        """The clip from c0 to c1 with the stretch l0 to l1 taken out, as one or two pieces. A line that sits outside the clip changes nothing."""
        if l1 <= c0 or l0 >= c1:
            return [(c0, c1)]
        return [(x, y) for x, y in ((c0, min(l0, c1)), (max(l1, c0), c1)) if y - x >= 0.25]

    def join(self, video, pieces, out, codec, size=""):
        """Several stretches of one video, end to end, as one file."""
        cmd, graph = [render.FFMPEG, "-y", "-v", "error"], ""
        for n, (x, y) in enumerate(pieces):
            cmd += ["-ss", "%.3f" % x, "-t", "%.3f" % (y - x), "-i", video]
            graph += "[%d:v]%ssetsar=1[v%d];" % (n, size + "," if size else "", n)
        graph += "".join("[v%d][%d:a]" % (n, n) for n in range(len(pieces))) + "concat=n=%d:v=1:a=1[v][a]" % len(pieces)
        r = subprocess.run(cmd + ["-filter_complex", graph, "-map", "[v]", "-map", "[a]"] + codec + [out], capture_output=True, text=True, timeout=1800)
        if r.returncode != 0 or not os.path.exists(out):
            raise RuntimeError("The opening line could not be joined to the clip: %s" % ((r.stderr.strip().splitlines() or ["FFmpeg stopped"])[-1][:200]))

    def font_file(self, name):
        hit = render._faces().get((name or "").lower()) or render._faces().get("inter tight bold")
        return hit[0] if hit else None

    def reel(self, cmd, spec_path):
        env = dict(os.environ, FFMPEG=render.FFMPEG, FFPROBE=render.FFPROBE)
        r = subprocess.run([PY, REEL, cmd, spec_path], capture_output=True, text=True, env=env, timeout=3600)
        with open(os.path.join(DATA, "logs", "reel.log"), "a") as fh:
            fh.write("\n--- %s %s %s\n%s\n%s" % (dt.datetime.now().isoformat(), cmd, spec_path, r.stdout[-6000:], r.stderr[-6000:]))
        return r

    def kind_of(self, job, brand):
        """(format, look) for this clip: the clip type and look chosen on Edit, else the client's usual."""
        req = job.get("request") or {}
        fmt = "short" if job.get("format") == "short" else req.get("format") or job.get("format") or "full"
        look = req.get("look") or brand["look"]
        if look not in OFFERED:                              # a clip or client still set to a look that is not offered now
            look = FULL_LOOK
        return fmt, (look, req.get("variant") or brand["variant"], (req.get("tier") or brand["tier"]).lower())

    def look_key(self, fmt, look):
        return "captioned" if fmt != "full" else "full/" + "/".join(look)

    def base_spec(self, video, words, cdir, fmt, rng, brand, req, out):
        json.dump([[w["s"], w["e"], w["w"]] for w in words], open(os.path.join(cdir, "words.json"), "w"))
        return {"source": video, "words": os.path.join(cdir, "words.json"), "format": fmt, "range": list(rng),
                "tighten": req.get("tighten", True), "captions": False, "sparse": bool(req.get("sparse")), "out": out,
                "brand": {"accent": brand["accent"], "warning": brand["warning"], "title1": brand["title1"], "title2": brand["title2"],
                          "background": brand["background"], "title_font": self.font_file(brand["titleFont"]),
                          "caption_font": self.font_file(brand["titleFont"]), "animation_font": self.font_file(brand["animationFont"])}}

    def clip_words(self, words, made, a, b):
        """Caption words in the clip's own time: only what was kept by the cuts."""
        mine = [w for w in words if w["s"] >= a - 0.01 and (w["s"] + w["e"]) / 2 <= b]
        ranges = made["ranges"]
        cap = [{"w": w["w"], "s": round(map_time(max(w["s"], x), ranges), 3), "e": round(map_time(min(w["e"], y), ranges), 3),
                **({"sp": w["sp"]} if w.get("sp") else {})}
               for w in mine for x, y in ranges if x - 0.02 <= (w["s"] + w["e"]) / 2 <= y + 0.02][:4000]
        skip = float(made.get("hook_end") or 0)              # the hook is typeset on screen, so the captions start after it
        return [dict(w, e=max(w["e"], w["s"] + 0.05)) for w in cap if w["s"] >= skip - 0.02]

    def job_strip(self, jid, job):
        """Approved on Clips: cut the moment out of the long-form video, with the pauses tightened and
        nothing drawn on it. This is the source the Edit page shows."""
        self.step(jid, "stripping")
        video, words, _, cdir, a, b = self.clip_parts(jid, job)
        brand, req = self.brand(job.get("client") or "general"), job.get("request") or {}
        if not [w for w in words if w["s"] >= a - 0.01 and (w["s"] + w["e"]) / 2 <= b]:
            raise RuntimeError("There are no words between those two times. Check the clip's start and end.")
        out = os.path.join(cdir, "strip.mp4")
        spec = dict(self.base_spec(video, words, cdir, "full", (a, b), brand, req, out), graphics=[])
        spec_path = os.path.join(cdir, "strip.json")
        json.dump(spec, open(spec_path, "w"), indent=1)
        r = self.reel("render", spec_path)
        if not os.path.exists(out) or not os.path.exists(out + ".edit.json"):
            raise RuntimeError("The clip could not be cut: %s" % ((r.stderr.strip().splitlines() or ["FFmpeg stopped"])[-1][:300]))
        made = json.load(open(out + ".edit.json"))
        self.db.set("%s/%s/data/words" % (JOBS, jid), {"words": self.clip_words(words, made, a, b), "breaks": [], "at": ST.now_ms()})
        copies = dict(job.get("copies") or {}, src=self.hub_copy(jid, "src", out, cdir))
        self.jset(jid, status="picked", todo="", progress=1, error="", seconds=round(made["duration"], 1), pieces=len(made["ranges"]),
                  cuts=[round(y - x, 2) for x, y in made["ranges"]][:60], thumb=self.thumb(video, a + 1.0) or job.get("thumb") or "",
                  copies=copies, strippedAt=ST.now_ms())
        log("stripped %s" % job.get("name"))

    def build(self, jid, job, cdir, rewrite=True, record=True, problems=None, extra_note=""):
        """Cut the clip and draw its title and graphics (no captions yet). With record=False nothing
        is saved on the clip: that is how a preview of the opening seconds is made."""
        video, words, _, _, a, b = self.clip_parts(jid, job)
        os.makedirs(cdir, exist_ok=True)
        ccfg, brand, req = self.client(job.get("client") or "general"), self.brand(job.get("client") or "general"), dict(job.get("request") or {})
        fmt, look = self.kind_of(job, brand)
        if fmt == "full" and look not in READY_LOOKS:
            raise RuntimeError("The %s look at the %s tier is not built on the studio Mac yet." % (look[0], look[2]))
        mine = [w for w in words if w["s"] >= a - 0.01 and (w["s"] + w["e"]) / 2 <= b]
        if not mine:
            raise RuntimeError("There are no words between those two times. Check the clip's start and end.")
        edit_path = os.path.join(cdir, "edit.mp4")
        spec = self.base_spec(video, words, cdir, fmt, (a, b), brand, req, edit_path)
        spec["look"] = {"id": look[0], "variant": look[1], "tier": look[2]}
        title = [t for t in (job.get("title") or []) if t]
        if title and (fmt == "captioned" or job.get("showTitle")):
            spec["title"] = title[:2]
        spec_path = os.path.join(cdir, "spec.json")
        saved = (self.db.get("%s/%s/data/spec" % (JOBS, jid)) or {}) if record else {}
        hooked = fmt == "full" and look[0] == HOOK_LOOK
        barred = fmt == "full" and look[0] in BARRED
        plain = fmt == "full" and look[0] == FULL_LOOK
        titled = barred or (plain and bool(job.get("showTitle")) and bool(title))      # these draw the light and bold title
        if plain:                                            # no graphics: the footage, its captions and (if asked for) the title are the whole look
            spec["sparse"] = True
            spec.pop("title", None)
            spec["look"] = {"id": "clinical-flat", "variant": "light", "tier": "basic"}
        if barred:                                           # no graphics: the bars and the title are the whole look
            spec["sparse"] = True
            spec.pop("title", None)
            spec["look"] = {"id": "clinical-flat", "variant": "light", "tier": "basic"}
        if hooked:                                           # no graphics and no title card: the hook is the opening
            spec["sparse"] = True
            spec.pop("title", None)
            spec["look"] = {"id": "clinical-flat", "variant": "light", "tier": "basic"}
        graphics = json.loads(saved["graphics"]) if saved.get("graphics") else []
        cost, notes = 0.0, []

        def check(g):
            """Write the spec and run the storyboard, which is the cheap check. Returns the problems found."""
            json.dump(dict(spec, graphics=g), open(spec_path, "w"), indent=1)
            r = self.reel("storyboard", spec_path)
            if r.returncode != 0:
                return [(r.stderr.strip().splitlines() or ["the storyboard could not be drawn"])[-1][:300]]
            return [l.split(" - ", 1)[1] for l in r.stdout.splitlines() if "fix before showing it - " in l]

        def keep(g):
            if record:
                self.db.set("%s/%s/data/spec" % (JOBS, jid), {"graphics": json.dumps(g), "at": ST.now_ms(),
                                                              **({"hook": json.dumps(spec["hook"])} if spec.get("hook") else {}),
                                                              **({"bars": json.dumps(spec["bars"]), "barsFrom": " ".join(title)} if spec.get("bars") else {})})
                self.save_storyboard(jid, edit_path + "_storyboard.png")

        fresh = fmt == "full" and not hooked and not barred and not plain and (rewrite or not saved.get("graphics"))
        repaired = False
        if hooked:
            graphics = []
            hook = json.loads(saved["hook"]) if saved.get("hook") and not rewrite else None
            if not hook:
                self.step(jid, "writing" if record else "previewing")
                hook, usage = brain.write_hook(mine, brand, ccfg["name"], shared.claude_key(), comments=problems, previous=json.loads(saved["hook"]) if saved.get("hook") else None)
                cost += self.cost(usage)
            spec["hook"] = dict(hook, pairing=look[1] if look[1] in HOOK_PAIRINGS else "signature", zoom=True)
            check(graphics)
        elif titled:
            graphics = []
            bars = json.loads(saved["bars"]) if saved.get("bars") and not rewrite else None
            line = " ".join(title)
            if bars and not problems and saved.get("barsFrom") is not None and saved["barsFrom"] != line:
                bars = None                                      # the title was retyped on the clip since: use the new words
            marks = bold_marks(job)
            if marks and line.strip():                           # a person chose the bold words: their title, word for word
                bars = {"text": " ".join(line.replace('"', "").split()), "bold": "", "marks": marks}
            elif bars and bars.get("marks"):
                bars = None                                      # the chosen words were cleared: Cody picks the phrase again
            if not bars:
                self.step(jid, "writing" if record else "previewing")
                bars, usage = brain.write_bar_title(line, mine, ccfg["name"], shared.claude_key(), comments=problems, previous=json.loads(saved["bars"]) if saved.get("bars") else None)
                cost += self.cost(usage)
            bars = {k: v for k, v in bars.items() if k not in ("full", "at", "square")}
            spec["bars"] = dict(bars, full=True, at=title_at(job)) if plain else dict(bars, square=True) if look[0] == SQUARE_LOOK else bars
            check(graphics)
        elif plain:
            graphics = []
            check(graphics)
        elif fmt == "full":
            if fresh:
                self.step(jid, "writing" if record else "previewing")
                req = self.with_notes(req, job.get("client") or "general", brand)
                if extra_note:
                    req["notes"] = (req.get("notes") or "") + "\n" + extra_note
                if problems and graphics:                       # a person's comments on the last version: do those, keep the rest
                    graphics, usage = brain.write_edit(mine, req, brand, ccfg["name"], shared.claude_key(), None, graphics, comments=problems, look=look)
                else:
                    graphics, usage = brain.write_edit(mine, req, brand, ccfg["name"], shared.claude_key(), look=look)
                cost += self.cost(usage)
                probs = check(graphics)
                if probs:                                           # one more go with the problems spelled out
                    repaired = True
                    graphics, usage = brain.write_edit(mine, req, brand, ccfg["name"], shared.claude_key(), probs, graphics, comments=problems, look=look)
                    cost += self.cost(usage)
                    check(graphics)
            else:
                probs = check(graphics)
                if probs and any("not found" in p or "unknown" in p for p in probs):
                    raise RuntimeError("The edit could not be drawn: %s" % probs[0])
        else:
            graphics = []
            check(graphics)
        keep(graphics)

        self.step(jid, "rendering" if record else "previewing", 0.3)
        r = self.reel("render", spec_path)
        if fresh and record and not repaired and not problems and r.returncode == 1 and os.path.exists(os.path.join(edit_path + "_qa", "qa.json")):
            probs = json.load(open(os.path.join(edit_path + "_qa", "qa.json"))).get("problems") or []
            if probs:                                               # the finished edit failed a check: one repair, then make it again
                self.step(jid, "writing", 0.8)
                try:
                    better, usage = brain.write_edit(mine, req, brand, ccfg["name"], shared.claude_key(), probs, graphics, look=look)
                    cost += self.cost(usage)
                    if better and not any("not found" in p or "unknown" in p for p in check(better)):
                        graphics = better
                        keep(graphics)
                    else:
                        check(graphics)
                except brain.BrainError as e:
                    log("repair skipped: %s" % e)
                    check(graphics)
                self.step(jid, "rendering", 0.5)
                r = self.reel("render", spec_path)
        if not os.path.exists(edit_path) or not os.path.exists(edit_path + ".edit.json"):
            raise RuntimeError("The edit could not be made: %s" % ((r.stderr.strip().splitlines() or ["FFmpeg stopped"])[-1][:300]))
        qa = {}
        try:
            qa = json.load(open(os.path.join(edit_path + "_qa", "qa.json")))
        except Exception:  # noqa
            pass
        notes += [p for p in (qa.get("problems") or [])][:12]       # never hidden: shown on the clip for a person to judge
        made = json.load(open(edit_path + ".edit.json"))
        return {"edit": edit_path, "graphics": graphics, "made": made, "cost": cost, "notes": notes, "fmt": fmt, "look": look,
                "cap": self.clip_words(words, made, a, b), "client": ccfg, "brand": brand}

    def burn(self, jid, ccfg, brand, edit_path, words, breaks, out_path, status, band=False, bars=False, plain=False, square=False):
        """Draw the captions in the client's look, inside the safe sides. Returns (output, look name)."""
        words, breaks = correct.tidy(words or [], breaks or [])
        if not words:
            raise RuntimeError("This clip has no words to caption.")
        look = looks.merged(ccfg.get("look"))
        look["waitForTitle"] = False
        look["maxWidth"] = min(float(look.get("maxWidth") or SAFE_WIDTH), SAFE_WIDTH)      # captions stay inside the safe sides
        if bars:                                             # Black Bars has its own captions: small, bold, tight, low on the footage
            from edit import bars as bars_look
            look = looks.merged(dict(bars_look.CAPTIONS, name="Black Bars Square" if square else "Black Bars")); look["waitForTitle"] = False
        elif plain:                                          # Full Screen: the same captions, in the caption band of the whole frame
            from edit import bars as bars_look
            look = looks.merged(dict(bars_look.CAPTIONS, name="Full Screen", position=CAPTION_BAND, positionBars=CAPTION_BAND)); look["waitForTitle"] = False
        elif band:                                           # a Full Edit: graphics sit just above the caption band, so the captions stay in it
            look["position"] = CAPTION_BAND
        if not bars and not plain and brand.get("captionPosition") not in (None, ""):
            look["position"] = look["positionBars"] = float(brand["captionPosition"])
        pages = layout.paginate(words, look, breaks)
        BURN_LOCK.acquire()
        found = render.footage_area
        if bars:                                             # the band is known exactly, so dark footage is never mistaken for bar
            top, tall = bars_look.band(square)
            render.footage_area = lambda video, info: (int(top * info["h"] / bars_look.H), int((top + tall) * info["h"] / bars_look.H))
        try:
            res = render.burn(edit_path, pages, look, out_path, progress=lambda p, lane=self.lane(): self.step(jid, status, p, force=False, lane=lane),
                              log_path=os.path.join(DATA, "logs", "ffmpeg.log"))
        finally:
            render.footage_area = found
            BURN_LOCK.release()
        return {"path": out_path, "name": os.path.basename(out_path), "w": res["w"], "h": res["h"],
                "duration": round(res["duration"], 2), "pages": res["pages"], "size": os.path.getsize(out_path)}, look.get("name") or ccfg["name"]

    def final_path(self, job, ccfg, fmt):
        out_dir = os.path.join(WORK, "finished", safe(ccfg["name"]), time.strftime("%Y-%m-%d"))
        os.makedirs(out_dir, exist_ok=True)
        title = " ".join(t for t in (job.get("title") or []) if t) or (job.get("name") or "clip").rsplit("_", 1)[0]
        name = "%s_%s" % (safe(title), {"full": "full edit", "short": "captioned"}.get(fmt, "caption clip"))
        return os.path.join(out_dir, name + ".mp4"), name

    def keep_version(self, jid, job, cdir, out_path, ver):
        """Each render is kept as vN beside the work files, with a small copy for other computers.
        Only the newest two small copies are kept in the hub's storage."""
        shutil.copy2(out_path, os.path.join(cdir, "v%d.mp4" % ver))
        copies = dict(job.get("copies") or {})
        copies["v%d" % ver] = self.hub_copy(jid, "v%d" % ver, out_path, cdir, 540, "1500k")
        for k in [k for k in copies if re.match(r"^v\d+$", k) and int(k[1:]) < ver - 1]:
            self.drop_copy(jid, k)
            copies.pop(k)
        return copies

    def said_near(self, jid, t):
        cap = (self.db.get("%s/%s/data/words" % (JOBS, jid)) or {}).get("words") or []
        near = [w["w"] for w in cap if t - 1.0 <= w["s"] <= t + 2.5]
        return " ".join(near[:10])

    def job_edit(self, jid, job, rewrite=True):
        """Render: cut, title and graphics. No captions: those are drawn once the edit is approved, and first seen on the
        Caption page (Daniel, Dec 28). The result is the next numbered version and waits on the Edit page for review.
        Open comments go to Claude with the last version."""
        cdir = os.path.join(WORK, "work", safe(jid))
        comments = list(job.get("comments") or [])
        todo = [c for c in comments if not c.get("fixedIn")]
        problems = []
        for c in todo:
            said = self.said_near(jid, float(c.get("t") or 0))
            problems.append("%s%s" % (c.get("text") or "", ' (left at the moment the speaker says "%s")' % said if said else ""))
        B = self.build(jid, job, cdir, rewrite=rewrite, problems=problems if rewrite else None)
        ccfg, brand, fmt, look = B["client"], B["brand"], B["fmt"], B["look"]
        self.db.set("%s/%s/data/words" % (JOBS, jid), {"words": B["cap"], "breaks": [], "at": ST.now_ms()})
        name = self.final_path(job, ccfg, fmt)[1]
        ver = int(job.get("ver") or 0) + 1
        copies = self.keep_version(jid, job, cdir, B["edit"], ver)
        made, shown = B["made"], " · ".join(x.replace("-", " ").title() for x in look) if fmt == "full" else "Caption clip"
        versions = (job.get("versions") or [])[-19:] + [{"v": ver, "at": ST.now_ms(), "look": shown, "seconds": round(made["duration"], 1),
                                                        "graphics": len(B["graphics"]), "fixed": len(todo)}]
        self.jset(jid, status="edit-check", todo="", progress=1, error="", editOk=False, ver=ver, versions=versions, copies=copies,
                  comments=[dict(c, fixedIn=ver) if not c.get("fixedIn") else c for c in comments][-60:],
                  name=name, format=fmt, readyAt=ST.now_ms(), editedAt=ST.now_ms(),
                  cost=round(float(job.get("cost") or 0) + B["cost"], 4), qa=B["notes"], graphics=len(B["graphics"]),
                  seconds=round(made["duration"], 1), pieces=len(made["ranges"]), cuts=[round(y - x, 2) for x, y in made["ranges"]][:60],
                  marks=[{"t0": round(g["t0"], 2), "t1": round(g["t1"], 2), "type": g["type"]} for g in made.get("graphics") or []][:40],
                  look=shown)
        log("rendered %s v%d (%d graphics, %d QA notes)" % (name, ver, len(B["graphics"]), len(B["notes"])))

    def job_preview(self, jid, job):
        """The opening seconds of this clip in the look picked on Edit, as a real render, so the look
        can be judged before a full render is spent on it."""
        self.step(jid, "previewing")
        pdir = os.path.join(WORK, "work", safe(jid), "pv")
        j2 = dict(job, upto=7.0)
        back = "edit-check" if job.get("ver") else "picked"
        try:
            B = self.build(jid, j2, pdir, rewrite=True, record=False,
                           extra_note="This is only the opening seconds of the clip, for a quick preview of the look. Write one or two graphics.")
            out = B["edit"]                                      # like the render on Edit: the cut and the title, no captions
        except Exception as e:  # noqa: a preview that fails must not lose the clip's place
            self.jset(jid, status=back, todo="", progress=1, pv={"key": "", "error": plain_error(e), "at": ST.now_ms()})
            log("preview failed for %s: %s" % (job.get("name"), e))
            return
        copies = dict(job.get("copies") or {}, pv=self.hub_copy(jid, "pv", out, pdir))
        self.jset(jid, status=back, todo="", progress=1, copies=copies, cost=round(float(job.get("cost") or 0) + B["cost"], 4),
                  pv={"key": self.look_key(B["fmt"], B["look"]) + ("/t" if B["fmt"] != "full" or j2.get("showTitle") else "") + ("/b" + ".".join(str(i) for i in bold_marks(j2)) if B["fmt"] == "full" and (B["look"][0] in BARRED or (B["look"][0] == FULL_LOOK and j2.get("showTitle"))) and bold_marks(j2) else "") + ("/p%s" % title_at(j2) if B["fmt"] == "full" and B["look"][0] == FULL_LOOK and j2.get("showTitle") and title_at(j2) else ""), "at": ST.now_ms(), "seconds": round(B["made"]["duration"], 1)})
        log("preview made for %s" % job.get("name"))

    def save_storyboard(self, jid, png):
        """A small JPEG of the storyboard sheet, kept on the record so any computer can see it."""
        if not os.path.exists(png):
            return
        from PIL import Image
        im = Image.open(png).convert("RGB")
        im.thumbnail((1500, 1500))
        for q in (72, 55, 40):
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=q)
            if buf.tell() < 520_000:
                break
        self.db.set("%s/%s/data/storyboard" % (JOBS, jid), {"jpeg": base64.b64encode(buf.getvalue()).decode(), "at": ST.now_ms()})

    # ---------------------------------------------------------- 4. caption: words changed by hand, drawn again on the same version
    def job_caption(self, jid, job):
        ccfg, brand = self.client(job.get("client") or "general"), self.brand(job.get("client") or "general")
        cdir = os.path.join(WORK, "work", safe(jid))
        edit_path = os.path.join(cdir, "edit.mp4")
        if not os.path.exists(edit_path):
            raise RuntimeError("The edit is no longer on the studio Mac. Open the clip in Edit and render it again.")
        saved = self.db.get("%s/%s/data/words" % (JOBS, jid)) or {}
        self.step(jid, "captioning")
        fmt, look = self.kind_of(job, brand)
        out_path, name = self.final_path(job, ccfg, fmt)
        old = moved((job.get("output") or {}).get("path"))
        output, look_name = self.burn(jid, ccfg, brand, edit_path, saved.get("words"), saved.get("breaks"), out_path, "captioning", band=fmt == "full", bars=fmt == "full" and look[0] in BARRED, plain=fmt == "full" and look[0] == FULL_LOOK, square=look[0] == SQUARE_LOOK)
        if old and old != out_path and os.path.realpath(old).startswith(os.path.realpath(WORK)) and os.path.exists(old):
            os.remove(old)
        ver = int(job.get("ver") or 0) or 1
        copies = self.keep_version(jid, job, cdir, out_path, ver)
        nxt = "review" if job.get("editOk") else "edit-check"
        self.jset(jid, status=nxt, todo="", progress=1, output=output, name=name, error="", captionLook=look_name, ver=ver, copies=copies,
                  version=int(job.get("version") or 0) + 1, readyAt=ST.now_ms())
        log("captions drawn again on %s -> %s" % (name, nxt))

    # ---------------------------------------------------------- 6. deliver: only ever after Approve
    def approved_file(self, job):
        out = dict(job.get("output") or {}); out["path"] = moved(out.get("path"))
        if not job.get("approvedBy") or not job.get("approvedAt"):
            raise RuntimeError("This clip has not been approved, so it was not sent anywhere.")
        if not os.path.exists(out.get("path") or "") or not os.path.realpath(out["path"]).startswith(os.path.realpath(WORK)):
            raise RuntimeError("The finished file is no longer on the studio Mac. Make the captions again from the Caption tab.")
        return out

    def job_send(self, jid, job):
        out = self.approved_file(job)
        if not job.get("dest"):
            raise RuntimeError("No Frame.io folder was chosen for this clip.")
        self.step(jid, "sending")
        up = shared.frameio_upload(job["dest"], out["path"])
        out.update(frameioId=up["id"], url=up["url"])
        out.pop("preview", None)
        for k in list(job.get("copies") or {}):               # the small copies in the hub's storage are no longer needed
            self.drop_copy(jid, k)
        self.jset(jid, status="delivered", todo="", progress=1, output=out, error="", deliveredAt=ST.now_ms(), copies={})
        log("sent %s to Frame.io" % job.get("name"))

    def job_link(self, jid, job):
        """A full-quality copy in the hub's own storage, so it can be downloaded from any computer."""
        out = self.approved_file(job)
        self.step(jid, "sending")
        name = urllib.parse.quote("vault/caption-preview-ae-%s-full/preview.mp4" % jid, safe="")
        with open(out["path"], "rb") as f:
            req = urllib.request.Request("%s?uploadType=media&name=%s" % (shared.PREVIEW_BUCKET, name), data=f.read(), method="POST",
                                         headers={"Authorization": "Firebase " + self.db.token(), "Content-Type": "video/mp4"})
        with urllib.request.urlopen(req, timeout=900) as r:
            tok = (json.load(r).get("downloadTokens") or "").split(",")[0]
        if not tok:
            raise RuntimeError("The hub's storage gave no address for the file.")
        out["download"] = "%s/%s?alt=media&token=%s" % (shared.PREVIEW_BUCKET, name, tok)
        self.jset(jid, status="approved", todo="", progress=1, output=out, error="")

    # ---------------------------------------------------------- housekeeping
    def cleanup(self):
        """Source copies, dropped files and work files go after a week. Finished videos are kept.
        Only ever deletes inside the work folder."""
        if not drive_ready():
            return
        cutoff = time.time() - KEEP_DAYS * 86400
        for sub in ("source", "inbox", "work"):
            root = os.path.join(WORK, sub)
            for name in os.listdir(root):
                p = os.path.join(root, name)
                if os.path.isdir(p) and os.path.getmtime(p) < cutoff and os.path.realpath(p).startswith(os.path.realpath(WORK)):
                    shutil.rmtree(p, ignore_errors=True)


# ---------------------------------------------------------------- this Mac's page (localhost only)
def make_handler(runner):
    root = os.path.dirname(HERE)

    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _origin(self):
            o = self.headers.get("Origin")
            return o if o in ORIGINS else None

        def _send(self, code, body=b"", ctype="application/json", extra=None):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if self._origin():
                self.send_header("Access-Control-Allow-Origin", self._origin())
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-File-Name, X-Batch")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Private-Network", "true")
                self.send_header("Vary", "Origin")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _allowed(self):
            # A page on another site must not be able to drive this Mac. Same-origin requests carry no Origin.
            o = self.headers.get("Origin")
            return o is None or o in ORIGINS

        def do_OPTIONS(self):
            self._send(204)

        def do_GET(self):
            if not self._allowed():
                return self._send(403, {"error": "not allowed from this page"})
            u = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(u.query))
            try:
                if u.path == "/health":
                    return self._send(200, {"ok": True, "app": "auto-editor", "version": VERSION, "mode": runner.mode, "work": WORK, "drive": drive_ready(), "t9": t9_usable()})
                if u.path == "/api/list" and runner.mode == "local":
                    return self._send(200, [dict(d, id=i) for i, d in runner.db.list(q["col"])])
                if u.path == "/api/get" and runner.mode == "local":
                    return self._send(200, runner.db.get(q["path"]) or {})
                if u.path == "/video":
                    return self.video(q.get("job", ""), q.get("which", "final"))
                if u.path in ("/", "/cody.html"):
                    return self._send(200, open(os.path.join(root, "cody.html"), "rb").read(), "text/html; charset=utf-8")
                if u.path.startswith("/auto-editor/examples/") and u.path.endswith(".mp4"):      # the style examples the Edit page shows
                    ex = os.path.join(HERE, "examples", os.path.basename(u.path))
                    if os.path.exists(ex):
                        return self._send(200, open(ex, "rb").read(), "video/mp4")
                asset = os.path.join(root, os.path.basename(u.path))
                if u.path.count("/") == 1 and asset.endswith(".png") and os.path.exists(asset):
                    return self._send(200, open(asset, "rb").read(), "image/png")
                self._send(404, {"error": "not found"})
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:  # noqa
                self._send(500, {"error": plain_error(e)})

        def video(self, jid, which):
            job = runner.db.get("%s/%s" % (JOBS, jid)) or {}
            path = moved((job.get("output") or {}).get("path") or "")
            cdir = os.path.join(WORK, "work", safe(jid))
            if which in ("pick", "strip"):
                path = os.path.join(cdir, which + ".mp4")
            elif which == "pv":
                path = os.path.join(cdir, "pv", "pv.mp4")
            elif re.match(r"^v\d+$", which):
                path = os.path.join(cdir, which + ".mp4")
            elif which == "edit" or not path:
                path = os.path.join(cdir, "edit.mp4")
            if not os.path.realpath(path).startswith(os.path.realpath(WORK)) or not os.path.exists(path):
                return self._send(404, {"error": "That video is not on the studio Mac any more."})
            size = os.path.getsize(path)
            start, end = 0, size - 1
            m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
            if m and (m.group(1) or m.group(2)):
                start = int(m.group(1)) if m.group(1) else max(0, size - int(m.group(2)))
                end = min(int(m.group(2)), size - 1) if m.group(1) and m.group(2) else size - 1
            self.send_response(206 if m else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if "download" in self.path:
                self.send_header("Content-Disposition", 'attachment; filename="%s"' % safe(os.path.basename(path)))
            if m:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            if self._origin():
                self.send_header("Access-Control-Allow-Origin", self._origin())
            self.end_headers()
            with open(path, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)

        def do_POST(self):
            if not self._allowed():
                return self._send(403, {"error": "not allowed from this page"})
            u = urllib.parse.urlparse(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            try:
                if u.path == "/upload":      # a file dropped on the hub page while sitting at this Mac
                    name = safe(urllib.parse.unquote(self.headers.get("X-File-Name") or ""))
                    batch = safe(self.headers.get("X-Batch") or "loose")
                    if not name.lower().endswith(VIDEO_EXT):
                        self.rfile.read(n)
                        return self._send(400, {"error": "Only MP4 and MOV videos can be edited."})
                    make_room()
                    d = os.path.join(WORK, "inbox", batch)
                    os.makedirs(d, exist_ok=True)
                    with open(os.path.join(d, name + ".part"), "wb") as out:
                        left = n
                        while left > 0:
                            chunk = self.rfile.read(min(1 << 20, left))
                            if not chunk:
                                break
                            out.write(chunk)
                            left -= len(chunk)
                    os.replace(os.path.join(d, name + ".part"), os.path.join(d, name))
                    return self._send(200, {"file": name, "size": n})
                body = json.loads(self.rfile.read(n) or b"{}")
                if u.path == "/reveal":
                    job = runner.db.get("%s/%s" % (JOBS, body.get("job", ""))) or {}
                    path = moved((job.get("output") or {}).get("path") or "")
                    if path and os.path.realpath(path).startswith(os.path.realpath(WORK)) and os.path.exists(path):
                        subprocess.run(["open", "-R", path])
                        return self._send(200, {"ok": True})
                    return self._send(404, {"error": "That video is not on the studio Mac any more."})
                if runner.mode == "local" and u.path == "/api/set":
                    runner.db.set(body["path"], body["data"], merge=bool(body.get("merge")))
                    return self._send(200, {"ok": True})
                if runner.mode == "local" and u.path == "/api/add":
                    return self._send(200, {"id": runner.db.add(body["col"], body["data"])})
                if runner.mode == "local" and u.path == "/api/delete":
                    runner.db.delete(body["path"])
                    return self._send(200, {"ok": True})
                self._send(404, {"error": "not found"})
            except Exception as e:  # noqa
                self._send(500, {"error": plain_error(e)})
    return H


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    runner = Runner()
    srv = Server(("127.0.0.1", PORT), make_handler(runner))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    awake = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])   # the Mac stays awake while the runner runs
    try:
        runner.loop()
    finally:
        awake.terminate()


if __name__ == "__main__":
    main()
