"""The Captioning Bot's ONLY door to anything outside this Mac: Slack, Frame.io, the Claude key and
the hub sign-in. The bot keeps no keys, tokens or webhooks of its own.

Slack and Frame.io go through the studio's Shared Connection (shared-connection/README.md in the
hub repo, interface 1.0) using its own client, studio_connect.py. That client reads this Mac's
studio key from the Keychain; the bot never sees a Slack or Frame.io secret. When the Shared
Connection is not live or this Mac has no studio key, its plain-worded error is shown in the hub
and the runner carries on with what it can do: a video dropped on this Mac is still captioned.

The Shared Connection does not cover two things, so for those the bot reads what the studio Mac
already holds for Carousel Studio (agreed with Daniel, 2026-12-13, for the Claude key):
  - the Claude API key
  - the Mac's Google sign-in to the hub, used to read and write the caption queue

To rewire when any of this changes: only this file changes."""
import json
import os
import subprocess
import sys
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
# studio_connect.py: the hub repo's copy when the bot runs from the repo layout, else the copy beside this file
for _d in (os.path.join(os.path.dirname(HERE), "shared-connection"), HERE):
    if os.path.exists(os.path.join(_d, "studio_connect.py")) and _d not in sys.path:
        sys.path.insert(0, _d)
import studio_connect as sc          # noqa: E402

sc.APP = "captioning-bot"
CAROUSEL_KC = "anomaly-studio-hub.carousel-studio"


class NotConnected(Exception):
    """A connection this job needs is not ready. The message is shown in the hub as it is."""


