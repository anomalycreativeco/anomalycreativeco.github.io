#!/usr/bin/python3
"""Captioning Bot runner: runs on the studio Mac (the M3) and works the caption queue.

The hub page (captions.html) is the front end. It writes batches and jobs; this runner picks up
each queued job in turn, listens to the video, has Claude fix the client's terms, draws the
captions in the client's look and hands the file back. One video failing never stops the rest.

  /usr/bin/python3 runner.py            the runner, and its page on http://localhost:8769
  CAPTION_LOCAL=1 ... runner.py         keep everything on this Mac (no hub), for trying things out

Records (in the hub's Firestore, or on disk when run locally):
  captionClients/<key>     name, about, terms[], heard{}, look{}, frameio{source, output}, slack
  captionBatches/<id>      client, by, source, total/done/failed, status, note
  captionJobs/<id>         one video: status, progress, changes[], flags[], cost, output
  captionJobs/<id>/data/words   the corrected, timed words (what the editing panel changes)
  captionSettings/runner   heartbeat: what this Mac is doing and what is connected"""
import datetime as dt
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

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import shared                      # noqa: E402  (the only door to keys, Frame.io and Slack)
import store as ST                 # noqa: E402
from engine import correct, layout, looks, render, transcribe   # noqa: E402

VERSION = "1.5.2"
PORT = int(os.environ.get("CAPTION_PORT", "8769"))
DATA = os.environ.get("CAPTION_DATA") or os.path.expanduser("~/Library/Application Support/Anomaly Studio Hub/captioning-bot")
WORK = os.environ.get("CAPTION_WORK") or os.path.expanduser("~/Movies/Captioning Bot")
ORIGINS = ("https://anomalycreativeco.github.io", "http://localhost:8646", "http://localhost:%d" % PORT, "http://127.0.0.1:%d" % PORT)
VIDEO_EXT = (".mp4", ".mov", ".m4v")
PRICE_IN, PRICE_OUT = 4.0 / 1e6, 20.0 / 1e6     # Claude Opus 5.5, dollars per token
KEEP_SOURCE_DAYS = 7


