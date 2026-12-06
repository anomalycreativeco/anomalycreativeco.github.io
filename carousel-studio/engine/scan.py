"""Scan a video once: who is in it, from how many camera angles, side-by-side call or not.

No client settings involved. Faces are found with YuNet, recognised with SFace (who is who),
and each person's samples are grouped into camera angles by where the face sits and what the
frame around it looks like. The result is cached next to the video as <video>.scan.json plus
<video>.scan.npz (face embeddings).
"""
import json
import os
import numpy as np
import cv2

HERE = os.path.dirname(os.path.abspath(__file__))
YUNET = os.path.join(HERE, "models", "face_detection_yunet_2023mar.onnx")
MODEL_DIR = os.environ.get("CAROUSEL_MODELS") or os.path.expanduser(
    "~/Library/Application Support/Anomaly Studio Hub/carousel-studio/models")
SFACE = os.path.join(MODEL_DIR, "face_recognition_sface_2021dec.onnx")
SCAN_VERSION = 5
GEO_W = 0.5          # weight of face position/size against the frame thumbnail when grouping angles
ANGLE_SIM = 0.55

_det = {}
_rec = None


def detector(w, h):
    key = (w, h)
    if key not in _det:
        _det[key] = cv2.FaceDetectorYN.create(YUNET, "", (w, h), 0.7)
    return _det[key]


def recognizer():
    global _rec
    if _rec is None:
        _rec = cv2.FaceRecognizerSF.create(SFACE, "")
    return _rec


def detect(frame, scale=3):
    """All faces in a frame, in full-resolution coordinates (YuNet rows of 15 floats)."""
    small = cv2.resize(frame, (frame.shape[1] // scale, frame.shape[0] // scale))
    d = detector(small.shape[1], small.shape[0])
    _, faces = d.detect(small)
    if faces is None:
        return []
    out = []
    for f in faces:
        g = f.copy()
        g[:14] = g[:14] * scale
        out.append(g)
    return out


def embed(frame, face_row):
    rec = recognizer()
    crop = rec.alignCrop(frame, face_row)
    v = rec.feature(crop).flatten()
    return v / (np.linalg.norm(v) + 1e-9)


def frontal(f):
    w = f[2]
    lx, rx, nx = f[4], f[6], f[8]
    d = abs(rx - lx)
    if f[14] < 0.88 or d < 0.42 * w:
        return False
    return 0.3 < (nx - min(lx, rx)) / d < 0.7


def burned_text(frame):
    """Finished edits carry their own white captions in the lower middle."""
    h, w = frame.shape[:2]
    r = frame[int(h * .55):int(h * .9), int(w * .2):int(w * .8)]
    hsv = cv2.cvtColor(r, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 2] > 215) & (hsv[..., 1] < 40)).astype(np.uint8) * 255
    return float(cv2.Canny(m, 50, 150).mean()) > 0.2


