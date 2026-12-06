"""Pick calm, eyes-open frames for each panel.

For every candidate moment the face is read with MediaPipe's face landmarker: its blendshapes
say how closed each eye is, whether the mouth is mid-word, puckered or lopsided, and its
transformation matrix gives the head turn. Labels are what the hub shows under each face.
"""
import io
import math
import os
import numpy as np
import cv2
from PIL import Image

import scan as S

LANDMARKER = os.path.join(S.MODEL_DIR, "face_landmarker.task")
_lm = None


def landmarker():
    global _lm
    if _lm is None:
        import mediapipe as mp
        from mediapipe.tasks import python as mpt
        from mediapipe.tasks.python import vision
        opt = vision.FaceLandmarkerOptions(
            base_options=mpt.BaseOptions(model_asset_path=LANDMARKER),
            output_face_blendshapes=True, output_facial_transformation_matrixes=True,
            num_faces=1, running_mode=vision.RunningMode.IMAGE)
        _lm = (mp, vision.FaceLandmarker.create_from_options(opt))
    return _lm


def grab(cap, t):
    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
    ok, f = cap.read()
    return f if ok else None


def face_crop(frame, box, m=1.9, size=None):
    fh, fw = frame.shape[:2]
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    s = int(max(box[2], box[3]) * m)
    s = max(16, min(s, fw, fh))
    x0 = int(np.clip(cx - s / 2, 0, fw - s))
    y0 = int(np.clip(cy - s / 2, 0, fh - s))
    c = frame[y0:y0 + s, x0:x0 + s]
    return cv2.resize(c, (size, size), interpolation=cv2.INTER_AREA) if size else c


def read_face(frame, box):
    """Blendshapes + head pose for the face in `box`. None when MediaPipe finds no face."""
    mp, lm = landmarker()
    crop = face_crop(frame, box, 1.9)
    rgb = cv2.cvtColor(cv2.resize(crop, (320, 320)), cv2.COLOR_BGR2RGB)
    r = lm.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb)))
    if not r.face_blendshapes:
        return None
    b = {c.category_name: float(c.score) for c in r.face_blendshapes[0]}
    yaw = pitch = 0.0
    if r.facial_transformation_matrixes:
        m = np.array(r.facial_transformation_matrixes[0])[:3, :3]
        yaw = math.degrees(math.atan2(-m[2, 0], math.sqrt(m[0, 0] ** 2 + m[1, 0] ** 2)))
        pitch = math.degrees(math.atan2(m[2, 1], m[2, 2]))
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    sharp = float(cv2.Laplacian(cv2.resize(g, (200, 200)), cv2.CV_64F).var())
    return {"b": b, "yaw": yaw, "pitch": pitch, "sharp": sharp}


def judge(m, base):
    """Score one face reading against the same person's typical face. Returns (score, flags)."""
    b = m["b"]
    flags = []
    blink = max(b.get("eyeBlinkLeft", 0), b.get("eyeBlinkRight", 0))
    squint = max(b.get("eyeSquintLeft", 0), b.get("eyeSquintRight", 0))
    if blink > max(0.45, base["blink"] + 0.3):
        flags.append("Eyes closed")
    elif blink > max(0.2, base["blink"] + 0.1) or (squint > base["squint"] + 0.18 and blink > base["blink"] + 0.06):
        flags.append("Eyes half shut")
    mouth = max(b.get("jawOpen", 0) - 0.12, b.get("mouthFunnel", 0) - 0.12, b.get("mouthPucker", 0) - 0.35,
                b.get("mouthStretchLeft", 0) - 0.3, b.get("mouthStretchRight", 0) - 0.3)
    if mouth > 0:
        flags.append("Mid-word")
    odd = max(b.get("browDownLeft", 0) - base["brow"] - 0.25, b.get("noseSneerLeft", 0) - 0.4,
              b.get("cheekPuff", 0) - 0.3, b.get("mouthRollLower", 0) - 0.45, b.get("mouthRollUpper", 0) - 0.45,
              abs(b.get("mouthSmileLeft", 0) - b.get("mouthSmileRight", 0)) - 0.3,
              b.get("tongueOut", 0) - 0.2)
    if odd > 0:
        flags.append("Odd expression")
    yaw = m["yaw"] - base["yaw"]          # a side camera always sees the face turned
    if abs(yaw) > 22:
        flags.append("Looking away")
    elif max(b.get("eyeLookDownLeft", 0), b.get("eyeLookDownRight", 0)) > base["down"] + 0.22:
        flags.append("Eyes down")
    if m["sharp"] < base["sharp"] * 0.45:
        flags.append("Blurry")
    score = 100.0
    score -= 140 * max(0, blink - base["blink"]) + 120 * max(0, mouth) + 80 * max(0, odd)
    score -= 1.2 * max(0, abs(yaw) - 10) + 0.8 * max(0, abs(m["pitch"]) - 15)
    score += 12 * min(b.get("mouthSmileLeft", 0), b.get("mouthSmileRight", 0))
    score += 6 * min(1.5, m["sharp"] / max(1, base["sharp"]))
    score -= 30 * len(flags)
    return round(score, 1), flags