def log(msg):
    print("%s  %s" % (dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


def safe(name):
    return re.sub(r"[^A-Za-z0-9 ._()+-]+", "_", name or "").strip(" .") or "video"


def plain_error(e):
    if isinstance(e, (shared.NotConnected, render.RenderError)):
        return str(e)
    if isinstance(e, ST.StoreError):
        return "The studio Mac could not save to the hub: %s" % e
    if isinstance(e, FileNotFoundError):
        return "A file this video needs is missing on the studio Mac (%s)." % os.path.basename(str(e.filename or ""))
    if isinstance(e, (RuntimeError, ValueError)):
        return str(e)
    return "Something unexpected went wrong on the studio Mac (%s). The log has the details." % type(e).__name__


class Runner:
    def __init__(self):
        for d in (DATA, WORK, os.path.join(WORK, "inbox"), os.path.join(WORK, "source"), os.path.join(DATA, "logs")):
            os.makedirs(d, exist_ok=True)
        self.db, self.mode = shared.hub_store(os.path.join(DATA, "localdb"))
        self.state, self.current = "idle", None
        self.last_beat = 0
        self.slack_on = False          # Slack notes are written but not sent until Daniel switches them on
        self.seed()

    # ---------------------------------------------------------- records
    def seed(self):
        """Add the starting clients if the hub has none of that key yet. Never overwrites."""
        seeds = json.load(open(os.path.join(HERE, "seed-clients.json")))
        local = os.path.join(DATA, "seed-clients.json")      # client notes that must not be in the public repo
        if os.path.exists(local):
            seeds.update(json.load(open(local)))
        have = {k for k, _ in self.db.list("captionClients")}
        for key, c in seeds.items():
            if key not in have:
                self.db.set("captionClients/" + key, dict(c, updatedAt=ST.now_ms()))
                log("added starting client: %s" % c.get("name"))

    def client(self, key):
        c = self.db.get("captionClients/" + key) or self.db.get("captionClients/general") or {}
        c.setdefault("name", "General")
        return c

    def jset(self, jid, **f):
        self.db.update("captionJobs/" + jid, dict(f, updatedAt=ST.now_ms()))

    def heartbeat(self, force=False):
        if not force and time.time() - self.last_beat < 20:
            return
        self.last_beat = time.time()
        settings = self.db.get("captionSettings/options") or {}
        self.slack_on = bool(settings.get("slack"))
        try:
            self.db.set("captionSettings/runner", {
                "at": ST.now_ms(), "version": VERSION, "state": self.state, "job": self.current, "mode": self.mode,
                "mac": subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True).stdout.strip(),
                "connections": shared.status(), "fonts": render.font_names()[:400]})
        except Exception as e:  # noqa: a missed heartbeat must not stop captioning
            log("heartbeat not saved: %s" % e)

    # ---------------------------------------------------------- the queue
    def loop(self):
        log("Captioning Bot runner %s · %s · page on http://localhost:%d" % (VERSION, self.mode, PORT))
        try:
            self.recover()
        except Exception as e:  # noqa: the hub being unreachable at start must not stop the runner
            log("could not check for interrupted jobs: %s" % e)
        idle = 0
        while True:
            try:
                self.heartbeat()
                nxt = self.next_job()
                if not nxt:
                    idle += 1
                    if idle % 300 == 1:
                        self.cleanup()
                    time.sleep(2 if self.mode == "local" else 6)
                    continue
                idle = 0
                self.run_job(*nxt)
            except Exception:  # noqa: the loop itself never dies
                log("loop error:\n" + traceback.format_exc())
                time.sleep(10)

    def recover(self):
        """A job that was mid-flight when the Mac restarted goes back in the queue."""
        for status in ("fetching", "listening", "fixing", "drawing", "sending", "listing"):
            for jid, j in self.db.query("captionJobs", "status", status):
                self.jset(jid, status="queued", progress=0)
                log("requeued after restart: %s" % j.get("name"))

    def next_job(self):
        jobs = self.db.query("captionJobs", "status", "queued")
        if not jobs:
            return None
        jobs.sort(key=lambda x: (0 if x[1].get("kind") == "list" or x[1].get("approve") else 1, x[1].get("order") or x[1].get("createdAt") or 0))
        return jobs[0]

    def run_job(self, jid, job):
        self.current, self.state = job.get("name") or jid, "working"
        self.heartbeat(force=True)
        log("start %s (%s)" % (job.get("name"), job.get("kind") or "caption"))
        try:
            if job.get("kind") == "list":
                self.job_list(jid, job)
            else:
                self.job_caption(jid, job)
        except Exception as e:  # noqa: this video failed; the next one still runs
            log("FAILED %s:\n%s" % (job.get("name"), traceback.format_exc()))
            self.jset(jid, status="failed", error=plain_error(e), progress=0)
        self.current, self.state = None, "idle"
        if job.get("batch"):
            self.batch_progress(job["batch"])
        self.heartbeat(force=True)

    # ---------------------------------------------------------- list a Frame.io folder
    def job_list(self, jid, job):
        self.jset(jid, status="listing")
        links = job.get("folders") or [job.get("folder")]
        done = {j.get("source", {}).get("fileId") for _, j in self.db.query("captionJobs", "client", job["client"])
                if j.get("status") == "done"}
        files, account, seen = [], None, set()
        for link in [x for x in links if x]:
            found = shared.frameio_list(link, deep=bool(job.get("deep")))
            account = found["account"]
            for f in found["files"]:
                if f["id"] in seen or re.search(r"captioned(\s*\(edit \d+\))?\.\w+$", f.get("name") or "", re.I):
                    continue
                seen.add(f["id"])
                files.append(dict(f, folder=link, captioned=f["id"] in done))
        self.jset(jid, status="listed", files=files[:400], account=account)

    # ---------------------------------------------------------- caption one video
    def job_caption(self, jid, job):
        ccfg = self.client(job.get("client") or "general")
        look = looks.merged(job.get("look") or ccfg.get("look"))
        src = job.get("source") or {}
        wdir = os.path.join(WORK, "source", jid)
        os.makedirs(wdir, exist_ok=True)
        redo = bool(job.get("redo"))

        # someone looked at the captioned video and approved it: only now does it go to Frame.io
        # (the page may only set status and redo, so a queued video that is waiting and is not a
        # re-draw is an approval)
        if job.get("approve") or ((job.get("output") or {}).get("waiting") and not redo):
            out = dict(job.get("output") or {})
            if out.get("dest") and out.get("waiting"):
                self.jset(jid, status="sending", progress=0)
                out["dest"] = shared.frameio_this_month(out["dest"])     # this month's folder, not last month's
                if out.get("frameioId"):       # held in a Frame.io folder by an earlier version
                    out["url"] = shared.frameio_move(out["dest"], out["frameioId"])
                else:
                    if not os.path.exists(out.get("path") or ""):
                        raise RuntimeError("The captioned file is no longer on the studio Mac. Press Edit words and Re-draw captions to make it again.")
                    up = shared.frameio_upload(out["dest"], out["path"])
                    out.update(frameioId=up["id"], url=up["url"])
                out["waiting"] = False
            if out.pop("preview", None) and self.mode != "local":
                shared.preview_delete(self.db, jid)
            self.jset(jid, status="done", progress=1, output=out, approve=False, error="", approvedAt=ST.now_ms())
            log("approved %s" % job.get("name"))
            return

        # 1. the video
        if src.get("kind") == "frameio":
            video = next((os.path.join(wdir, n) for n in os.listdir(wdir) if n.lower().endswith(VIDEO_EXT)), None)
            if not video:
                self.jset(jid, status="fetching", progress=0)
                video = shared.frameio_download(src["account"], src["fileId"], wdir, safe(job.get("name")),
                                                lambda p: self.progress(jid, "fetching", p))
        else:
            video = os.path.join(WORK, "inbox", safe(job.get("batch") or "loose"), safe(src.get("file") or ""))
            if not os.path.exists(video):
                raise RuntimeError("The dropped file is no longer on the studio Mac. Drop it in again.")
        info = render.probe(video)

        # 2. words: listen, then fix (skipped when someone edited the words and asked for a re-draw)
        saved = self.db.get("captionJobs/%s/data/words" % jid) if redo else None
        if saved and saved.get("words"):
            words, breaks = correct.tidy(saved["words"], saved.get("breaks") or [])
            if words != saved["words"]:
                self.db.set("captionJobs/%s/data/words" % jid, {"words": words, "breaks": breaks, "at": ST.now_ms()})
            fields = {}
        else:
            self.jset(jid, status="listening", progress=0)
            heard = transcribe.transcribe(video, progress=lambda p: self.progress(jid, "listening", p),
                                          cache=os.path.join(wdir, "heard.json"))
            if not heard["words"]:
                raise RuntimeError("No speech was found in this video, so there is nothing to caption.")
            self.jset(jid, status="fixing", progress=0)
            fixed = correct.correct(heard["words"], ccfg, shared.claude_key())
            words, breaks = fixed["words"], fixed["breaks"]
            u = fixed["usage"] or {}
            fields = {"changes": fixed["changes"][:200], "flags": fixed["flags"][:50], "ai": fixed["ai"],
                      "cost": round(u.get("in", 0) * PRICE_IN + u.get("out", 0) * PRICE_OUT, 4), "model": u.get("model")}
            self.db.set("captionJobs/%s/data/words" % jid, {"words": words, "breaks": breaks, "at": ST.now_ms()})

        # 3. draw
        self.jset(jid, status="drawing", progress=0, **fields)
        notes = []
        start_at = float(job.get("startAt") or 0)
        # a start of 0 only counts as someone's choice once the bot has looked for a title itself
        # (titleHold is saved then); before 1.4.2 the page sent a 0 that nobody had chosen
        if look.get("waitForTitle") and not start_at and job.get("titleHold") is None:
            start_at, note = self.title_wait(video, info, look)
            notes += [note] if note else []
            self.jset(jid, startAt=start_at, titleHold=start_at)
        kept, kept_breaks = layout.starting_at(words, breaks, start_at)
        pages = layout.paginate(kept, look, kept_breaks)
        edit = int(job.get("edit") or 0)
        base = os.path.splitext(os.path.basename(video))[0]
        out_name = "%s - captioned%s.mp4" % (base, " (edit %d)" % edit if edit else "")
        out_dir = os.path.join(WORK, "captioned", safe(ccfg["name"]), time.strftime("%Y-%m-%d"))
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, out_name)
        res = render.burn(video, pages, look, out_path, progress=lambda p: self.progress(jid, "drawing", p),
                          log_path=os.path.join(DATA, "logs", "ffmpeg.log"))
        output = {"path": out_path, "name": out_name, "w": res["w"], "h": res["h"], "duration": round(res["duration"], 2),
                  "pages": res["pages"], "size": os.path.getsize(out_path)}
        if res["hdr"]:
            notes.append("This video is HDR. The captioned copy is standard range, so its colors may look flatter. Export SDR to avoid that.")

        # 4. hand it back
        dest = job.get("output_folder") or ((ccfg.get("frameio") or {}).get("output") or job.get("folder")
                                            if src.get("kind") == "frameio" else None)
        if dest:
            output.update(dest=dest, waiting=True)     # stays on the studio Mac until someone approves it in the hub
            if self.mode != "local":
                try:
                    self.jset(jid, status="sending", progress=0)
                    output["preview"] = shared.preview_put(self.db, jid, out_path, render.FFMPEG, wdir)
                except Exception as e:  # noqa: the video is still made; it can be watched at the studio Mac
                    notes.append("The copy for watching in the hub could not be made (%s)." % plain_error(e))
        self.jset(jid, status="review" if dest else "done", progress=1, output=output, notes=notes, error="", redo=False,
                  doneAt=ST.now_ms(), seconds=round(info["duration"], 1))
        log("done %s -> %s" % (job.get("name"), out_name))

    def title_wait(self, video, info, look):
        """(seconds to hold captions, note for the page) for a video that may open with a title
        typed over the picture. A video with black bars keeps its title in the bar, so no wait."""
        if render.footage_area(video, info) != (0, info["h"]):
            return 0.0, ""
        hold = render.title_clears(video, info)
        if 0 < hold <= float(look.get("titleHoldMax", 15)):
            return hold, ""
        found = "The title stays up for %d seconds" % round(hold) if hold else "No opening title was found"
        return 0.0, found + ", so captions start with the first word. To start them later, use Start captions at in Edit words."

    def progress(self, jid, status, p):
        now = time.time()
        if now - getattr(self, "_last_p", 0) > (1.0 if self.mode == "local" else 4.0):
            self._last_p = now
            self.db.update("captionJobs/" + jid, {"status": status, "progress": round(float(p), 3)})

    # ---------------------------------------------------------- batches and the Slack note
    def batch_progress(self, bid):
        b = self.db.get("captionBatches/" + bid)
        if not b:
            return
        jobs = [j for _, j in self.db.query("captionJobs", "batch", bid) if j.get("kind") != "list"]
        done = [j for j in jobs if j.get("status") in ("done", "review")]
        failed = [j for j in jobs if j.get("status") == "failed"]
        open_ = [j for j in jobs if j.get("status") not in ("done", "review", "failed", "cancelled")]
        f = {"total": len(jobs), "done": len(done), "failed": len(failed),
             "cost": round(sum(j.get("cost") or 0 for j in jobs), 4), "updatedAt": ST.now_ms()}
        if jobs and not open_ and not b.get("finishedAt"):
            f["finishedAt"] = ST.now_ms()
            f["status"] = "done"
            f.update(self.slack_note(b, done, failed))
        self.db.update("captionBatches/" + bid, f)

    def slack_note(self, b, done, failed):
        ccfg = self.client(b.get("client") or "general")
        flags = sum(len(j.get("flags") or []) for j in done)
        lines = ["*Captioning Bot · %s*" % ccfg["name"],
                 "%d of %d videos captioned%s." % (len(done), len(done) + len(failed),
                                                    ", %d could not be done" % len(failed) if failed else "")]
        if flags:
            lines.append("%d spot%s to listen to before these go out (marked in the hub)." % (flags, "" if flags == 1 else "s"))
        for j in failed[:5]:
            lines.append("• %s: %s" % (j.get("name"), j.get("error")))
        where = b.get("output") or ((ccfg.get("frameio") or {}).get("output") if b.get("source") == "frameio" else None)
        if where:
            lines.append("They are on the studio Mac, waiting for a look in the Studio Hub (Post, Captioning Bot). Once approved they go to: %s" % where)
        else:
            lines.append("Results: on the studio Mac, in Movies / Captioning Bot / captioned")
        text = "\n".join(lines)
        # One note per finished batch, always to the studio Slack channel (Daniel, 2026-12-13).
        if not self.slack_on:
            return {"note": text, "noteStatus": "Slack notes are switched off, so this was not sent."}
        try:
            return {"note": text, "noteStatus": "Sent to %s." % shared.slack_post(text)}
        except Exception as e:  # noqa: a Slack problem never fails the batch
            return {"note": text, "noteStatus": "Not sent to Slack: %s" % plain_error(e)}

    # ---------------------------------------------------------- housekeeping
    def cleanup(self):
        """Source copies and dropped files go after a week. Only ever deletes inside the work folder."""
        cutoff = time.time() - KEEP_SOURCE_DAYS * 86400
        for sub in ("source", "inbox"):
            root = os.path.join(WORK, sub)
            for name in os.listdir(root):
                p = os.path.join(root, name)
                if os.path.isdir(p) and os.path.getmtime(p) < cutoff and os.path.realpath(p).startswith(os.path.realpath(WORK)):
                    shutil.rmtree(p, ignore_errors=True)


