#!/usr/bin/python3
"""The Darkroom runner (the Auto Editor of the hub): runs on the studio Mac (the M3) and works the edit queue.

The hub page (darkroom.html) is the front end. It writes one record per raw video and the runner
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

A clip's status says which tab of the page it sits in:
  suggested > (queued/writing/rendering) > edit-check > (captioning) > caption-check > review
  > approved > (sending) > delivered.   Also: failed, skipped.
The runner only ever picks up records whose status is "queued"; `todo` says what to do with one."""
import base64
import datetime as dt
import http.server
import io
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
VERSION = "1.0.0"
SAFE_WIDTH = 72        # percent of the frame width inside the Instagram Reel safe sides
PORT = int(os.environ.get("AUTOEDIT_PORT", "8772"))
DATA = os.environ.get("AUTOEDIT_DATA") or os.path.expanduser("~/Library/Application Support/Anomaly Studio Hub/auto-editor")
WORK = os.environ.get("AUTOEDIT_WORK") or os.path.expanduser("~/Movies/Auto Editor")
PY = "/usr/bin/python3"
REEL = os.path.join(HERE, "edit", "reel_edit.py")
ORIGINS = ("https://anomalycreativeco.github.io", "http://localhost:8646", "http://localhost:8647",
           "http://localhost:%d" % PORT, "http://127.0.0.1:%d" % PORT)
VIDEO_EXT = (".mp4", ".mov", ".m4v")
PRICE_IN, PRICE_OUT = 4.0 / 1e6, 20.0 / 1e6     # Claude Opus 5.5, dollars per token
KEEP_DAYS = 7
JOBS, CLIENTS, BRANDS, SETTINGS = "autoEditJobs", "captionClients", "autoEditClients", "autoEditSettings"
WORKING = ("fetching", "listening", "fixing", "picking", "writing", "rendering", "captioning", "sending", "listing")
DEFAULT_BRAND = {"accent": "#3A86FF", "warning": "#F2994A", "title1": "#FFFFFF", "title2": "#3A86FF", "background": "#000000",
                 "titleFont": "Inter Tight Bold", "animationFont": "Inter Tight Bold", "look": "clinical-flat",
                 "variant": "light", "tier": "basic",
                 # Captions sit where the client's caption look puts them (Anomaly's safe-zone caption band is
                 # 67 to 76 percent down; the graphics and the clip title are drawn clear of it). A number
                 # here moves one client's captions in edits only; empty means "as the look says".
                 "captionPosition": ""}
READY_LOOKS = {("clinical-flat", "light", "basic")}      # what this runner can build today


