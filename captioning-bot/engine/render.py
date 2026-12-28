"""Draw caption pages onto a video in a client's look and write a finished MP4.

Pillow draws each caption state once (a transparent strip the width of the video); FFmpeg lays
the strip over the picture and re-encodes with Apple's hardware H.264 encoder. The sound is
copied untouched when it can be. Nothing here needs the network."""
import glob
import json
import os
import subprocess

from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(os.path.dirname(HERE), "bin")
FFMPEG = os.environ.get("CAPTION_FFMPEG") or os.path.join(BIN, "ffmpeg")
FFPROBE = os.environ.get("CAPTION_FFPROBE") or os.path.join(BIN, "ffprobe")
FONT_DIRS = [os.path.join(os.path.dirname(HERE), "fonts"),
             os.path.expanduser("~/Library/Application Support/Anomaly Studio Hub/captioning-bot/fonts"),
             os.path.expanduser("~/Library/Fonts"), "/Library/Fonts", "/System/Library/Fonts",
             "/System/Library/Fonts/Supplemental"]
REF_W = 1080.0        # look sizes are given for a 1080-wide video and scaled to the real width


class RenderError(Exception):
    pass


# ---------------------------------------------------------------- the video
def probe(video):
    out = subprocess.run([FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json", video],
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise RenderError("This file could not be read as a video.")
    info = json.loads(out.stdout)
    v = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    a = next((s for s in info["streams"] if s.get("codec_type") == "audio"), None)
    if not v:
        raise RenderError("This file has no picture track.")
    w, h = int(v["width"]), int(v["height"])
    rot = 0
    for sd in v.get("side_data_list", []):
        if "rotation" in sd:
            rot = int(sd["rotation"])
    if abs(rot) in (90, 270):
        w, h = h, w
    num, den = (v.get("r_frame_rate") or "30/1").split("/")
    fps = float(num) / float(den or 1)
    duration = float(info["format"].get("duration") or v.get("duration") or 0)
    return {"w": w, "h": h, "fps": fps, "fps_str": v.get("r_frame_rate") or "30/1", "duration": duration,
            "bitrate": int(v.get("bit_rate") or info["format"].get("bit_rate") or 0),
            "audio": (a or {}).get("codec_name"), "has_audio": bool(a),
            "hdr": v.get("color_transfer") in ("arib-std-b67", "smpte2084")}


def footage_area(video, info):
    """(top, bottom) of the real picture, in pixels, ignoring black bars above and below.
    Captions sit on the footage, never in a black bar, even when a title is typed in the bar."""
    sw, sh = 108, 192
    acc = None
    for k in range(1, 9):
        t = info["duration"] * k / 9.0
        out = subprocess.run([FFMPEG, "-v", "error", "-ss", "%.2f" % t, "-i", video, "-frames:v", "1",
                              "-vf", "scale=%d:%d,format=gray" % (sw, sh), "-f", "rawvideo", "-"],
                             capture_output=True)
        buf = out.stdout
        if len(buf) != sw * sh:
            continue
        acc = bytearray(buf) if acc is None else bytearray(max(a, b) for a, b in zip(acc, buf))
    if acc is None:
        return 0, info["h"]
    floor = min(acc) + 8      # bars are flat black; even dark footage has some life in it
    lit = [sum(1 for x in acc[r * sw:(r + 1) * sw] if x > floor) / float(sw) > 0.7 for r in range(sh)]
    best, cur_start, best_run = (0, sh), None, 0
    for r in range(sh + 1):
        if r < sh and lit[r]:
            cur_start = r if cur_start is None else cur_start
        elif cur_start is not None:
            if r - cur_start > best_run:
                best_run, best = r - cur_start, (cur_start, r)
            cur_start = None
    # a real bar is dead flat black in every frame, apart from a title typed in it; a dark ceiling
    # or floor only looks like one, so that side still counts as picture
    floor = min(acc) + 3

    def is_bar(r0, r1):
        part = acc[r0 * sw:r1 * sw]
        return len(part) > 0 and sum(1 for x in part if x <= floor) / float(len(part)) >= 0.6
    if best_run >= sh * 0.25:
        best = (best[0] if is_bar(0, best[0]) else 0, best[1] if is_bar(best[1], sh) else sh)
        best_run = best[1] - best[0]
    if best_run >= sh * 0.92 or best_run < sh * 0.25:
        return 0, info["h"]
    return int(best[0] * info["h"] / sh), int(best[1] * info["h"] / sh)


def title_clears(video, info, look_for=45.0, skip=0.0):
    """Seconds until a title typed over the picture goes away, or 0 when there is no such title
    (or it never leaves). A title is thin bright lettering, centred, in the middle part of the
    picture, that sits perfectly still from the first frame. `skip` starts looking that far in."""
    import numpy as np
    sw, sh, rate = 180, 320, 4.0
    span = min(look_for, info["duration"] - skip)
    out = subprocess.run([FFMPEG, "-v", "error", "-ss", "%.2f" % skip, "-t", "%.2f" % span, "-i", video, "-an",
                          "-vf", "fps=%g,scale=%d:%d:flags=area,format=gray" % (rate, sw, sh),
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    n = len(out) // (sw * sh)
    if n < 12:
        return 0.0
    lift = np.zeros((n, sh, sw), dtype=np.int16)
    grey = np.zeros((n, sh, sw), dtype=np.int16)
    for i in range(n):
        g = Image.frombytes("L", (sw, sh), out[i * sw * sh:(i + 1) * sw * sh])
        opened = g.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5))
        grey[i] = np.asarray(g, dtype=np.int16)
        lift[i] = grey[i] - np.asarray(opened, dtype=np.int16)

    def find(contrast, bright, must_leave):
        thin = (lift > contrast) & (grey > bright)
        still = thin[:5].all(axis=0)
        if must_leave:      # faint lettering: only what is gone by the end counts, so the set never does
            still &= thin[-12:].mean(axis=0) < 0.25
        still[:int(sh * 0.25)] = False
        still[int(sh * 0.78):] = False
        rows = still.sum(axis=1)
        if still.sum() < 60:
            return 0.0
        # the densest run of rows (small gaps allowed) is the title block
        best, cur, gap, start = (0, 0, 0), 0, 0, None
        for r in range(sh + 1):
            v = rows[r] if r < sh else 0
            if v >= 2:
                start = r if start is None else start
                cur += int(v)
                gap = 0
            elif start is not None:
                gap += 1
                if gap > 5 or r == sh:
                    if cur > best[0]:
                        best = (cur, start, r - gap + 1)
                    cur, gap, start = 0, 0, None
        count, r0, r1 = best
        block = np.zeros_like(still)
        block[r0:r1] = still[r0:r1]
        xs = np.nonzero(block)[1]
        if count < (150 if must_leave else 60) or len(xs) == 0:
            return 0.0
        if abs(xs.mean() - sw / 2.0) > sw * 0.07 or (xs.max() - xs.min()) < sw * 0.35:
            return 0.0
        here = np.array([(thin[i] & block).sum() / float(count) for i in range(n)])
        for i in range(5, n - 1):
            if here[i] < 0.35 and here[i + 1] < 0.35:
                return round(i / rate, 2)
        return 0.0
    # a crisp white title first; then a see-through one over something bright, such as a white shirt
    return find(60, 170, False) or find(22, 150, True)


# ---------------------------------------------------------------- fonts
_FACES = None


def _faces():
    """Every font on this Mac by full name ("Avenir Next Demi Bold") -> (file, index)."""
    global _FACES
    if _FACES is None:
        _FACES = {}
        for d in FONT_DIRS:
            for path in sorted(glob.glob(os.path.join(d, "*.[ot]t[fc]"))):
                for i in range(40):
                    try:
                        fam, style = ImageFont.truetype(path, 20, index=i).getname()
                    except Exception:
                        break
                    for name in ("%s %s" % (fam, style), fam if style in ("Regular", "Roman") else None):
                        if name:
                            _FACES.setdefault(name.lower(), (path, i))
                    if not path.lower().endswith("c"):
                        break
    return _FACES


def font_names():
    return sorted({k.title() for k in _faces()})


def load_font(name, px):
    hit = _faces().get((name or "").lower())
    if not hit:
        hit = _faces().get("avenir next heavy") or _faces().get("helvetica neue bold") or next(iter(_faces().values()))
    return ImageFont.truetype(hit[0], int(px), index=hit[1])


def italic_of(name):
    """The italic cut of a font by name, or None when this Mac has none (the words are slanted then)."""
    base = (name or "").lower().strip()
    stem = base[:-len(" regular")] if base.endswith(" regular") else base[:-len(" roman")] if base.endswith(" roman") else base
    for cand in (stem + " italic", stem + " oblique", stem + " it"):
        if cand in _faces():
            return cand
    return None


# ---------------------------------------------------------------- drawing
def _rgba(hex_color, alpha=255):
    h = (hex_color or "#FFFFFF").lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha)


class Painter:
    """Draws one caption page with one word lit. Sizes come from the look, scaled to the video."""

    def __init__(self, look, width):
        self.look = look
        self.W = width
        k = width / REF_W
        self.k = k
        self.size = float(look.get("size", 64)) * k
        self.track = float(look.get("letterSpacing", 0)) / 100.0   # in hundredths of the font size
        self.word_gap = float(look.get("wordSpacing", 100)) / 100.0   # percent of the font's normal space
        self.stroke = int(round(float(look.get("outline", 0)) * k))
        self.shadow = float(look.get("shadow", 0)) * k
        self.gap = float(look.get("lineGap", 1.12))
        hl = look.get("highlight") or {}
        self.hl_mode = hl.get("mode", "none")
        self.hl_color = hl.get("color", "#F7C531")
        self.hl_text = hl.get("text") or look.get("text", "#FFFFFF")
        self.max_w = width * float(look.get("maxWidth", 86)) / 100.0
        self.pad = int(self.size * 0.6) + self.stroke + int(self.shadow * 3)
        lines = max(1, min(2, int(look.get("lines", 1))))
        self.H = int(self.size * self.gap * lines + self.pad * 2)
        self.H += self.H % 2

    def _cast(self, distance):
        """Where a shadow lands: `distance` pixels away at the look's angle (0 is straight up,
        clockwise, so the usual 145 throws it down and a little to the right)."""
        import math
        a = math.radians(float(self.look.get("shadowAngle", 145)))
        return (int(round(math.sin(a) * distance)), int(round(-math.cos(a) * distance)))

    def _text_w(self, font, text):
        return font.getlength(text) + self.track * font.size * max(0, len(text) - 1)

    def _draw_text(self, draw, xy, text, font, fill, stroke_fill=None, stroke=0):
        if not self.track:
            draw.text(xy, text, font=font, fill=fill, stroke_width=stroke, stroke_fill=stroke_fill, anchor="ls")
            return
        x, y = xy
        for ch in text:
            draw.text((x, y), ch, font=font, fill=fill, stroke_width=stroke, stroke_fill=stroke_fill, anchor="ls")
            x += font.getlength(ch) + self.track * font.size

    def _fit(self, lines, second=False):
        size = self.size
        name = (italic_of(self.look.get("font")) if second else None) or self.look.get("font")
        lines[:] = [[w.replace("'", "\u2019") for w in line] for line in lines]   # a real apostrophe sits closer
        while True:   # a long line shrinks to fit instead of running off the picture
            font = load_font(name, size)
            space = max(0.0, font.getlength(" ") * self.word_gap + self.track * font.size)
            widths = [[self._text_w(font, w) for w in line] for line in lines]
            totals = [sum(ws) + space * (len(ws) - 1) for ws in widths]
            if max(totals) <= self.max_w or size < self.size * 0.55:
                return font, space, widths, totals
            size *= 0.94

    def extent(self, lines):
        """(left, right, top, bottom) of the words inside the strip, in pixels."""
        totals = self._fit(lines)[3]
        half = max(totals) / 2.0
        block = self.size * self.gap * len(lines)
        return (self.W / 2.0 - half, self.W / 2.0 + half, (self.H - block) / 2.0, (self.H + block) / 2.0)

    def page(self, lines, active, lift=False, second=False):
        """lines: [[word text, ...], ...]; active: index of the lit word across the page, or None.
        lift: the picture behind this phrase is close to the text colour, so add a drop shadow.
        second: a second voice is speaking, so the words are the italic of the font, in yellow."""
        font, space, widths, totals = self._fit(lines, second)
        colour = self.look.get("speaker2Color", "#F7C531") if second else self.look.get("text", "#FFFFFF")
        img = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
        text_layer = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(text_layer)
        box_layer = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
        bdraw = ImageDraw.Draw(box_layer)
        ascent, descent = font.getmetrics()
        line_h = self.size * self.gap
        block_h = line_h * len(lines)
        y0 = (self.H - block_h) / 2.0
        n = 0
        for li, line in enumerate(lines):
            x = (self.W - totals[li]) / 2.0
            base = y0 + line_h * li + (line_h + ascent - descent) / 2.0
            for wi, word in enumerate(line):
                lit = active is not None and n == active
                fill = _rgba(colour)
                if lit and self.hl_mode == "color":
                    fill = _rgba(self.look.get("text", "#FFFFFF") if second else self.hl_color)
                if lit and self.hl_mode == "box":
                    px, py = font.size * 0.16, font.size * 0.08
                    bdraw.rounded_rectangle([x - px, base - ascent - py, x + widths[li][wi] + px, base + descent + py],
                                            radius=font.size * 0.18, fill=_rgba(self.hl_color))
                    fill = _rgba(self.hl_text)
                box_lit = lit and self.hl_mode == "box"
                self._draw_text(draw, (x, base), word, font, fill,
                                stroke_fill=_rgba(self.look.get("outlineColor", "#000000")),
                                stroke=0 if box_lit else self.stroke)
                x += widths[li][wi] + space
                n += 1
        if second and not italic_of(self.look.get("font")):     # no italic cut on this Mac: slant the words
            lean = 0.2
            text_layer = text_layer.transform(text_layer.size, Image.AFFINE, (1, lean, -lean * self.H / 2.0, 0, 1, 0), Image.BICUBIC)
        if self.shadow > 0:
            alpha = text_layer.split()[3]
            sh = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
            sh.putalpha(alpha.point(lambda a: int(a * 0.75)))
            sh = sh.filter(ImageFilter.GaussianBlur(self.shadow))
            img.alpha_composite(sh, self._cast(self.shadow * 0.6))
        if lift:
            # a true drop shadow: thrown to one side and barely blurred, so it never reads as an outline
            sh = Image.new("RGBA", (self.W, self.H), _rgba(self.look.get("liftColor") or _opposite(colour), 0))
            sh.putalpha(text_layer.split()[3].point(lambda a: int(a * 0.85)))
            sh = sh.filter(ImageFilter.GaussianBlur(1.6 * self.k))
            img.alpha_composite(sh, self._cast(max(4.0 * self.k, self.size * 0.07)))
        img.alpha_composite(box_layer)
        img.alpha_composite(text_layer)
        return img


def _opposite(hex_color):
    r, g, b, _ = _rgba(hex_color)
    return "#000000" if (0.299 * r + 0.587 * g + 0.114 * b) > 110 else "#FFFFFF"


def blending(video, info, painter, pages, y):
    """For each page, True when the picture behind the words is close enough to the text colour
    that the words are hard to read. One quick pass over the strip of picture the captions sit on."""
    look = painter.look
    if look.get("autoShadow", True) is False or painter.stroke >= 2 or not pages:
        return [False] * len(pages)
    sw, sh, rate = 96, 12, 5.0
    out = subprocess.run([FFMPEG, "-v", "error", "-i", video, "-an",
                          "-vf", "fps=%g,crop=%d:%d:0:%d,scale=%d:%d:flags=area,format=gray" % (rate, painter.W, painter.H, y, sw, sh),
                          "-f", "rawvideo", "-"], capture_output=True).stdout
    frames = len(out) // (sw * sh)
    r, g, b, _ = _rgba(look.get("text"))
    text_lum = 0.299 * r + 0.587 * g + 0.114 * b
    near = float(look.get("autoShadowNear", 70))      # how close in brightness counts as blending in
    share = float(look.get("autoShadowShare", 0.22))  # how much of the phrase's backdrop has to blend
    flags = []
    for p in pages:
        lines = [[w["w"] for w in l] for l in p["lines"]]
        x0, x1, y0, y1 = painter.extent(lines)
        c0, c1 = max(0, int(x0 * sw / painter.W)), min(sw, int(x1 * sw / painter.W) + 1)
        r0, r1 = max(0, int(y0 * sh / painter.H)), min(sh, int(y1 * sh / painter.H) + 1)
        f0, f1 = int(p["s"] * rate), min(frames, int(p["e"] * rate) + 1)
        worst = 0.0
        for f in range(f0, f1):
            base = f * sw * sh
            close = total = 0
            for row in range(r0, r1):
                seg = out[base + row * sw + c0: base + row * sw + c1]
                total += len(seg)
                close += sum(1 for v in seg if abs((v - 16) * 255.0 / 219.0 - text_lum) < near)
            if total:
                worst = max(worst, close / float(total))
        flags.append(worst >= share)
    # one look per video: when any phrase needs the shadow, every phrase gets it
    if look.get("autoShadowWhole", True) and any(flags):
        flags = [True] * len(flags)
    return flags


def _states(pages, mode):
    """[(start, end, page index, active word index or None)] in time order."""
    out = []
    for pi, p in enumerate(pages):
        words = [w for line in p["lines"] for w in line]
        if mode == "none" or not words:
            out.append((p["s"], p["e"], pi, None))
            continue
        for wi, w in enumerate(words):
            start = p["s"] if wi == 0 else w["s"]
            end = words[wi + 1]["s"] if wi + 1 < len(words) else p["e"]
            out.append((start, end, pi, wi))
    return out


def preview_frame(video, pages, look, at, out_png, auto=True):
    """One still of the captioned video at a moment, for checking a look."""
    info = probe(video)
    top, bottom = footage_area(video, info)
    painter = Painter(look, info["w"])
    y = _strip_y(look, painter, top, bottom, info["h"])
    raw = subprocess.run([FFMPEG, "-v", "error", "-ss", "%.2f" % at, "-i", video, "-frames:v", "1",
                          "-f", "rawvideo", "-pix_fmt", "rgba", "-"], capture_output=True).stdout
    frame = Image.frombytes("RGBA", (info["w"], info["h"]), raw)
    lift = blending(video, info, painter, pages, y) if auto else [False] * len(pages)
    for s, e, pi, wi in _states(pages, painter.hl_mode):
        if s <= at < e:
            frame.alpha_composite(painter.page([[w["w"] for w in l] for l in pages[pi]["lines"]], wi, lift[pi], pages[pi].get("sp") == 2), (0, y))
            break
    frame.convert("RGB").save(out_png)
    return out_png


def _strip_y(look, painter, top, bottom, height):
    pos = look.get("position", 72)
    if (top > 0 or bottom < height) and look.get("positionBars") not in (None, ""):
        pos = look["positionBars"]      # videos with black bars can sit at their own height
    centre = top + (bottom - top) * float(pos) / 100.0
    y = int(round(centre - painter.H / 2.0))
    y = max(top, min(y, bottom - painter.H)) if bottom - top >= painter.H else max(0, min(y, height - painter.H))
    return y - (y % 2)


def burn(video, pages, look, out_path, progress=None, log_path=None):
    info = probe(video)
    if info["duration"] <= 0:
        raise RenderError("This video's length could not be read.")
    top, bottom = footage_area(video, info)
    painter = Painter(look, info["w"])
    y = _strip_y(look, painter, top, bottom, info["h"])
    states = _states(pages, painter.hl_mode)
    lift = blending(video, info, painter, pages, y)
    blank = bytes(painter.W * painter.H * 4)
    cache = {}

    def frame_bytes(pi, wi):
        key = (pi, wi)
        if key not in cache:
            if len(cache) > 400:
                cache.clear()
            cache[key] = painter.page([[w["w"] for w in l] for l in pages[pi]["lines"]], wi, lift[pi], pages[pi].get("sp") == 2).tobytes()
        return cache[key]

    src_rate = info["bitrate"] or 10_000_000
    rate = int(min(max(src_rate * 1.1, 6_000_000), 24_000_000))
    audio = ["-c:a", "copy"] if info["audio"] == "aac" else ["-c:a", "aac_at", "-b:a", "256k"]
    tmp = out_path + ".part.mp4"
    cmd = [FFMPEG, "-y", "-v", "error", "-i", video,
           "-f", "rawvideo", "-pix_fmt", "rgba", "-s", "%dx%d" % (painter.W, painter.H), "-r", info["fps_str"], "-i", "pipe:0",
           "-filter_complex", "[0:v][1:v]overlay=0:%d:eof_action=pass:format=auto,format=yuv420p[v]" % y,
           "-map", "[v]", "-map", "0:a?", "-c:v", "h264_videotoolbox", "-b:v", str(rate), "-profile:v", "high",
           "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"] + audio + \
          ["-movflags", "+faststart", tmp]
    log = open(log_path or os.devnull, "ab")
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=log, stderr=log)
    total = int(info["duration"] * info["fps"]) + 2
    si = 0
    try:
        for n in range(total):
            t = (n + 0.5) / info["fps"]
            while si < len(states) and states[si][1] <= t:
                si += 1
            if si < len(states) and states[si][0] <= t:
                proc.stdin.write(frame_bytes(states[si][2], states[si][3]))
            else:
                proc.stdin.write(blank)
            if progress and n % 48 == 0:
                progress(n / float(total))
        proc.stdin.close()
    except BrokenPipeError:
        pass
    code = proc.wait()
    log.close()
    if code != 0 or not os.path.exists(tmp) or os.path.getsize(tmp) < 1000:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise RenderError("The video could not be written (FFmpeg stopped with code %s)." % code)
    check = probe(tmp)
    if abs(check["duration"] - info["duration"]) > 0.5 or (info["has_audio"] and not check["has_audio"]):
        os.remove(tmp)
        raise RenderError("The captioned file did not match the original's length or lost its sound, so it was not kept.")
    os.replace(tmp, out_path)
    return {"w": info["w"], "h": info["h"], "duration": check["duration"], "footage": [top, bottom],
            "hdr": info["hdr"], "pages": len(pages), "lifted": sum(1 for x in lift if x)}