def _kc(service, account):
    r = subprocess.run(["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                       capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


_status = {"at": 0, "value": {}}


def status():
    """What is connected, for the hub's Studio Mac pill. Never returns a key. Asked at most every 5 minutes."""
    if time.time() - _status["at"] > 300:
        out = {"claude": bool(claude_key()), "hub": bool(_kc(CAROUSEL_KC, "firebase_refresh")), "frameio": False, "slack": False}
        try:
            s = sc.status()
            out.update(frameio=bool(s["frameio"]["ok"]), slack=bool(s["slack"]["ok"]))
        except Exception as e:  # noqa: not live yet, or no studio key on this Mac
            out["why"] = str(e)[:200]
        _status.update(at=time.time(), value=out)
    return _status["value"]


def _wrap(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except sc.ConnectError as e:
        raise NotConnected(str(e))


# ---------------------------------------------------------------- Claude
def claude_key():
    return _kc(CAROUSEL_KC, "anthropic_key") or None


# ---------------------------------------------------------------- the hub (Firestore)
def hub_store(local_root):
    """(store, "hub") when this Mac is signed in to the hub, else (a store on disk, "local")."""
    import store as ST
    refresh = _kc(CAROUSEL_KC, "firebase_refresh")
    if refresh and not os.environ.get("CAPTION_LOCAL"):
        def save(token):      # Google may rotate the sign-in; keep the one copy on this Mac current
            subprocess.run(["security", "add-generic-password", "-U", "-s", CAROUSEL_KC, "-a", "firebase_refresh", "-w", token],
                           check=True, capture_output=True)
        return ST.FirestoreUserStore(refresh, save), "hub"
    return ST.LocalStore(local_root), "local"


# ---------------------------------------------------------------- Frame.io
def frameio_folder(link):
    """A next.frame.io folder link -> {"account", "project", "folder", "name"}."""
    parts = [x for x in urllib.parse.urlparse(link or "").path.split("/") if x and x != "view"]
    if "frame.io" not in (link or "") or "project" not in parts or len(parts) < parts.index("project") + 2:
        raise RuntimeError("That is not a Frame.io link. Open the folder or the video in Frame.io and copy the address from the browser.")
    i = parts.index("project")
    project_id, folder_id = parts[i + 1], (parts[i + 2] if len(parts) > i + 2 else None)
    acc = _wrap(sc.account_id)
    proj = _wrap(sc.fio, "GET", "/accounts/%s/projects/%s" % (acc, project_id)).get("data") or {}
    folder_id = folder_id or proj.get("root_folder_id")
    f = _wrap(sc.fio, "GET", "/accounts/%s/folders/%s" % (acc, folder_id)).get("data") or {}
    if f.get("type") == "file":
        raise RuntimeError("That link points at a file. Paste the link of the folder instead.")
    return {"account": acc, "project": project_id, "folder": folder_id,
            "name": " / ".join(x for x in (proj.get("name"), f.get("name")) if x)}


def frameio_file(link):
    """A next.frame.io link to one video (.../project/<id>/view/<file id>) -> the same shape
    frameio_list gives, holding just that video. None when the link is not a single file."""
    parts = [x for x in urllib.parse.urlparse(link or "").path.split("/") if x]
    if "frame.io" not in (link or "") or "project" not in parts or "view" not in parts:
        return None
    i, v = parts.index("project"), parts.index("view")
    if len(parts) < i + 2 or len(parts) < v + 2:
        return None
    project_id, file_id = parts[i + 1], parts[v + 1]
    acc = _wrap(sc.account_id)
    try:
        k = _wrap(sc.fio, "GET", "/accounts/%s/files/%s" % (acc, file_id)).get("data") or {}
    except Exception:  # noqa: not a file (the link may be a folder opened in the viewer)
        return None
    if k.get("type") != "file":
        return None
    if not (k.get("media_type") or "").startswith("video"):
        raise RuntimeError("That link points at a file that is not a video (%s)." % (k.get("name") or "no name"))
    proj = _wrap(sc.fio, "GET", "/accounts/%s/projects/%s" % (acc, project_id)).get("data") or {}
    name = proj.get("name") or ""
    return {"account": acc, "project": project_id, "folder": k.get("parent_id"), "name": name,
            "files": [{"id": k["id"], "name": k.get("name"), "size": k.get("file_size"),
                       "created": k.get("created_at"), "where": name}]}


def frameio_list(link, deep=False, limit=400):
    """Videos in a folder, newest first. With deep, also the folders inside it (three levels down).
    A link to one video gives just that video (Daniel, 2026-12-28)."""
    one = frameio_file(link)
    if one:
        return one
    where = frameio_folder(link)
    files, todo = [], [(where["folder"], where["name"], 0)]
    while todo and len(files) < limit:
        fid, label, depth = todo.pop(0)
        for k in _wrap(sc.fio_list, "/accounts/%s/folders/%s/children?page_size=100" % (where["account"], fid)):
            if k.get("type") == "file" and (k.get("media_type") or "").startswith("video"):
                files.append({"id": k["id"], "name": k.get("name"), "size": k.get("file_size"),
                              "created": k.get("created_at"), "where": label})
            elif deep and k.get("type") == "folder" and depth < 3:
                todo.append((k["id"], "%s / %s" % (label, k.get("name")), depth + 1))
    files.sort(key=lambda f: f.get("created") or "", reverse=True)
    return dict(where, files=files[:limit])


def frameio_download(account, file_id, dest_dir, name, progress=None):
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, os.path.basename(name or file_id))
    _wrap(sc.fio_download, account, file_id, dest, (lambda got, total: progress(got / float(total)) if total else None) if progress else None)
    return dest


def frameio_upload(link, path):
    """Put a file into a folder. Returns {"id", "url"} of the new Frame.io file."""
    where = frameio_folder(link)
    made = _wrap(sc.fio_upload, where["account"], where["folder"], path)
    return {"id": made.get("id"), "url": "https://next.frame.io/project/%s/view/%s" % (where["project"], made.get("id"))}


MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
          "October", "November", "December"]


def _loose(name):
    return "".join(c for c in (name or "").lower() if c.isalnum())


def frameio_this_month(link, today=None):
    """A client's output folder often sits inside a month folder ("December 2026 / Short Form").
    This returns the link of the same folder inside the current month's folder, so the setting
    never has to be changed by hand. A link with no month folder above it comes back as it is."""
    import datetime
    today = today or datetime.date.today()
    want = "%s %d" % (MONTHS[today.month - 1], today.year)
    where = frameio_folder(link)
    acc, path, fid = where["account"], [], where["folder"]
    for _ in range(4):          # the folder itself, then up to three folders above it
        f = _wrap(sc.fio, "GET", "/accounts/%s/folders/%s" % (acc, fid)).get("data") or {}
        words = (f.get("name") or "").split()
        if len(words) == 2 and words[0].capitalize() in MONTHS and words[1].isdigit():
            if _loose(f["name"]) == _loose(want):
                return link
            at, trail = f.get("parent_id"), [want] + path
            for name in trail:
                kids = _wrap(sc.fio_list, "/accounts/%s/folders/%s/children?page_size=100" % (acc, at))
                hit = next((k for k in kids if k.get("type") == "folder" and _loose(k.get("name")) == _loose(name)), None)
                if not hit:
                    raise RuntimeError("There is no \"%s\" folder in Frame.io yet. Make it next to \"%s\", then press Try again."
                                       % (" / ".join(trail), " / ".join([f["name"]] + path)))
                at = hit["id"]
            return "https://next.frame.io/project/%s/%s" % (where["project"], at)
        if not f.get("parent_id"):
            break
        path.insert(0, f.get("name"))
        fid = f["parent_id"]
    return link


REVIEW_FOLDER = "Captions to check"
_review = {}


def frameio_review_upload(link, path):
    """Put a captioned file into the holding folder inside the output folder, where it waits for
    someone to approve it. Returns {"id", "url"}."""
    where = frameio_folder(link)
    sub = _review.get(where["folder"])
    if not sub:
        kids = _wrap(sc.fio_list, "/accounts/%s/folders/%s/children" % (where["account"], where["folder"]))
        hit = next((k for k in kids if k.get("type") == "folder" and k.get("name") == REVIEW_FOLDER), None)
        if not hit:
            made = _wrap(sc.fio, "POST", "/accounts/%s/folders/%s/folders" % (where["account"], where["folder"]),
                         {"data": {"name": REVIEW_FOLDER}})
            hit = made.get("data") or made
        sub = _review[where["folder"]] = hit["id"]
    made = _wrap(sc.fio_upload, where["account"], sub, path)
    return {"id": made.get("id"), "url": "https://next.frame.io/project/%s/view/%s" % (where["project"], made.get("id"))}


def frameio_move(link, file_id):
    """Move an approved file out of the holding folder into the output folder itself."""
    where = frameio_folder(link)
    _wrap(sc.fio, "PATCH", "/accounts/%s/files/%s/move" % (where["account"], file_id), {"data": {"parent_id": where["folder"]}})
    return "https://next.frame.io/project/%s/view/%s" % (where["project"], file_id)


# ---------------------------------------------------------------- the copy people watch before approving
# A small copy of each captioned video goes to the hub's own storage, so anyone on the team can
# watch it in the hub before it is approved. It is removed again when the video is approved.
PREVIEW_BUCKET = "https://firebasestorage.googleapis.com/v0/b/anomaly-post-pipeline.firebasestorage.app/o"


def _preview_name(job_id):
    return urllib.parse.quote("vault/caption-preview-%s/preview.mp4" % job_id, safe="")


def preview_put(db, job_id, video, ffmpeg, work_dir):
    """Make a small copy of `video`, store it, and return the address the hub page plays."""
    import urllib.request
    small = os.path.join(work_dir, "preview.mp4")
    made = subprocess.run([ffmpeg, "-y", "-v", "error", "-i", video, "-vf", "scale=540:-2", "-c:v", "h264_videotoolbox",
                           "-b:v", "1500k", "-c:a", "copy", "-movflags", "+faststart", small], capture_output=True)
    if made.returncode != 0 or not os.path.exists(small):
        raise RuntimeError("the small copy could not be made")
    with open(small, "rb") as f:
        req = urllib.request.Request("%s?uploadType=media&name=%s" % (PREVIEW_BUCKET, _preview_name(job_id)), data=f.read(),
                                     method="POST", headers={"Authorization": "Firebase " + db.token(), "Content-Type": "video/mp4"})
    with urllib.request.urlopen(req, timeout=600) as r:
        tok = (json.load(r).get("downloadTokens") or "").split(",")[0]
    os.remove(small)
    if not tok:
        raise RuntimeError("the hub's storage gave no address for the copy")
    return "%s/%s?alt=media&token=%s" % (PREVIEW_BUCKET, _preview_name(job_id), tok)


def preview_delete(db, job_id):
    import urllib.request
    try:
        urllib.request.urlopen(urllib.request.Request("%s/%s" % (PREVIEW_BUCKET, _preview_name(job_id)), method="DELETE",
                                                      headers={"Authorization": "Firebase " + db.token()}), timeout=60)
    except Exception:  # noqa: already gone, or storage is unreachable; nothing depends on it
        pass


# ---------------------------------------------------------------- Slack
def slack_post(text, channel=None):
    """Post the finished note. No channel means the studio's Slack channel. Returns where it went."""
    return (_wrap(sc.slack_post, text, channel=channel or None) or {}).get("posted_to") or "the studio Slack channel"