def log(msg):
    print("%s  %s" % (dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def safe(name):
    return re.sub(r"[^A-Za-z0-9 ._()+-]+", "_", name or "").strip(" .") or "video"


def plain_error(e):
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
        for d in ("inbox", "source", "work", "finished"):
            os.makedirs(os.path.join(WORK, d), exist_ok=True)
        os.makedirs(os.path.join(DATA, "logs"), exist_ok=True)
        self.db, self.mode = shared.hub_store(os.path.join(DATA, "localdb"))
        self.state, self.current, self.last_beat = "idle", None, 0
        render.FONT_DIRS.insert(0, os.path.join(HERE, "fonts"))
        if self.mode == "local" and not self.db.list(CLIENTS):                      # an empty try-out store: one client to test with
            self.db.set(CLIENTS + "/general", {"name": "General", "look": dict(looks.GENERAL), "updatedAt": ST.now_ms()})

    # ---------------------------------------------------------- records
    def jset(self, jid, **f):
        self.db.update("%s/%s" % (JOBS, jid), dict(f, updatedAt=ST.now_ms()))

    def step(self, jid, status, p=0.0, force=True):
        now = time.time()
        if force or now - getattr(self, "_last_p", 0) > (1.0 if self.mode == "local" else 4.0):
            self._last_p = now
            self.db.update("%s/%s" % (JOBS, jid), {"status": status, "progress": round(float(p), 3)})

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
                "at": ST.now_ms(), "version": VERSION, "state": self.state, "job": self.current, "mode": self.mode,
                "mac": subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True).stdout.strip(),
                "connections": shared.status(), "looks": ["%s/%s/%s" % x for x in sorted(READY_LOOKS)],
                "fonts": render.font_names()[:400]})
        except Exception as e:  # noqa: a missed heartbeat must not stop the work
            log("heartbeat not saved: %s" % e)

    # ---------------------------------------------------------- the queue
    def loop(self):
        log("Darkroom runner %s · %s · page on http://localhost:%d" % (VERSION, self.mode, PORT))
        try:
            for status in WORKING:           # a job that was mid-flight when the Mac restarted goes back in the queue
                for jid, j in self.db.query(JOBS, "status", status):
                    self.jset(jid, status="queued", progress=0)
                    log("requeued after restart: %s" % j.get("name"))
        except Exception as e:  # noqa
            log("could not check for interrupted jobs: %s" % e)
        idle = 0
        while True:
            try:
                self.heartbeat()
                jobs = self.db.query(JOBS, "status", "queued")
                if not jobs:
                    idle += 1
                    if idle % 300 == 1:
                        self.cleanup()
                    time.sleep(2 if self.mode == "local" else 6)
                    continue
                idle = 0
                # quick things first (a folder listing, a send), then clips already under way, then new videos
                rank = {"list": 0, "send": 1, "link": 1, "caption": 2, "render": 3, "edit": 4}
                jobs.sort(key=lambda x: (rank.get(x[1].get("todo") or x[1].get("kind"), 5), x[1].get("createdAt") or 0))
                self.run_job(*jobs[0])
            except Exception:  # noqa: the loop itself never dies
                log("loop error:\n" + traceback.format_exc())
                time.sleep(10)

    def run_job(self, jid, job):
        kind, todo = job.get("kind") or "video", job.get("todo")
        self.current, self.state = job.get("name") or jid, "working"
        self.heartbeat(force=True)
        log("start %s (%s %s)" % (job.get("name"), kind, todo or ""))
        try:
            if kind == "list":
                self.job_list(jid, job)
            elif kind == "video":
                self.job_video(jid, job)
            elif todo == "send":
                self.job_send(jid, job)
            elif todo == "link":
                self.job_link(jid, job)
            elif todo == "caption":
                self.job_caption(jid, job)
            else:
                self.job_edit(jid, job, rewrite=todo != "render")
        except Exception as e:  # noqa: this one failed; the next still runs
            log("FAILED %s:\n%s" % (job.get("name"), traceback.format_exc()))
            self.jset(jid, status="failed", error=plain_error(e), progress=0, failedAt=todo or kind)
        self.current, self.state = None, "idle"
        self.heartbeat(force=True)

    # ---------------------------------------------------------- look in a Frame.io folder
    def job_list(self, jid, job):
        self.jset(jid, status="listing")
        files, account, seen = [], None, set()
        for link in [x for x in (job.get("folders") or []) if x]:
            found = shared.frameio_list(link, deep=bool(job.get("deep")))
            account = found["account"]
            for f in found["files"]:
                if f["id"] not in seen:
                    seen.add(f["id"])
                    files.append(dict(f, folder=link))
        self.jset(jid, status="listed", files=files[:400], account=account)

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
                                                lambda p: self.step(jid, "fetching", p, force=False))
            return video, wdir
        video = os.path.join(WORK, "inbox", safe(src.get("batch") or "loose"), safe(src.get("file") or ""))
        if not os.path.exists(video):
            raise RuntimeError("The dropped file is no longer on the studio Mac. Drop it in again.")
        return video, wdir

    def job_video(self, jid, job):
        ccfg = self.client(job.get("client") or "general")
        req = job.get("request") or {}
        video, wdir = self.source_file(jid, job)
        info = render.probe(video)
        self.step(jid, "listening")
        heard = transcribe.transcribe(video, progress=lambda p: self.step(jid, "listening", p, force=False),
                                      cache=os.path.join(wdir, "heard.json"))
        if not heard["words"]:
            raise RuntimeError("No speech was found in this video, so there is nothing to edit.")
        self.step(jid, "fixing")
        fixed = correct.correct(heard["words"], ccfg, shared.claude_key())
        words, cost = fixed["words"], self.cost(fixed["usage"])
        self.db.set("%s/%s/data/words" % (JOBS, jid), {"words": words, "breaks": fixed["breaks"], "at": ST.now_ms()})
        self.step(jid, "picking")
        if req.get("moments"):                                   # the editor gave the times
            picks = [{"range": [float(m["start"]), float(m["end"])], "hook": "", "why": "Times given by the editor.", "title": ["", ""]}
                     for m in req["moments"] if float(m.get("end") or 0) > float(m.get("start") or 0)]
            note = ""
        else:
            picks, usage = brain.pick_moments(words, req, ccfg["name"], shared.claude_key())
            cost += self.cost(usage)
            note = "" if shared.claude_key() else "There is no Claude key on the studio Mac, so the opening of the video was taken as the clip."
        if not picks:
            raise RuntimeError("No moment in this video could be picked as a clip.")
        auto = not req.get("stops")
        base = os.path.splitext(job.get("name") or "video")[0]
        for n, p in enumerate(picks, 1):
            title = " ".join(x for x in p["title"] if x) or base
            self.db.add(JOBS, {
                "kind": "clip", "video": jid, "client": job.get("client") or "general", "n": n, "by": job.get("by"),
                "name": "%s_%s" % (safe(title), "full edit" if req.get("format", "full") == "full" else "clip%d" % n),
                "format": req.get("format", "full"), "range": p["range"], "hook": p["hook"], "why": p["why"], "title": p["title"],
                "request": req, "auto": auto, "seconds": round(p["range"][1] - p["range"][0], 1),
                "status": "queued" if auto else "suggested", "todo": "edit", "progress": 0,
                "createdAt": ST.now_ms() + n, "updatedAt": ST.now_ms()})
        self.jset(jid, status="done", progress=1, error="", clips=len(picks), cost=round(cost, 4), note=note,
                  info={"w": info["w"], "h": info["h"], "duration": round(info["duration"], 1)},
                  changes=fixed["changes"][:100], flags=fixed["flags"][:50], doneAt=ST.now_ms())
        log("picked %d clip(s) from %s" % (len(picks), job.get("name")))

    def cost(self, usage):
        u = usage or {}
        return u.get("in", 0) * PRICE_IN + u.get("out", 0) * PRICE_OUT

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
        return video, saved["words"], saved.get("breaks") or [], cdir

    def font_file(self, name):
        hit = render._faces().get((name or "").lower()) or render._faces().get("inter tight bold")
        return hit[0] if hit else None

    def reel(self, cmd, spec_path):
        env = dict(os.environ, FFMPEG=render.FFMPEG, FFPROBE=render.FFPROBE)
        r = subprocess.run([PY, REEL, cmd, spec_path], capture_output=True, text=True, env=env, timeout=3600)
        with open(os.path.join(DATA, "logs", "reel.log"), "a") as fh:
            fh.write("\n--- %s %s %s\n%s\n%s" % (dt.datetime.now().isoformat(), cmd, spec_path, r.stdout[-6000:], r.stderr[-6000:]))
        return r

    def job_edit(self, jid, job, rewrite=True):
        video, words, _, cdir = self.clip_parts(jid, job)
        ccfg, brand, req = self.client(job.get("client") or "general"), self.brand(job.get("client") or "general"), job.get("request") or {}
        fmt = job.get("format") or "full"
        look = (req.get("look") or brand["look"], req.get("variant") or brand["variant"], (req.get("tier") or brand["tier"]).lower())
        if fmt == "full" and look not in READY_LOOKS:
            raise RuntimeError("The %s look at the %s tier is not built on the studio Mac yet. Clinical Flat, Light, Basic is." % (look[0], look[2]))
        a, b = [float(x) for x in job["range"]]
        mine = [w for w in words if w["s"] >= a - 0.01 and (w["s"] + w["e"]) / 2 <= b]
        if not mine:
            raise RuntimeError("There are no words between those two times. Check the clip's start and end.")
        out_dir = os.path.join(WORK, "finished", safe(ccfg["name"]), time.strftime("%Y-%m-%d"))
        os.makedirs(out_dir, exist_ok=True)
        edit_path = os.path.join(cdir, "edit.mp4")
        json.dump([[w["s"], w["e"], w["w"]] for w in words], open(os.path.join(cdir, "words.json"), "w"))
        spec = {"source": video, "words": os.path.join(cdir, "words.json"), "format": fmt, "range": [a, b],
                "tighten": req.get("tighten", True), "captions": False, "sparse": bool(req.get("sparse")), "out": edit_path,
                "brand": {"accent": brand["accent"], "warning": brand["warning"], "title1": brand["title1"], "title2": brand["title2"],
                          "background": brand["background"], "title_font": self.font_file(brand["titleFont"]),
                          "caption_font": self.font_file(brand["titleFont"]), "animation_font": self.font_file(brand["animationFont"])}}
        title = [t for t in (job.get("title") or []) if t]
        if fmt == "captioned" and title:
            spec["title"] = title[:2]
        spec_path = os.path.join(cdir, "spec.json")
        saved = self.db.get("%s/%s/data/spec" % (JOBS, jid)) or {}
        graphics = json.loads(saved["graphics"]) if saved.get("graphics") else []
        cost, notes = float(job.get("cost") or 0), []

        def check(g):
            """Write the spec and run the storyboard, which is the cheap check. Returns the problems found."""
            json.dump(dict(spec, graphics=g), open(spec_path, "w"), indent=1)
            r = self.reel("storyboard", spec_path)
            if r.returncode != 0:
                return [(r.stderr.strip().splitlines() or ["the storyboard could not be drawn"])[-1][:300]]
            return [l.split(" - ", 1)[1] for l in r.stdout.splitlines() if "fix before showing it - " in l]

        fresh = fmt == "full" and (rewrite or not saved.get("graphics"))
        repaired = False
        if fmt == "full":
            if rewrite or not saved.get("graphics"):
                self.step(jid, "writing")
                graphics, usage = brain.write_edit(mine, req, brand, ccfg["name"], shared.claude_key())
                cost += self.cost(usage)
                probs = check(graphics)
                if probs:                                           # one more go with the problems spelled out
                    repaired = True
                    self.step(jid, "writing", 0.6)
                    graphics, usage = brain.write_edit(mine, req, brand, ccfg["name"], shared.claude_key(), probs, graphics)
                    cost += self.cost(usage)
                    check(graphics)
            else:
                self.step(jid, "writing", 0.8)
                probs = check(graphics)
                if probs and any("not found" in p or "unknown" in p for p in probs):
                    raise RuntimeError("The edit could not be drawn: %s" % probs[0])
        else:
            graphics = []
            check(graphics)
        self.db.set("%s/%s/data/spec" % (JOBS, jid), {"graphics": json.dumps(graphics), "at": ST.now_ms()})
        self.save_storyboard(jid, edit_path + "_storyboard.png")

        self.step(jid, "rendering")
        r = self.reel("render", spec_path)
        if fresh and not repaired and r.returncode == 1 and os.path.exists(os.path.join(edit_path + "_qa", "qa.json")):
            probs = json.load(open(os.path.join(edit_path + "_qa", "qa.json"))).get("problems") or []
            if probs:                                               # the finished edit failed a check: one repair, then make it again
                self.step(jid, "writing", 0.8)
                try:
                    better, usage = brain.write_edit(mine, req, brand, ccfg["name"], shared.claude_key(), probs, graphics)
                    cost += self.cost(usage)
                    if better and not any("not found" in p or "unknown" in p for p in check(better)):
                        graphics = better
                        self.db.set("%s/%s/data/spec" % (JOBS, jid), {"graphics": json.dumps(graphics), "at": ST.now_ms()})
                        self.save_storyboard(jid, edit_path + "_storyboard.png")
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
        # caption words in the clip's own time: only what was kept by the cuts
        ranges = made["ranges"]
        cap = [{"w": w["w"], "s": round(map_time(max(w["s"], x), ranges), 3), "e": round(map_time(min(w["e"], y), ranges), 3),
                **({"sp": w["sp"]} if w.get("sp") else {})}
               for w in mine for x, y in ranges if x - 0.02 <= (w["s"] + w["e"]) / 2 <= y + 0.02][:4000]
        cap = [dict(w, e=max(w["e"], w["s"] + 0.05)) for w in cap]
        self.db.set("%s/%s/data/words" % (JOBS, jid), {"words": cap, "breaks": [], "at": ST.now_ms()})
        fields = {"cost": round(cost, 4), "qa": notes, "error": "", "edit": int(job.get("edit") or 0) + (0 if rewrite else 1),
                  "graphics": len(graphics), "seconds": round(made["duration"], 1), "pieces": len(ranges),
                  "look": " · ".join(x.replace("-", " ").title() for x in look) if fmt == "full" else "Captioned Clip", "editedAt": ST.now_ms()}
        if job.get("auto"):
            self.jset(jid, status="queued", todo="caption", progress=0, **fields)
        else:
            self.jset(jid, status="edit-check", todo="", progress=1, **fields)
        log("edited %s (%d graphics, %d QA notes)" % (job.get("name"), len(graphics), len(notes)))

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

    # ---------------------------------------------------------- 4. caption: the Captioning Bot's engine, the client's look
    def job_caption(self, jid, job):
        ccfg, brand = self.client(job.get("client") or "general"), self.brand(job.get("client") or "general")
        cdir = os.path.join(WORK, "work", safe(jid))
        edit_path = os.path.join(cdir, "edit.mp4")
        if not os.path.exists(edit_path):
            raise RuntimeError("The edit is no longer on the studio Mac. Open the clip in Edit and press Make the edit again.")
        saved = self.db.get("%s/%s/data/words" % (JOBS, jid)) or {}
        words, breaks = correct.tidy(saved.get("words") or [], saved.get("breaks") or [])
        if not words:
            raise RuntimeError("This clip has no words to caption.")
        look = looks.merged(ccfg.get("look"))
        look["waitForTitle"] = False
        look["maxWidth"] = min(float(look.get("maxWidth") or SAFE_WIDTH), SAFE_WIDTH)      # captions stay inside the safe sides
        if brand.get("captionPosition") not in (None, ""):
            look["position"] = look["positionBars"] = float(brand["captionPosition"])
        self.step(jid, "captioning")
        pages = layout.paginate(words, look, breaks)
        out_dir = os.path.join(WORK, "finished", safe(ccfg["name"]), time.strftime("%Y-%m-%d"))
        os.makedirs(out_dir, exist_ok=True)
        old = (job.get("output") or {}).get("path")
        out_path = os.path.join(out_dir, safe(job.get("name") or jid) + ".mp4")
        res = render.burn(edit_path, pages, look, out_path, progress=lambda p: self.step(jid, "captioning", p, force=False),
                          log_path=os.path.join(DATA, "logs", "ffmpeg.log"))
        if old and old != out_path and os.path.realpath(old).startswith(os.path.realpath(WORK)) and os.path.exists(old):
            os.remove(old)
        output = {"path": out_path, "name": os.path.basename(out_path), "w": res["w"], "h": res["h"],
                  "duration": round(res["duration"], 2), "pages": res["pages"], "size": os.path.getsize(out_path)}
        notes = list(job.get("qa") or [])
        if self.mode != "local":
            try:
                output["preview"] = shared.preview_put(self.db, "ae-" + jid, out_path, render.FFMPEG, cdir)
            except Exception as e:  # noqa: the video is still made; it can be watched at the studio Mac
                notes.append("The copy for watching in the hub could not be made (%s)." % plain_error(e))
        nxt = "review" if job.get("auto") or job.get("after") == "review" else "caption-check"
        self.jset(jid, status=nxt, todo="", progress=1, output=output, qa=notes, error="", captionLook=look.get("name") or ccfg["name"],
                  version=int(job.get("version") or 0) + 1, readyAt=ST.now_ms())
        log("captioned %s -> %s" % (job.get("name"), nxt))

    # ---------------------------------------------------------- 6. deliver: only ever after Approve
    def approved_file(self, job):
        out = job.get("output") or {}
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
        if out.pop("preview", None) and self.mode != "local":
            shared.preview_delete(self.db, "ae-" + jid)
        self.jset(jid, status="delivered", todo="", progress=1, output=out, error="", deliveredAt=ST.now_ms())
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
                    return self._send(200, {"ok": True, "app": "auto-editor", "version": VERSION, "mode": runner.mode})
                if u.path == "/api/list" and runner.mode == "local":
                    return self._send(200, [dict(d, id=i) for i, d in runner.db.list(q["col"])])
                if u.path == "/api/get" and runner.mode == "local":
                    return self._send(200, runner.db.get(q["path"]) or {})
                if u.path == "/video":
                    return self.video(q.get("job", ""), q.get("which", "final"))
                if u.path in ("/", "/darkroom.html"):
                    return self._send(200, open(os.path.join(root, "darkroom.html"), "rb").read(), "text/html; charset=utf-8")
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
            path = (job.get("output") or {}).get("path") or ""
            if which == "edit" or not path:
                path = os.path.join(WORK, "work", safe(jid), "edit.mp4")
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
                    path = (job.get("output") or {}).get("path") or ""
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
