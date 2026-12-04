"""Slide rendering: two panels stacked on a 1080x1350 slide, one transcript line on each.

Adapted from the split-carousel tool (carousel.py). Everything a client decides lives in
`look` (see DEFAULT_LOOK); everything a carousel decides lives in its slides.
"""
import os
import numpy as np
import cv2
from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1080, 1350

FONTS = {
    "Avenir Next Demi Bold": ("/System/Library/Fonts/Avenir Next.ttc", 2),
    "Avenir Next Bold": ("/System/Library/Fonts/Avenir Next.ttc", 0),
    "Helvetica Neue Bold": ("/System/Library/Fonts/HelveticaNeue.ttc", 1),
    "Futura Medium": ("/System/Library/Fonts/Supplemental/Futura.ttc", 0),
    "Georgia Bold": ("/System/Library/Fonts/Supplemental/Georgia Bold.ttf", 0),
    "Times New Roman Bold": ("/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf", 0),
    "Didot Bold": ("/System/Library/Fonts/Supplemental/Didot.ttc", 2),
}

DEFAULT_LOOK = {
    "text": "#F7C531",            # colour of the quote
    "highlight": {"mode": "none", "color": "#F7C531"},   # box | color | none, for {braced} words
    "font": "Avenir Next Demi Bold",
    "size": 52,
    "lines": 2,
    "divider": False,
    "cta": "Follow for more",     # small line on the last slide; "" turns it off
}


def available_fonts():
    return [k for k, (p, _) in FONTS.items() if os.path.exists(p)]


def merged_look(look):
    out = dict(DEFAULT_LOOK)
    out.update({k: v for k, v in (look or {}).items() if v is not None})
    hl = dict(DEFAULT_LOOK["highlight"])
    hl.update((look or {}).get("highlight") or {})
    out["highlight"] = hl
    return out


def _font(look, size):
    path, index = FONTS.get(look.get("font"), FONTS["Avenir Next Demi Bold"])
    if not os.path.exists(path):
        path, index = FONTS["Avenir Next Demi Bold"]
    return ImageFont.truetype(path, size, index=index)


def panel_height(look):
    return (H - (6 if look.get("divider") else 0)) // 2


# ---------------------------------------------------------------- crops
def crop_panel(frame, face, zoom, ph):
    """Crop a video frame to the panel shape, centred on the face (face sits above the caption)."""
    fh, fw = frame.shape[:2]
    aspect = W / ph
    cw, ch = fw, int(fw / aspect)
    if ch > fh:
        ch, cw = fh, int(fh * aspect)
    if face and zoom and zoom > 1:
        cw, ch = int(cw / zoom), int(ch / zoom)
    if face:
        cx, cy = face[0] + face[2] / 2, face[1] + face[3] / 2
    else:
        cx, cy = fw / 2, fh * 0.4
    x0 = int(np.clip(cx - cw / 2, 0, fw - cw))
    y0 = int(np.clip(cy - ch * 0.38, 0, fh - ch))
    crop = cv2.resize(frame[y0:y0 + ch, x0:x0 + cw], (W, ph), interpolation=cv2.INTER_AREA)
    return Image.fromarray(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB))


def image_panel(path, focus, zoom, ph):
    im = Image.open(path).convert("RGB")
    w, h = im.size
    aspect = W / ph
    cw, ch = w, int(w / aspect)
    if ch > h:
        ch, cw = h, int(h * aspect)
    cw, ch = int(cw / (zoom or 1)), int(ch / (zoom or 1))
    fx, fy = focus or (0.5, 0.5)
    x0 = int(np.clip(fx * w - cw / 2, 0, w - cw))
    y0 = int(np.clip(fy * h - ch / 2, 0, h - ch))
    return im.crop((x0, y0, x0 + cw, y0 + ch)).resize((W, ph), Image.LANCZOS)


# ---------------------------------------------------------------- text
def _wrap(draw, text, font, max_w):
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if draw.textlength(t, font=font) <= max_w or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


def _balance(draw, text, font, max_w):
    lines = _wrap(draw, text, font, max_w)
    if len(lines) < 2:
        return lines
    lo, hi = max_w * 0.5, max_w
    for _ in range(12):
        mid = (lo + hi) / 2
        if len(_wrap(draw, text, font, mid)) == len(lines):
            hi = mid
        else:
            lo = mid
    return _wrap(draw, text, font, hi + 1)


def split_highlight(text):
    """'The {best of the best} are' -> [('The',False),('best',True),...]."""
    out, on = [], False
    for w in text.split():
        if w.startswith("{"):
            on = True
        end = w.endswith("}") or w.rstrip(".,!?;:\"'").endswith("}")
        out.append((w.replace("{", "").replace("}", ""), on))
        if end:
            on = False
    return out