# ---------------------------------------------------------------- this Mac's page (localhost only)
def make_handler(runner):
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
                    return self._send(200, {"ok": True, "version": VERSION, "mode": runner.mode})
                if u.path == "/api/list" and runner.mode == "local":
                    return self._send(200, [dict(d, id=i) for i, d in runner.db.list(q["col"])])
                if u.path == "/api/get" and runner.mode == "local":
                    return self._send(200, runner.db.get(q["path"]) or {})
                if u.path == "/video":
                    return self.video(q.get("job", ""))
                if u.path in ("/", "/captions.html"):
                    page = os.path.join(os.path.dirname(HERE), "captions.html")
                    return self._send(200, open(page, "rb").read(), "text/html; charset=utf-8")
                if u.path.startswith("/fonts/") and u.path.endswith(".otf"):
                    font = os.path.join(os.path.dirname(HERE), "fonts", os.path.basename(u.path))
                    if os.path.exists(font):
                        return self._send(200, open(font, "rb").read(), "font/otf")
                asset = os.path.join(os.path.dirname(HERE), os.path.basename(u.path))
                if u.path.count("/") == 1 and asset.endswith((".png", ".js", ".css", ".woff2")) and os.path.exists(asset):
                    return self._send(200, open(asset, "rb").read(), "image/png" if asset.endswith(".png") else "text/plain")
                self._send(404, {"error": "not found"})
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:  # noqa
                self._send(500, {"error": plain_error(e)})

        def video(self, jid):
            job = runner.db.get("captionJobs/" + jid) or {}
            path = (job.get("output") or {}).get("path") or ""
            if not path or not os.path.realpath(path).startswith(os.path.realpath(WORK)) or not os.path.exists(path):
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
                        return self._send(400, {"error": "Only MP4 and MOV videos can be captioned."})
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
                    job = runner.db.get("captionJobs/" + body.get("job", "")) or {}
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