def thumb(frame):
    g = cv2.cvtColor(cv2.resize(frame, (32, 18), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY).astype(np.float32)
    g = g.flatten()
    return (g - g.mean()) / (g.std() + 1e-6)


def content_box(mean_frame):
    """Bounding box of the non-black part of the picture (letterboxed calls have bars)."""
    g = cv2.cvtColor(mean_frame.astype(np.uint8), cv2.COLOR_BGR2GRAY)
    rows = np.where(g.mean(axis=1) > 12)[0]
    cols = np.where(g.mean(axis=0) > 12)[0]
    h, w = g.shape
    if len(rows) < h * 0.3 or len(cols) < w * 0.3:
        return [0, 0, w, h]
    return [int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1]


def _cluster(vectors, thresh):
    """Greedy cosine clustering on unit vectors. Returns labels and centroids."""
    cents, counts, labels = [], [], []
    for v in vectors:
        if cents:
            sims = np.array([float(np.dot(v, c / (np.linalg.norm(c) + 1e-9))) for c in cents])
            k = int(sims.argmax())
            if sims[k] >= thresh:
                cents[k] = cents[k] + v
                counts[k] += 1
                labels.append(k)
                continue
        cents.append(v.copy())
        counts.append(1)
        labels.append(len(cents) - 1)
    return np.array(labels), [c / (np.linalg.norm(c) + 1e-9) for c in cents], counts


CACHE_DIR = os.environ.get("CAROUSEL_CACHE")      # set by the runner: caches never land next to a client's video


def cache_base(video):
    if CACHE_DIR:
        os.makedirs(CACHE_DIR, exist_ok=True)
        import hashlib
        h = hashlib.sha1(os.path.abspath(video).encode()).hexdigest()[:10]
        return os.path.join(CACHE_DIR, os.path.splitext(os.path.basename(video))[0][:60] + "-" + h)
    return os.path.splitext(video)[0]


def scan(video, step=1.0, progress=None, force=False):
    base = cache_base(video)
    cache_j, cache_n = base + ".scan.json", base + ".scan.npz"
    if not force and os.path.exists(cache_j) and os.path.exists(cache_n):
        data = json.load(open(cache_j))
        if data.get("version") == SCAN_VERSION:
            z = np.load(cache_n)
            embs, thumbs = z["emb"], z["thumbs"]
            samples = data["samples"]
            for s, th in zip(samples, thumbs):
                s["thumb"] = th.tolist()
            box = data.get("content_box") or [0, 0, data["width"], data["height"]]
            gray = cv2.imread(base + ".mean.png", cv2.IMREAD_GRAYSCALE) if os.path.exists(base + ".mean.png") else None
            data.update(analyse(samples, data["faces"], embs, data["width"], data["height"], box,
                                None if gray is None else gray.astype(np.float32)))
            for s in samples:
                s.pop("thumb", None)
            return data, embs
    cap = cv2.VideoCapture(video)
    if not cap.isOpened():
        raise RuntimeError("cannot open " + video)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fw, fh = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    every = max(1, int(round(fps * step)))
    samples, faces, embs = [], [], []
    acc, nacc = None, 0

    for i in range(total):
        if i % every:
            if not cap.grab():
                break
            continue
        ok, f = cap.read()
        if not ok:
            break
        t = round(i / fps, 2)
        if len(samples) % max(1, int(total / every / 200)) == 0:
            acc = f.astype(np.float32) if acc is None else acc + f
            nacc += 1
        rows = detect(f)
        s = {"t": t, "text": burned_text(f), "faces": [], "thumb": thumb(f).round(2).tolist()}
        for r in rows:
            if r[2] < fw * 0.025:          # tiny background faces, posters
                continue
            try:
                e = embed(f, r)
            except cv2.error:
                continue
            s["faces"].append(len(faces))
            faces.append({"s": len(samples), "t": t, "box": [round(float(v), 1) for v in r[:4]],
                          "row": [round(float(v), 2) for v in r[:15]], "frontal": bool(frontal(r))})
            embs.append(e)
        samples.append(s)
        if progress and len(samples) % 30 == 0:
            progress(min(0.99, i / max(1, total)))
    cap.release()
    embs = np.array(embs, dtype=np.float32) if embs else np.zeros((0, 128), np.float32)
    mean_frame = (acc / max(1, nacc)) if acc is not None else np.zeros((fh, fw, 3))
    gray = cv2.cvtColor(mean_frame.astype(np.uint8), cv2.COLOR_BGR2GRAY)
    cv2.imwrite(base + ".mean.png", gray)
    data = analyse(samples, faces, embs, fw, fh, content_box(mean_frame), gray.astype(np.float32))
    data.update({"version": SCAN_VERSION, "video": os.path.abspath(video), "fps": fps,
                 "duration": round(total / fps, 2), "width": fw, "height": fh, "step": step,
                 "samples": [{k: v for k, v in s.items() if k != "thumb"} for s in samples], "faces": faces})
    json.dump(data, open(cache_j, "w"))
    np.savez_compressed(cache_n, emb=embs, thumbs=np.array([s["thumb"] for s in samples], np.float32))
    return data, embs


def _edges(gray, x0, x1, y0, y1, axis, thr=0.35):
    """Straight edges in the time-averaged picture: rows (axis 0) or columns (axis 1) where most
    pixels across [x0,x1] x [y0,y1] change brightness sharply."""
    sub = gray[max(0, y0):y1, max(0, x0):x1]
    if sub.size == 0:
        return []
    if axis == 0:
        frac = (np.abs(np.diff(sub, axis=0)) > 12).mean(axis=1)
        return [y0 + i + 1 for i, v in enumerate(frac) if v > thr]
    frac = (np.abs(np.diff(sub, axis=1)) > 12).mean(axis=0)
    return [x0 + i + 1 for i, v in enumerate(frac) if v > thr]


def tile_box(gray, faces_in_tile, half, box, inner):
    """One person's video tile in a call layout, a few px inside its border."""
    if not faces_in_tile:
        return None
    lefts = [f["box"][0] for f in faces_in_tile]
    rights = [f["box"][0] + f["box"][2] for f in faces_in_tile]
    tops = [f["box"][1] for f in faces_in_tile]
    bots = [f["box"][1] + f["box"][3] for f in faces_in_tile]
    fl, fr = np.percentile(lefts, 5), np.percentile(rights, 95)
    ft, fb = np.percentile(tops, 5), np.percentile(bots, 95)
    band0, band1 = int(ft), int(min(box[3], fb + (fb - ft) * 2))
    v = _edges(gray, box[0], box[2], band0, band1, 1, 0.6)
    # the tile border is the edge nearest the frame's centre line, not a picture frame on their wall
    w = half[1] - half[0]
    x0 = max([x for x in v if x < fl and x >= half[0] - 0.12 * w] or [half[0]])
    x1 = min([x for x in v if x > fr and x <= half[1] + 0.12 * w] or [half[1]])
    if inner == "left":
        near = [x for x in v if x < fl and abs(x - half[0]) < 0.12 * w]
        x0 = min(near, key=lambda x: abs(x - half[0])) if near else x0
    else:
        near = [x for x in v if x > fr and abs(half[1] - x) < 0.12 * w]
        x1 = min(near, key=lambda x: abs(half[1] - x)) if near else x1
    h = _edges(gray, int(x0) + 6, int(x1) - 6, box[1], box[3], 0, 0.35)
    y0 = max([y for y in h if y < ft] or [box[1]])
    y1 = min([y for y in h if y > fb] or [box[3]])
    if x1 - x0 < 100 or y1 - y0 < 100:
        return None
    return [int(x0) + 4, int(y0) + 4, int(x1) - 4, int(y1) - 4]


def touches_edge(b, box, margin=0.01):
    """Face box [x, y, w, h] runs into the left, right or top edge of the picture: not fully in frame."""
    bx0, by0, bx1, by1 = box
    mw, mh = margin * (bx1 - bx0), margin * (by1 - by0)
    return b[0] <= bx0 + mw or b[0] + b[2] >= bx1 - mw or b[1] <= by0 + mh


def framing_flags(data, face):
    """Why one detected face isn't a usable moment: cut off by the frame, an angle that isn't a talking-head
    shot, or framed unlike that angle normally is (he stood up, leaned to the desk, walked to the board)."""
    box = data.get("content_box") or [0, 0, data.get("width", 1), data.get("height", 1)]
    box = (data.get("tiles") or {}).get(face.get("person")) or box       # side-by-side: their own half
    b = face["box"]
    flags = []
    if touches_edge(b, box):
        flags.append("Not fully in frame")
    ang = next((a for p in data.get("people", []) for a in p.get("angles", []) if a["id"] == face.get("angle")), None)
    if ang:
        if not ang.get("usable", ang.get("framed", True)):
            flags.append("Not a talking-head shot")
        elif "cx" in ang:
            bw, bh = max(1.0, box[2] - box[0]), max(1.0, box[3] - box[1])
            cx, cy = (b[0] + b[2] / 2 - box[0]) / bw, (b[1] + b[3] / 2 - box[1]) / bh
            ratio = (b[2] / bw) / max(ang["fw_rel"], 1e-4)
            if abs(cx - ang["cx"]) > 0.15 or abs(cy - ang["cy"]) > 0.15 or not 0.6 <= ratio <= 1.6:
                flags.append("Not his usual framing")
    flags += panel_flags(data, face, ang)
    return flags


def panel_flags(data, face, ang=None, panel_aspect=1080 / 675):
    """Where the face lands in the carousel panel, using the same crop as render.crop_panel (their half of a
    side-by-side first, that camera's zoom, centred on the face but stopped at the frame's edge). A face near the
    edge of its camera can end up in a corner with the desk or paper filling the panel."""
    fw, fh = data.get("width") or 1, data.get("height") or 1
    region = (data.get("tiles") or {}).get(face.get("person")) or [0, 0, fw, fh]
    rw, rh = max(1.0, region[2] - region[0]), max(1.0, region[3] - region[1])
    cw, ch = rw, rw / panel_aspect
    if ch > rh:
        ch, cw = rh, rh * panel_aspect
    z = (ang or {}).get("zoom") or 1.0
    if z > 1:
        cw, ch = cw / z, ch / z
    b = face["box"]
    fcx, fcy = b[0] + b[2] / 2 - region[0], b[1] + b[3] / 2 - region[1]
    x0 = min(max(fcx - cw / 2, 0), rw - cw)
    y0 = min(max(fcy - ch * 0.38, 0), rh - ch)
    px, py = (fcx - x0) / cw, (fcy - y0) / ch
    out = []
    if not 0.25 <= px <= 0.75 or not 0.12 <= py <= 0.6:
        out.append("Pushed to the edge of the panel")
    if b[2] / cw < 0.07:
        out.append("Small in the panel")
    return out


def analyse(samples, faces, embs, fw, fh, box, gray=None):
    """People, angles, layout, burned-in text, zoom."""
    n_samples = max(1, len(samples))
    if not faces:
        return {"people": [], "layout": "none", "tiles": None, "avoid_text": False, "content_box": box}
    labels, cents, counts = _cluster(list(embs), 0.40)
    # merge near-duplicate identities
    merged = list(range(len(cents)))
    for a in range(len(cents)):
        for b in range(a):
            if merged[b] == b and float(np.dot(cents[a], cents[b])) > 0.45:
                merged[a] = merged[b]
                break
    labels = np.array([merged[l] for l in labels])
    for i, f in enumerate(faces):
        f["pid"] = int(labels[i])
    min_n = max(8, int(0.04 * len(faces)))
    people = []
    for pid in sorted(set(labels.tolist())):
        idx = [i for i, f in enumerate(faces) if f["pid"] == pid]
        widths = [faces[i]["box"][2] / fw for i in idx]
        if len(idx) < min_n or np.median(widths) < 0.04:
            continue
        xs = [(faces[i]["box"][0] + faces[i]["box"][2] / 2) / fw for i in idx]
        c = embs[idx].mean(axis=0)
        people.append({"id": "p%d" % len(people), "pid": pid, "samples": len(idx),
                       "screen": round(len(idx) / n_samples, 3), "x": round(float(np.median(xs)), 3),
                       "face_w": round(float(np.median(widths)), 4),
                       "centroid": (c / (np.linalg.norm(c) + 1e-9)).round(5).tolist()})
    people.sort(key=lambda p: -p["samples"])
    for k, p in enumerate(people):
        p["id"] = "p%d" % k
    keep = {p["pid"]: p["id"] for p in people}
    for f in faces:
        f["person"] = keep.get(f["pid"])
    # layout: two people on screen at once for a good share of the video
    together = sum(1 for s in samples if len({faces[i]["person"] for i in s["faces"] if faces[i]["person"]}) >= 2)
    layout, tiles = "single", None
    if len(people) >= 2 and together / n_samples >= 0.25:
        a, b = sorted(people[:2], key=lambda p: p["x"])
        x0, y0, x1, y1 = box
        mid = int(fw * (a["x"] + b["x"]) / 2)
        tiles = {a["id"]: [x0, y0, mid, y1], b["id"]: [mid, y0, x1, y1]}
        if gray is not None:
            for p, half, inner in ((a, (x0, mid), "right"), (b, (mid, x1), "left")):
                tb = tile_box(gray, [f for f in faces if f.get("person") == p["id"]], half, box, inner)
                if tb:
                    tiles[p["id"]] = tb
        layout = "split"
    elif len(people) >= 2:
        layout = "cuts"          # people shown one at a time (separate cameras)
    # angles per person: same camera = similar framing and background
    thumbs = None
    for p in people:
        idx = [i for i, f in enumerate(faces) if f["person"] == p["id"]]
        feats = []
        for i in idx:
            f = faces[i]
            th = np.array(samples[f["s"]]["thumb"], np.float32)
            geo = np.array([(f["box"][0] + f["box"][2] / 2) / fw, (f["box"][1] + f["box"][3] / 2) / fh,
                            f["box"][2] / fw * 3], np.float32) * GEO_W
            v = np.concatenate([th / np.sqrt(len(th)), geo])
            feats.append(v / (np.linalg.norm(v) + 1e-9))
        if layout == "split":
            lab, n_ang = np.zeros(len(idx), int), [len(idx)]
        else:
            lab, _, n_ang = _cluster(feats, ANGLE_SIM)
        big = [k for k, n in enumerate(n_ang) if n >= max(10, 0.12 * len(idx))]
        pbox = tiles[p["id"]] if tiles and p["id"] in tiles else box      # side-by-side: their own half
        bx0, by0, bx1, by1 = pbox
        bw, bh = max(1.0, bx1 - bx0), max(1.0, by1 - by0)
        big.sort(key=lambda k: -n_ang[k])
        p["angles"] = []
        for rank, k in enumerate(big):
            members = [idx[j] for j in range(len(idx)) if lab[j] == k]
            fwid = float(np.median([faces[i]["box"][2] / fw for i in members]))
            ang_id = "%s-a%d" % (p["id"], rank)
            # where the face sits in this shot: a talking head is roughly centred and not cut off; a desk,
            # writing or whiteboard shot has the face pushed to a corner or off the top
            bxs = [faces[i]["box"] for i in members]
            cx = float(np.median([(b[0] + b[2] / 2 - bx0) / bw for b in bxs]))
            cy = float(np.median([(b[1] + b[3] / 2 - by0) / bh for b in bxs]))
            top = float(np.median([(b[1] - by0) / bh for b in bxs]))
            edge = float(np.mean([touches_edge(b, pbox) for b in bxs]))
            p["angles"].append({"id": ang_id, "samples": len(members), "face_w": round(fwid, 4),
                                "cx": round(cx, 3), "cy": round(cy, 3), "fw_rel": round(float(np.median([b[2] / bw for b in bxs])), 4),
                                "framed": bool(0.2 <= cx <= 0.8 and top >= 0.02 and edge < 0.3),
                                "centroid": np.mean([feats[idx.index(i)] for i in members], axis=0).round(5).tolist()})
            for i in members:
                faces[i]["angle"] = ang_id
        # zoom: punch in until the face is about 12% of the panel width (Josh 1.5, Stephen 1.0 were approved)
        crop_w = (tiles[p["id"]][2] - tiles[p["id"]][0]) / fw if tiles else 1.0
        for a in p["angles"]:
            rel = a["face_w"] / crop_w
            z = float(np.clip((0.16 if tiles else 0.12) / max(rel, 1e-3), 1.0, 1.25 if tiles else 1.6))
            a["zoom"] = 1.0 if z < 1.12 else round(z, 2)
    return {"people": people, "layout": layout, "tiles": tiles, "content_box": box,
            # off: source videos are stripped (no captions or graphics, Daniel 2026-12-05), and the detector
            # mistook white shirts and paper on the desk for captions. burned_text() stays for reference.
            "avoid_text": False}


def classify(frame, data, wanted_person=None):
    """Faces in a frame tagged with person and angle (by the scan's centroids)."""
    fh, fw = frame.shape[:2]
    out = []
    th = thumb(frame)
    for r in detect(frame):
        if r[2] < fw * 0.025:
            continue
        try:
            e = embed(frame, r)
        except cv2.error:
            continue
        best, bs = None, 0.30
        for p in data["people"]:
            s = float(np.dot(e, np.array(p["centroid"], np.float32)))
            if s > bs:
                best, bs = p, s
        if best is None:
            continue
        ang = None
        if best.get("angles"):
            geo = np.array([(r[0] + r[2] / 2) / fw, (r[1] + r[3] / 2) / fh, r[2] / fw * 3], np.float32) * GEO_W
            v = np.concatenate([th / np.sqrt(len(th)), geo])
            v = v / (np.linalg.norm(v) + 1e-9)
            ang = max(best["angles"], key=lambda a: float(np.dot(v, np.array(a["centroid"], np.float32))))["id"]
        out.append({"row": r, "box": [float(x) for x in r[:4]], "person": best["id"], "sim": round(bs, 3), "angle": ang})
    if wanted_person:
        out = [o for o in out if o["person"] == wanted_person]
    return out


def summary(data):
    """What the hub shows: '2 people, 1 angle each, side-by-side call'."""
    return {"layout": data["layout"], "avoid_text": data["avoid_text"], "tiles": data["tiles"],
            "people": [{"id": p["id"], "screen": p["screen"],
                        "angles": [{"id": a["id"], "zoom": a["zoom"], "samples": a["samples"]} for a in p.get("angles", [])]}
                       for p in data["people"]]}