def fit_text(text, look):
    """(font_size, lines) the renderer will use, so checks can tell if a line won't fit."""
    words = " ".join(w for w, _ in split_highlight(text))
    d = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    size = look["size"]
    for size in range(look["size"], 31, -2):
        lines = _balance(d, words, _font(look, size), W - 120)
        if len(lines) <= look["lines"]:
            return size, lines
    return size, lines


def _hex(c):
    c = (c or "#FFFFFF").lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def draw_caption(panel_img, text, look, footer=None):
    ph = panel_img.size[1]
    words = split_highlight(text)
    plain = " ".join(w for w, _ in words)
    flags = [f for _, f in words]
    img = panel_img.convert("RGBA")
    size, lines = fit_text(text, look)
    font = _font(look, size)
    lh = int(size * 1.12)
    block_h = lh * len(lines)
    foot_font = _font(look, 30)
    foot_h = 52 if footer else 0
    y0 = ph - 44 - foot_h - block_h

    # tall eased fade behind the text, a little noise against banding
    top = max(0, y0 - 340)
    t = np.clip((np.arange(ph, dtype=np.float32) - top) / max(1, ph - top), 0, 1)
    ramp = 200 * t * t * (3 - 2 * t)
    a = np.repeat(ramp[:, None], W, axis=1) + np.random.uniform(-1.2, 1.2, (ph, W))
    fade = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8), "L")
    img = Image.composite(Image.new("RGBA", (W, ph), (0, 0, 0, 255)), img, fade)

    shadow = Image.new("RGBA", (W, ph), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    for i, ln in enumerate(lines):
        tw = sd.textlength(ln, font=font)
        sd.text(((W - tw) / 2 + 2, y0 + i * lh + 4), ln, font=font, fill=(0, 0, 0, 230))
    if footer:
        fw = sd.textlength(footer, font=foot_font)
        sd.text(((W - fw) / 2 + 1, ph - 44 - 30 + 3), footer, font=foot_font, fill=(0, 0, 0, 230))
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(5)))

    d = ImageDraw.Draw(img)
    space = d.textlength(" ", font=font)
    text_col = _hex(look["text"])
    hl = look["highlight"]
    mode, hl_col = hl.get("mode", "none"), _hex(hl.get("color"))
    if mode == "box":
        wi = 0
        for i, ln in enumerate(lines):
            x = (W - d.textlength(ln, font=font)) / 2
            run = None
            toks = ln.split()
            for k, w in enumerate(toks):
                ww = d.textlength(w, font=font)
                on = wi < len(flags) and flags[wi]
                if on:
                    run = [run[0] if run else x, x + ww]
                if run and (not (wi + 1 < len(flags) and flags[wi + 1]) or k == len(toks) - 1):
                    pad = int(size * 0.18)
                    y = y0 + i * lh
                    asc, desc = font.getmetrics()
                    d.rounded_rectangle([run[0] - pad, y + int(size * 0.12) - pad // 2,
                                         run[1] + pad, y + asc + int(desc * 0.6) + pad // 2],
                                        radius=int(size * 0.14), fill=hl_col)
                    run = None
                x += ww + space
                wi += 1
    wi = 0
    for i, ln in enumerate(lines):
        x = (W - d.textlength(ln, font=font)) / 2
        for w in ln.split():
            on = wi < len(flags) and flags[wi]
            if on and mode == "box":
                d.text((x, y0 + i * lh), w, font=font, fill=(17, 17, 17))
            else:
                col = hl_col if (on and mode == "color") else text_col
                d.text((x, y0 + i * lh), w, font=font, fill=col, stroke_width=1, stroke_fill=(0, 0, 0))
            x += d.textlength(w, font=font) + space
            wi += 1
    if footer:
        fw = d.textlength(footer, font=foot_font)
        d.text(((W - fw) / 2, ph - 44 - 30), footer, font=foot_font, fill=(255, 255, 255, 235))
    return img.convert("RGB")


def compose_slide(panels, look, last=False):
    """panels: [top, bottom], each {"image": PIL panel (W x ph), "text": str}. Returns a PIL slide."""
    ph = panel_height(look)
    div = 6 if look.get("divider") else 0
    canvas = Image.new("RGB", (W, H), _hex(look["text"]))
    cta = look.get("cta") or None
    for k, p in enumerate(panels):
        foot = cta if (last and k == 1) else None
        canvas.paste(draw_caption(p["image"], p["text"], look, foot), (0, 0 if k == 0 else ph + div))
    return canvas


def contact_sheet(slides, cols=5):
    thumbs = [s.resize((W // 3, H // 3)) for s in slides]
    cols = max(1, min(cols, len(thumbs)))
    rows = (len(thumbs) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (W // 3) + (cols + 1) * 12, rows * (H // 3) + (rows + 1) * 12), (20, 20, 20))
    for i, t in enumerate(thumbs):
        sheet.paste(t, (12 + (i % cols) * (W // 3 + 12), 12 + (i // cols) * (H // 3 + 12)))
    return sheet
