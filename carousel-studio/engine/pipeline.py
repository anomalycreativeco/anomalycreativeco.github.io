"""The steps the runner chains together for one video and its carousels."""
import json
import os
import re
import numpy as np
import cv2

import scan as S
import faces as F
import render as R
import textcheck as T


# ---------------------------------------------------------------- naming
def topic_title(topic):
    t = re.sub(r"[\\/:*?\"<>|]+", " ", (topic or "Carousel")).strip()
    return re.sub(r"\s+", " ", t)[:60] or "Carousel"


def topic_slug(topic):
    return re.sub(r"[^a-z0-9]+", "-", (topic or "carousel").lower()).strip("-")[:60] or "carousel"


def file_names(topic, n, naming="slug-nn", ext="png"):
    if naming == "nn":
        return ["%02d.%s" % (i + 1, ext) for i in range(n)]
    s = topic_slug(topic)
    return ["%s-%02d.%s" % (s, i + 1, ext) for i in range(n)]


# ---------------------------------------------------------------- transcribe
def transcript_path(video):
    return os.path.splitext(video)[0] + ".transcript.json"


def transcribe(video, progress=None, model_name="turbo", hotwords=None):
    out = transcript_path(video)
    if os.path.exists(out):
        return json.load(open(out))
    from faster_whisper import WhisperModel
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    # hotwords: the client's own terms (peptide names, brands), so Whisper hears them right the first time
    segments, info = model.transcribe(video, word_timestamps=True, vad_filter=True, language="en",
                                      hotwords=", ".join(hotwords) if hotwords else None)
    data = {"video": os.path.abspath(video), "duration": info.duration, "segments": []}
    for s in segments:
        words = [{"w": w.word.strip(), "s": round(w.start, 2), "e": round(w.end, 2)} for w in (s.words or [])]
        data["segments"].append({"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip(), "words": words})
        if progress and info.duration:
            progress(min(0.99, s.end / info.duration))
    tmp = out + ".part"
    json.dump(data, open(tmp, "w"), indent=1)
    os.replace(tmp, out)
    open(os.path.splitext(video)[0] + ".transcript.txt", "w").write(
        "\n".join("[%7.2f - %7.2f] %s" % (s["start"], s["end"], s["text"]) for s in data["segments"]) + "\n")
    return data


# ---------------------------------------------------------------- who speaks
def speaker_labels(video, data, transcript, names, progress=None):
    """For videos with two or more people: label each transcript segment with who is talking,
    from how much each person's mouth moves (MediaPipe jawOpen). names: {person_id: label}."""
    if len(data["people"]) < 2:
        return {}
    cap = cv2.VideoCapture(video)
    segs = transcript["segments"]
    labels = {}
    turns, cur = [], []
    for i, s in enumerate(segs):
        if cur and (s["start"] - segs[cur[-1]]["end"] > 0.8 or s["end"] - segs[cur[0]]["start"] > 12):
            turns.append(cur)
            cur = []
        cur.append(i)
    if cur:
        turns.append(cur)
    for k, turn in enumerate(turns):
        act = F.mouth_activity(cap, data, segs[turn[0]]["start"], segs[turn[-1]]["end"], n=6)
        if act:
            ranked = sorted(act.items(), key=lambda kv: -kv[1])
            if len(ranked) == 1 or ranked[0][1] > ranked[1][1] * 1.25:
                for i in turn:
                    labels[i] = names.get(ranked[0][0], ranked[0][0])
        if progress and k % 10 == 0:
            progress(k / max(1, len(turns)))
    return labels


def cast_note(data, names):
    ppl = data["people"]
    if not ppl:
        return "unknown"
    bits = []
    for p in ppl:
        bits.append("%s (%d camera angle%s)" % (names.get(p["id"], p["id"]), len(p.get("angles", [])),
                                                 "" if len(p.get("angles", [])) == 1 else "s"))
    lay = {"split": "side by side on screen (video call or two-shot)", "cuts": "shown one at a time",
           "single": "one person"}.get(data["layout"], data["layout"])
    return "%s; %s" % (", ".join(bits), lay)


# ---------------------------------------------------------------- frames
def wanted(data, names, slide_i, pos, panel):
    """Which person and camera angle a panel should show."""
    by_name = {v: k for k, v in names.items()}
    person = by_name.get(panel.get("speaker")) or panel.get("person")
    if not person and data["people"]:
        person = data["people"][0]["id"]
    p = next((x for x in data["people"] if x["id"] == person), None)
    angle = None
    usable = [a for a in (p or {}).get("angles", []) if a.get("usable", a.get("framed", True))]
    if len(usable) >= 2:
        # one person, two good angles: top on the main camera, bottom on the second, every slide
        angle = usable[0 if pos == "top" else 1]["id"]
    elif usable and len(p.get("angles", [])) >= 2:
        angle = usable[0]["id"]          # the other camera is a desk/whiteboard/cutaway shot: never use it
    return person, angle


def make_frames(video, data, names, slides, progress=None):
    """Candidates and a pinned moment for every panel. Mutates slides (frame, person, angle)
    and returns {"<slide>-<pos>": [candidate...]}."""
    cap = cv2.VideoCapture(video)
    out, used = {}, []
    panels = [(i, pos) for i in range(len(slides)) for pos in ("top", "bottom")]
    for k, (i, pos) in enumerate(panels):
        p = slides[i][pos]
        if p.get("image"):
            continue
        person, angle = wanted(data, names, i, pos, p)
        cands = F.candidates(cap, data, p, person, angle, used=used)
        key = "%d-%s" % (i, pos)
        out[key] = cands
        pin = None
        if p.get("frame") is not None:
            pin = next((c for c in cands if abs(c["t"] - p["frame"]) < 0.05), None)
        pin = pin or F.pick(cands, used)
        if pin:
            p.update({"frame": pin["t"], "person": pin["person"], "angle": pin["angle"], "box": pin["box"],
                      "face_ok": pin["ok"], "face_label": pin["label"], "near": pin.get("near", True)})
            used.append(pin["t"])
        if progress:
            progress((k + 1) / len(panels))
    return out


# ---------------------------------------------------------------- render
def _panel_image(cap, data, p, ph):
    f = F.grab(cap, float(p["frame"]))
    if f is None:
        raise RuntimeError("could not read frame at %.2f s" % p["frame"])
    box = p.get("box")
    if not box:
        faces = S.classify(f, data, p.get("person"))
        box = faces[0]["box"] if faces else None
    tile = (data.get("tiles") or {}).get(p.get("person"))
    if tile:
        x0, y0, x1, y1 = tile
        f = f[y0:y1, x0:x1]
        if box:
            box = [box[0] - x0, box[1] - y0, box[2], box[3]]
    zoom = 1.0
    for person in data["people"]:
        for a in person.get("angles", []):
            if a["id"] == p.get("angle"):
                zoom = a["zoom"]
    if p.get("zoom"):
        zoom = p["zoom"]
    return R.crop_panel(f, box, zoom, ph)


def render(video, data, slides, look, out_dir, topic, naming="slug-nn", ext="png"):
    """Render every slide. Returns (paths, PIL slides)."""
    look = R.merged_look(look)
    ph = R.panel_height(look)
    cap = cv2.VideoCapture(video)
    os.makedirs(out_dir, exist_ok=True)
    pil = []
    for i, sl in enumerate(slides):
        panels = []
        for pos in ("top", "bottom"):
            p = sl[pos]
            if p.get("image"):
                img = R.image_panel(p["image"], p.get("focus"), p.get("zoom", 1.0), ph)
            else:
                img = _panel_image(cap, data, p, ph)
            panels.append({"image": img, "text": p["text"]})
        pil.append(R.compose_slide(panels, look, last=(i == len(slides) - 1)))
    names = file_names(topic, len(pil), naming, ext)
    for old in os.listdir(out_dir):
        if old.lower().endswith((".png", ".jpg")) and not old.startswith("_"):
            os.remove(os.path.join(out_dir, old))
    paths = []
    for name, im in zip(names, pil):
        path = os.path.join(out_dir, name)
        if ext == "png":
            im.save(path, "PNG", optimize=True)
        else:
            im.save(path, "JPEG", quality=93)
        paths.append(path)
    R.contact_sheet(pil).save(os.path.join(out_dir, "_contact_sheet.jpg"), quality=88)
    return paths, pil


def slides_hash(slides):
    import hashlib
    keep = [{pos: {k: s[pos].get(k) for k in ("text", "frame", "image")} for pos in ("top", "bottom")} for s in slides]
    return hashlib.sha1(json.dumps(keep, sort_keys=True).encode()).hexdigest()[:16]