def baseline(readings):
    """A person's typical face: Josh always squints a little under his cap."""
    def med(f, default):
        vals = [f(m) for m in readings if m]
        return float(np.median(vals)) if vals else default
    return {
        "blink": min(0.25, med(lambda m: max(m["b"].get("eyeBlinkLeft", 0), m["b"].get("eyeBlinkRight", 0)), 0.1)),
        "down": med(lambda m: max(m["b"].get("eyeLookDownLeft", 0), m["b"].get("eyeLookDownRight", 0)), 0.3),
        "squint": med(lambda m: max(m["b"].get("eyeSquintLeft", 0), m["b"].get("eyeSquintRight", 0)), 0.3),
        "brow": med(lambda m: m["b"].get("browDownLeft", 0), 0.1),
        "sharp": med(lambda m: m["sharp"], 200.0),
        "yaw": med(lambda m: m["yaw"], 0.0) if len([m for m in readings if m]) >= 5 else 0.0,
    }


def jpeg(img_bgr, q=82):
    ok, buf = cv2.imencode(".jpg", img_bgr, [cv2.IMWRITE_JPEG_QUALITY, q])
    return buf.tobytes()


NEAR_S = 3.0       # a frame this close to its line may keep a gesture (it goes with the words)
_POOL = {}


def calm_pool(cap, data, person, angle, n=96):
    """Calm-face readings spread over the whole video for one person (and camera), read once per video.
    The moment doesn't need to match the line, so the best faces anywhere are fair game."""
    key = (id(data), person, angle)
    if key in _POOL:
        return _POOL[key]
    ts = sorted({f["t"] for f in data.get("faces", []) if f.get("frontal") and (person is None or f.get("person") == person)
                 and (angle is None or f.get("angle") == angle)})
    if len(ts) > n:
        ts = [ts[int(k * len(ts) / n)] for k in range(n)]
    out = []
    for t in ts:
        f = grab(cap, t)
        if f is None:
            continue
        faces = S.classify(f, data, person)
        if angle:
            faces = [x for x in faces if x["angle"] == angle]
        if not faces:
            continue
        face = max(faces, key=lambda x: x["box"][2])
        m = read_face(f, face["box"])
        if m:
            out.append({"t": round(float(t), 2), "frame": None, "face": face, "m": m,
                        "text": bool(data.get("avoid_text") and S.burned_text(f))})
    if len(_POOL) > 8:
        _POOL.clear()
    _POOL[key] = out
    return out


def candidates(cap, data, panel, person=None, angle=None, n=12, pads=(0.4, 3), avoid_text=None, used=()):
    """Up to `n` candidate moments for one panel, best first, each with a face crop and labels.

    panel: {"start", "end"}; person/angle: ids from the scan (None = anyone / any angle).
    Looks around the line first (those frames may keep a gesture), then at the calmest faces anywhere in the
    video: the frame doesn't have to be when the words are said. Each candidate says whether it is `near`."""
    avoid_text = data.get("avoid_text") if avoid_text is None else avoid_text
    seen, raw = set(), []
    s0, e0 = float(panel["start"]), float(panel["end"])
    for pad in pads:
        s, e = max(0.0, s0 - pad), e0 + pad
        k = 10 if pad < 1 else 14
        for t in np.linspace(s, max(s + 0.1, e), k):
            t = round(float(t), 2)
            if any(abs(t - u) < 0.25 for u in seen):
                continue
            seen.add(t)
            f = grab(cap, t)
            if f is None:
                continue
            faces = S.classify(f, data, person)
            if angle:
                faces = [x for x in faces if x["angle"] == angle] or ([] if pad < pads[-1] else faces)
            if not faces:
                continue
            face = max(faces, key=lambda x: x["box"][2])
            m = read_face(f, face["box"])
            if m is None:
                continue
            raw.append({"t": t, "frame": f, "face": face, "m": m, "text": bool(avoid_text and S.burned_text(f)),
                        "dist": 0 if s0 <= t <= e0 else min(abs(t - s0), abs(t - e0))})
        base = baseline([r["m"] for r in raw if not angle or r["face"]["angle"] == angle] or [r["m"] for r in raw])
        good = 0
        for r in raw:
            r["score"], r["flags"] = judge(r["m"], base)
            for fl in S.framing_flags(data, r["face"]):      # whiteboard, desk, half out of shot
                r["flags"].append(fl)
                r["score"] -= 80
            if r["text"]:
                r["flags"].append("Text on screen")
                r["score"] -= 60
            if angle and r["face"]["angle"] != angle:
                r["flags"].append("Other angle")
                r["score"] -= 50
            r["score"] -= 0.8 * r["dist"]
            good += not r["flags"]
        if good >= 3 and len(raw) >= n:
            break
    for r in calm_pool(cap, data, person, angle):     # the best faces anywhere in the video
        if not any(abs(r["t"] - u) < 0.25 for u in seen):
            seen.add(r["t"])
            raw.append(dict(r, dist=0 if s0 <= r["t"] <= e0 else min(abs(r["t"] - s0), abs(r["t"] - e0))))
    base = baseline([r["m"] for r in raw if not angle or r["face"]["angle"] == angle] or [r["m"] for r in raw])
    for r in raw:
        r["score"], r["flags"] = judge(r["m"], base)
        for fl in S.framing_flags(data, r["face"]):
            r["flags"].append(fl)
            r["score"] -= 80
        if r["text"]:
            r["flags"].append("Text on screen")
            r["score"] -= 60
        if angle and r["face"]["angle"] != angle:
            r["flags"].append("Other angle")
            r["score"] -= 50
        r["score"] -= min(2.0, 0.02 * r["dist"])     # timing only breaks ties
    if angle and not any(r["face"]["angle"] == angle and not r["flags"] for r in raw):
        # that camera isn't near the line: take the nearest moments it is on, anywhere in the video
        mid = (s0 + e0) / 2
        pool = sorted({f["t"] for f in data.get("faces", []) if f.get("person") == person and f.get("angle") == angle}, key=lambda t: abs(t - mid))[:20]
        for t in pool:
            f = grab(cap, t)
            if f is None:
                continue
            faces = [x for x in S.classify(f, data, person) if x["angle"] == angle]
            if not faces:
                continue
            face = max(faces, key=lambda x: x["box"][2])
            m = read_face(f, face["box"])
            if m:
                raw.append({"t": t, "frame": f, "face": face, "m": m, "text": bool(avoid_text and S.burned_text(f)),
                            "dist": min(abs(t - s0), abs(t - e0))})
        base = baseline([r["m"] for r in raw if not angle or r["face"]["angle"] == angle] or [r["m"] for r in raw])
        for r in raw:
            r["score"], r["flags"] = judge(r["m"], base)
            for fl in S.framing_flags(data, r["face"]):      # whiteboard, desk, half out of shot
                r["flags"].append(fl)
                r["score"] -= 80
            if r["text"]:
                r["flags"].append("Text on screen")
                r["score"] -= 60
            if r["face"]["angle"] != angle:
                r["flags"].append("Other angle")
                r["score"] -= 50
            r["score"] -= min(2.0, 0.02 * r["dist"])
    # moments already on another panel go to the back, so every panel gets its own (the same calm faces
    # rank first for every line now that timing doesn't matter)
    raw.sort(key=lambda r: (any(abs(r["t"] - u) < 4 for u in used), -r["score"]))
    out = []
    for r in raw:
        if any(abs(r["t"] - o["t"]) < (0.35 if r["dist"] <= NEAR_S else 2.0) for o in out):
            continue
        frame = r["frame"] if r["frame"] is not None else grab(cap, r["t"])
        if frame is None:
            continue
        crop = face_crop(frame, r["face"]["box"], 1.9, 200)
        out.append({"t": r["t"], "score": r["score"], "flags": r["flags"], "near": r["dist"] <= NEAR_S,
                    "label": ", ".join(r["flags"]) if r["flags"] else "Calm, eyes open",
                    "ok": not r["flags"], "person": r["face"]["person"], "angle": r["face"]["angle"],
                    "box": [round(v, 1) for v in r["face"]["box"]], "jpg": jpeg(crop)})
        if len(out) >= n:
            break
    return out


def pick(cands, used):
    """Best candidate not within 4 s of a moment already used on another panel."""
    for c in cands:
        if c["ok"] and all(abs(c["t"] - u) >= 4 for u in used):
            return c
    for c in cands:
        if all(abs(c["t"] - u) >= 4 for u in used):
            return c
    return cands[0] if cands else None


def mouth_activity(cap, data, start, end, n=8):
    """How much each person's mouth moves while a line is spoken: {person_id: activity}."""
    act = {}
    for t in np.linspace(start + 0.1, max(start + 0.2, end - 0.1), n):
        f = grab(cap, float(t))
        if f is None:
            continue
        for face in S.classify(f, data):
            m = read_face(f, face["box"])
            if m:
                act.setdefault(face["person"], []).append(m["b"].get("jawOpen", 0))
    return {p: round(float(np.std(v) + 0.5 * np.mean(v)), 4) for p, v in act.items() if len(v) >= 2}


def png_bytes(pil_img):
    buf = io.BytesIO()
    pil_img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def jpeg_pil(pil_img, size=None, q=80):
    im = pil_img.resize(size, Image.LANCZOS) if size else pil_img
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=q, optimize=True)
    return buf.getvalue()
