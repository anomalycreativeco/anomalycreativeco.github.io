"""scenes.py: the special scenes of the looks, for clinical_light.py.

AUTO EDITOR: the 17 everyday graphics live in clinical_light.py. These are the set pieces from Tyler Stienessen's look
sheets that need more than a card: glass vessels that fill (3D Science, Glass Lab), a point cloud turning in a
hologram, a research page with a highlighter, a kinetic word, big type that sits behind the speaker, and the slow
turn and fly-in of the Premium tier. Each painter draws one full frame onto `im` (1080x1920, backdrop already there).
"""
import math, os
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont
import clinical_light as cl

W, H, S = 1080, 1920, 2
LH, LY = 1100, 90                    # the object layer: 1080 x 1100, starting 90 px down, so its centre is cl.FULL_Y
CX, CY = 540, 550                    # centre of that layer
NAVY = ('#020810', '#0D3354')
PROPS = os.environ.get('AUTOEDIT_PROPS') or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'props')
_C = {}


def F(fp, size): return ImageFont.truetype(fp, max(4, int(size)))
def layer(): return Image.new('RGBA', (W * S, LH * S), (0, 0, 0, 0))
def box(x0, y0, x1, y1): return [x0 * S, y0 * S, x1 * S, y1 * S]


def mix(a, b, k):
    a, b = cl.rgb(a), cl.rgb(b); return '#%02X%02X%02X' % tuple(int(a[i] + (b[i] - a[i]) * k) for i in range(3))


def risk(b):
    """The color for a bad or low reading: the client's warning color, else the look's own, else white."""
    return b.get('warning') or ('#FFB547' if cl.THEME.get('key') == '3d-science' else '#FFFFFF')


def tilt(im, deg):
    """Turn a layer about its vertical axis by a few degrees (a keystone, which is what a small turn looks like)."""
    if abs(deg) < .3: return im
    w, h = im.size; k = math.sin(math.radians(deg)); m = w * (1 / max(.2, math.cos(math.radians(deg))) - 1) / 2; v = h * .16 * k
    quad = (-m, -v if k > 0 else 0, -m, h + v if k > 0 else h, w + m, h - v if k < 0 else h, w + m, v if k < 0 else 0)   # NW, SW, SE, NE of the source
    return im.transform((w, h), Image.QUAD, quad, Image.BICUBIC)


def put(im, lay, k=1.0, deg=0.0, blur=0.0, dy=0, a=1.0):
    """Lay an object layer onto the frame: shrink from 2x, scale about its centre, turn, soften, fade."""
    lay = lay.resize((W, LH), Image.LANCZOS)
    if deg: lay = tilt(lay, deg)
    if abs(k - 1) > .004:
        z = lay.resize((max(2, int(W * k)), max(2, int(LH * k))), Image.BILINEAR); lay = Image.new('RGBA', (W, LH), (0, 0, 0, 0))
        src = z.crop((max(0, (z.width - W) // 2), max(0, (z.height - LH) // 2), max(0, (z.width - W) // 2) + min(W, z.width), max(0, (z.height - LH) // 2) + min(LH, z.height)))
        lay.alpha_composite(src, ((W - src.width) // 2, (LH - src.height) // 2))
    if blur > .6: lay = lay.filter(ImageFilter.GaussianBlur(blur))
    if a < 1: lay.putalpha(lay.getchannel('A').point(lambda v: int(v * max(0, a))))
    y = LY + int(dy); top = max(0, -y)
    if top < LH: im.alpha_composite(lay.crop((0, top, W, min(LH, H - y))), (0, max(0, y)))


def arrive(t, dur):
    """Premium: an object flies in from depth, then drifts in a slow turn. Returns (scale, degrees, blur, alpha)."""
    if cl.TIER < 2: p = cl.back(t / .38); return .6 + .4 * p, 0, 0, min(1, t / .12 + .25)
    p = cl.ease(t / .8); return .3 + .7 * p, 42 * (1 - p) + 8 * math.sin((t - .8) * .9) * (p > .98), 18 * (1 - p), min(1, t / .25)


def glass(d, lay, shape, xy, acc, r=0):
    """Clear glass with a bright rim: shape is 'e' (ellipse) or 'r' (rounded box)."""
    def body(dd):
        (dd.ellipse if shape == 'e' else lambda b, **k: dd.rounded_rectangle(b, r * S, **k))(box(*xy), fill=cl.rgb(acc, 30), outline=cl.rgb(acc, 240), width=5 * S)
    cl.over(lay, body)
    x0, y0, x1, y1 = xy
    def rim(dd):
        (dd.ellipse if shape == 'e' else lambda b, **k: dd.rounded_rectangle(b, max(0, r - 6) * S, **k))(box(x0 + 9, y0 + 9, x1 - 9, y1 - 9), outline=(255, 255, 255, 46), width=2 * S)
    cl.over(lay, rim)


def streak(lay, x0, y0, x1, y1):
    if cl.TIER >= 1: cl.over(lay, lambda dd: dd.rounded_rectangle(box(x0, y0, x1, y1), (x1 - x0) / 2 * S, fill=(255, 255, 255, 62)))


def glow(im, x, y, r, col, a=80):
    if cl.TIER >= 1: im.alpha_composite(cl._soft_disc(x, y + LY, r, col, a, r * .5))


def liquid(lay, x0, y0, x1, y1, v, col, t, r=20):
    """Liquid standing in a vessel whose inside is x0..x1, y0..y1, filled to the share v."""
    v = cl.clamp(v); top = y1 - (y1 - y0) * v
    if v <= .005: return
    m = Image.new('L', lay.size, 0); ImageDraw.Draw(m).rounded_rectangle(box(x0, y0, x1, y1), r * S, fill=255)
    fill = Image.new('RGBA', lay.size, (0, 0, 0, 0)); d = ImageDraw.Draw(fill)
    d.rectangle(box(x0, top, x1, y1), fill=cl.rgb(col, 214)); wob = 3 * math.sin(t * 3.1)
    d.ellipse(box(x0, top - 9 + wob, x1, top + 9 - wob), fill=cl.rgb(mix(col, '#FFFFFF', .42), 235))
    if cl.TIER >= 2:                                           # bubbles rising
        for i in range(7):
            bx = x0 + 18 + cl._rand(i + 3) * (x1 - x0 - 36); by = y1 - ((t * (60 + 50 * cl._rand(i)) + 300 * cl._rand(i + 9)) % max(1, (y1 - top))); br = 4 + 5 * cl._rand(i + 5)
            if by > top + 12: d.ellipse(box(bx - br, by - br, bx + br, by + br), outline=(255, 255, 255, 150), width=S)
    fill.putalpha(ImageChops.multiply(fill.getchannel('A'), m)); lay.alpha_composite(fill)


def text(lay, x, y, s, fp, size, col, anchor='mm'): cl.blend_text(lay, (x * S, y * S), s, F(fp, size * S), col, anchor)
def fit(fp, s, size, maxw, lo=24):
    while size > lo and F(fp, size).getlength(s) > maxw: size -= 2
    return size


# ----------------------------------------------------------------------------- glass vessels (3D Science, Glass Lab)
def vial(im, g, t, dur, b, fp):
    """level: a glass vial whose liquid rises or drains to the spoken level and turns to the risk color when it is low."""
    acc = b['accent']; a, z = float(g.get('from', 100)), float(g.get('to', 20))
    v = (z if cl.TIER == 0 else a + (z - a) * cl.ease((t - .4) / 1.3)) / 100; col = risk(b) if v < .35 else cl.TINTS[0]
    k, deg, blur, al = arrive(t, dur); glow(im, CX, CY, 330, col, 70)
    lay = layer(); d = ImageDraw.Draw(lay); x0, x1, y0, y1 = CX - 130, CX + 130, CY - 250, CY + 300
    glass(d, lay, 'r', (CX - 64, y0 - 76, CX + 64, y0 + 30), acc, 16); glass(d, lay, 'r', (x0, y0, x1, y1), acc, 58)
    liquid(lay, x0 + 16, y0 + 16, x1 - 16, y1 - 16, v, col, t, 44)
    cl.over(lay, lambda dd: [dd.line(box(x1 - 62, y0 + 80 + i * 96, x1 - 26, y0 + 80 + i * 96), fill=(255, 255, 255, 110), width=3 * S) for i in range(5)])
    streak(lay, x0 + 30, y0 + 50, x0 + 52, y1 - 90)
    if g.get('show'): text(lay, x1 + 44, y1 - 16 - (y1 - y0 - 32) * v, '%d%%' % round(v * 100), fp, 62, cl.rgb('#FFFFFF', 255 * cl.ease((t - .5) / .3)), 'lm')
    put(im, lay, k, deg, blur, 0, al)


def tubes(im, g, t, dur, b, fp):
    """compare: gauge tubes side by side, each filling to its value in turn."""
    acc = b['accent']; its = g['items'][:3]; n = len(its); top = max(float(i[1]) for i in its) or 1; pops = g.get('pops') or []
    tone = risk(b) if g.get('tone') == 'bad' else acc; k, deg, blur, al = arrive(t, dur); lay = layer(); d = ImageDraw.Draw(lay)
    for i, it in enumerate(its):
        x = CX + (i - (n - 1) / 2) * 290; t0 = pops[i] if i < len(pops) and pops[i] is not None else .3 + i * .5
        p = 1.0 if cl.TIER == 0 else cl.ease((t - t0) / .9); col = tone if i == n - 1 else cl.TINTS[0]; s = cl.back((t - .08 * i) / .38)
        if s <= 0: continue
        w = 78 * (.6 + .4 * s); x0, x1, y0, y1 = x - w, x + w, CY - 250, CY + 250
        glass(d, lay, 'r', (x0, y0, x1, y1), acc, 70); liquid(lay, x0 + 14, y0 + 14, x1 - 14, y1 - 14, float(it[1]) / top * p, col, t + i, 56); streak(lay, x0 + 22, y0 + 60, x0 + 38, y1 - 120)
        vt = ('%g' % it[1]) + g.get('unit', ''); text(lay, x, y0 - 60, vt, fp, fit(fp, vt, 66, 250), cl.rgb('#FFFFFF', 255 * cl.clamp((t - t0 - .2) / .3)))
        text(lay, x, y1 + 62, it[0], fp, fit(fp, it[0], 42, 270), cl.rgb('#FFFFFF', 255 * cl.clamp((t - t0 + .1) / .3)))
    put(im, lay, 1 + .0 * k, deg * .5, blur, 0, al)


def orb(im, g, t, dur, b, fp):
    """stat: a glass orb with the number inside and a gauge arc that draws round it."""
    acc = b['accent']; tone = risk(b) if g.get('tone') == 'bad' else acc; v = float(g['value']); dec = len(str(g['value']).split('.')[1]) if '.' in str(g['value']) else 0
    p = 1.0 if cl.TIER == 0 else cl.ease((t - .25) / 1.0); now = float(g.get('from', 0)) + (v - float(g.get('from', 0))) * p; suf = g.get('suffix', '')
    share = g.get('bar', v if suf.strip() == '%' else 100); k, deg, blur, al = arrive(t, dur); glow(im, CX, CY, 360, tone, 84)
    lay = layer(); d = ImageDraw.Draw(lay); R = 250
    glass(d, lay, 'e', (CX - R, CY - R, CX + R, CY + R), acc)
    cl.over(lay, lambda dd: dd.arc(box(CX - R - 44, CY - R - 44, CX + R + 44, CY + R + 44), 0, 360, fill=(255, 255, 255, 40), width=14 * S))
    if p > 0: d.arc(box(CX - R - 44, CY - R - 44, CX + R + 44, CY + R + 44), -90, -90 + 360 * cl.clamp(float(share) / 100) * p, fill=cl.rgb(tone), width=14 * S)
    streak(lay, CX - 150, CY - 180, CX - 60, CY - 150)
    final = g.get('prefix', '') + cl.number(v, dec) + suf; sz = fit(fp, final, 170, 400, 60)
    text(lay, CX, CY - 24, g.get('prefix', '') + cl.number(now, dec) + suf, fp, sz, cl.rgb('#FFFFFF'))
    words, lines, cur = g.get('label', '').split(), [], ''
    for w in words:
        if cur and F(fp, 40).getlength(cur + ' ' + w) > 340: lines.append(cur); cur = w
        else: cur = (cur + ' ' + w).strip()
    for i, l in enumerate((lines + [cur])[:2]): text(lay, CX, CY + 92 + i * 48, l, fp, fit(fp, l, 40, 350), cl.rgb(cl.MUTE, 255 * cl.ease((t - .3) / .3)))
    if cl.TIER >= 1:                                           # a pulse ring as the number lands
        q = (t - 1.25) / .8
        if 0 < q < 1: cl.over(lay, lambda dd: dd.ellipse(box(CX - R - 50 - 90 * q, CY - R - 50 - 90 * q, CX + R + 50 + 90 * q, CY + R + 50 + 90 * q), outline=cl.rgb(tone, 230 * (1 - q)), width=5 * S))
    put(im, lay, k, deg, blur, 0, al)


# ----------------------------------------------------------------------------- hologram: a point cloud turning in the dark
def cloud(shape):
    """About 1,500 points on a shape, in a box of roughly -1..1, y up. Made once."""
    if shape in _C: return _C[shape]
    r = np.random.default_rng(7); n = 1500
    def sphere(k, rad=1.0):
        i = np.arange(k) + .5; ph = np.arccos(1 - 2 * i / k); th = np.pi * (1 + 5 ** .5) * i
        return np.stack([np.cos(th) * np.sin(ph), np.cos(ph), np.sin(th) * np.sin(ph)], 1) * rad
    if shape == 'heart':
        u = sphere(n); lo, hi = np.zeros(n), np.full(n, 2.0)         # the classic heart surface (z up in its formula): find it along each direction
        for _ in range(28):
            m = (lo + hi) / 2; x, y, z = u[:, 0] * m, u[:, 2] * m, u[:, 1] * m
            f = (x * x + 2.25 * y * y + z * z - 1) ** 3 - x * x * z ** 3 - .1125 * y * y * z ** 3; lo, hi = np.where(f < 0, m, lo), np.where(f < 0, hi, m)
        pts = u * ((lo + hi) / 2)[:, None] * .78
    elif shape == 'brain':
        s = sphere(n // 2); folds = 1 + .09 * np.sin(11 * s[:, 0] + 4 * s[:, 2]) * np.cos(9 * s[:, 1]) + .05 * np.sin(17 * s[:, 2] + 6 * s[:, 1])
        lobe = s * folds[:, None] * np.array([.52, .66, .82]); left = lobe + np.array([-.47, .12, 0]); right = lobe * np.array([-1, 1, 1]) + np.array([.47, .12, 0])
        pts = np.concatenate([left, right, sphere(170, .3) * np.array([1.3, .7, .9]) + np.array([0, -.56, -.42])])
    elif shape == 'dna':
        u = np.linspace(-1, 1, 520); a = u * 7.5; h1 = np.stack([.42 * np.cos(a), u * 1.15, .42 * np.sin(a)], 1); h2 = h1 * np.array([-1, 1, -1])
        rungs = [h1[i] + (h2[i] - h1[i]) * k for i in range(0, 520, 13) for k in np.linspace(.08, .92, 12)]
        pts = np.concatenate([h1, h2, np.array(rungs)])
    elif shape == 'body':
        parts = [((0, .98, 0), (.17, .2, .17), 200), ((0, .42, 0), (.3, .42, .17), 480), ((-.42, .42, 0), (.08, .4, .08), 150), ((.42, .42, 0), (.08, .4, .08), 150),
                 ((-.15, -.5, 0), (.12, .52, .12), 260), ((.15, -.5, 0), (.12, .52, .12), 260)]
        pts = np.concatenate([sphere(k) * np.array(sz) + np.array(c) for c, sz, k in parts]) * np.array([1, .95, 1])
    elif shape == 'cell':
        pts = np.concatenate([sphere(1000, .95), sphere(300, .32) + np.array([.12, .05, 0]), r.normal(0, .3, (200, 3))])
    else:
        pts = sphere(n, .95)
    _C[shape] = pts.astype(np.float32); return _C[shape]


SHAPES = {'brain': 'brain', 'heart': 'heart', 'person': 'body', 'people': 'body', 'dumbbell': 'body', 'pill': 'dna', 'drop': 'cell', 'shield': 'cell', 'doc': 'dna', 'search': 'cell'}


def navy():
    if 'navy' not in _C:
        im = cl._gradient(*NAVY)
        cl.over(im, lambda dd: [dd.line([(0, y), (W, y)], fill=(255, 255, 255, 9), width=1) for y in range(0, H, 6)])      # scanlines
        _C['navy'] = im
    return _C['navy']


def hologram(im, g, t, dur, b, fp):
    """hologram: the thing being talked about as a slowly turning point cloud, with HUD corners and a live counter."""
    acc = b['accent']; pts = cloud(SHAPES.get(g.get('icon'), 'globe')); ang = -.6 + t * .55; ca, sa = math.cos(ang), math.sin(ang)
    x = pts[:, 0] * ca + pts[:, 2] * sa; z = -pts[:, 0] * sa + pts[:, 2] * ca; y = pts[:, 1]; per = 3.2 / (3.2 - z); grow = cl.ease(t / .7)
    sx = CX + x * per * 300 * (.7 + .3 * grow); sy = CY - y * per * 300 * (.7 + .3 * grow); shown = int(len(pts) * cl.clamp(t / .6))
    im.alpha_composite(cl._soft_disc(CX, CY + LY, 420, acc, 70, 220))
    m = Image.new('L', (W, LH), 0); d = ImageDraw.Draw(m)
    for i in np.argsort(z)[:max(1, shown)] if shown < len(pts) else range(len(pts)):
        rr = 1.4 + 1.9 * (z[i] + 1) / 2; d.ellipse([sx[i] - rr, sy[i] - rr, sx[i] + rr, sy[i] + rr], fill=int(90 + 150 * (z[i] + 1) / 2))
    for lum, col, al in ((m.filter(ImageFilter.GaussianBlur(9)), acc, 1.5), (m, mix(acc, '#FFFFFF', .55), 1.0)):       # bloom, then the points
        lay = Image.new('RGBA', (W, LH), cl.rgb(col)[:3] + (0,)); lay.putalpha(lum.point(lambda v: int(min(255, v * al)))); im.alpha_composite(lay, (0, LY))
    d = cl._Lay(im); L = 70 * cl.ease((t - .15) / .4); col = cl.rgb(acc, 220)                                          # HUD corners
    for sxn in (-1, 1):
        for syn in (-1, 1):
            px, py = CX + sxn * 400, cl.FULL_Y + syn * 390
            if L > 2: d.line([(px, py), (px - sxn * L, py)], fill=col, width=5); d.line([(px, py), (px, py - syn * L)], fill=col, width=5)
    if cl.TIER >= 1:
        yy = cl.FULL_Y - 380 + ((t * 260) % 760); d.line([(CX - 380, yy), (CX + 380, yy)], fill=cl.rgb(acc, 70), width=3)   # scan line
    if g.get('value') is not None and g.get('label'):
        v = float(g['value']); now = v * (1 if cl.TIER == 0 else cl.ease((t - .4) / 1.0)); dec = len(str(g['value']).split('.')[1]) if '.' in str(g['value']) else 0
        tag = '%s  %s%s%s' % (g['label'].upper(), g.get('prefix', ''), cl.number(now, dec), g.get('suffix', '')); f = F(fp, fit(fp, tag, 44, 720))
        cl.blend_text(im, (CX, cl.FULL_Y + 330), tag, f, cl.rgb('#FFFFFF', 255 * cl.ease((t - .3) / .3)), 'mm')


# ----------------------------------------------------------------------------- a research page with a highlighter
def page(im, g, t, dur, b, fp):
    """page: a tilted page; the claim the speaker makes is the one real line on it, and the highlighter runs across it."""
    acc = b['accent']; lay = layer(); d = ImageDraw.Draw(lay); x0, x1, y0, y1 = CX - 330, CX + 330, CY - 420, CY + 420; ink = '#1A1A1A'
    d.rounded_rectangle(box(x0, y0, x1, y1), 10 * S, fill=(255, 255, 255, 255))
    text(lay, x0 + 54, y0 + 66, (g.get('kicker') or 'Study').upper(), fp, 30, cl.rgb('#6A665F'), 'lm'); d.line(box(x0 + 54, y0 + 104, x1 - 54, y0 + 104), fill=cl.rgb('#D9D5CD'), width=3 * S)
    words, lines, cur = g.get('text', '').split(), [], ''; fs = 50
    for w in words:
        if cur and F(fp, fs).getlength(cur + ' ' + w) > 540: lines.append(cur); cur = w
        else: cur = (cur + ' ' + w).strip()
    lines = (lines + [cur])[:3]; ky = CY - 30 - (len(lines) - 1) * 34
    for i in range(4): d.rounded_rectangle(box(x0 + 54, y0 + 150 + i * 44, x1 - 54 - (0, 90, 30, 200)[i], y0 + 166 + i * 44), 8 * S, fill=cl.rgb('#E4E1DB'))
    for i in range(4): d.rounded_rectangle(box(x0 + 54, ky + len(lines) * 68 + 40 + i * 44, x1 - 54 - (40, 0, 150, 260)[i], ky + len(lines) * 68 + 56 + i * 44), 8 * S, fill=cl.rgb('#E4E1DB'))
    for i, l in enumerate(lines):
        yy = ky + i * 68; wd = F(fp, fs).getlength(l); q = cl.ease((t - .55 - i * .32) / .34) if cl.TIER else 1
        if q > 0: cl.over(lay, lambda dd: dd.rectangle(box(x0 + 46, yy - 30, x0 + 46 + (wd + 16) * q, yy + 30), fill=cl.rgb(acc, 96)))
        text(lay, x0 + 54, yy, l, fp, fs, cl.rgb(ink), 'lm')
    if cl.TIER >= 2:                                           # a lit edge
        e = Image.new('RGBA', lay.size, (0, 0, 0, 0)); ImageDraw.Draw(e).rounded_rectangle(box(x0 - 3, y0 - 3, x1 + 3, y1 + 3), 12 * S, outline=cl.rgb(acc, 255), width=8 * S)
        e = e.filter(ImageFilter.GaussianBlur(14)); e.alpha_composite(lay); lay = e
    sh = Image.new('RGBA', (W, LH), (0, 0, 0, 0)); ImageDraw.Draw(sh).rounded_rectangle([x0 + 20, y0 + 50, x1 + 30, y1 + 46], 18, fill=(0, 0, 0, 86))
    p = cl.back(t / .45, 1.1); deg = -13 + 5 * cl.ease(t / max(dur, .1)) if cl.TIER else -9; k = .82 + .18 * p
    im.alpha_composite(tilt(sh.filter(ImageFilter.GaussianBlur(22)), deg), (0, LY + int((1 - cl.clamp(p)) * 90)))
    put(im, lay.rotate(-2.5, Image.BICUBIC), k, deg, 0, (1 - cl.clamp(p)) * 90, min(1, t / .15))


# ----------------------------------------------------------------------------- kinetic type and type behind the speaker
def kinetic(im, g, t, dur, b, fp, col):
    """word, full screen: one huge word streaks in, hits with a colour split, then pushes in slowly."""
    s = g['text'].upper(); words = s.split(); lines = [s] if len(words) < 2 or F(fp, 150).getlength(s) <= 940 else [' '.join(words[:(len(words) + 1) // 2]), ' '.join(words[(len(words) + 1) // 2:])]
    size = min(fit(fp, l, 300, 960, 70) for l in lines); f = F(fp, size); p = cl.ease(t / .26); acc = b['accent']
    lay = Image.new('RGBA', (W, LH), (0, 0, 0, 0))
    for i, l in enumerate(lines): cl.blend_text(lay, (CX, CY + (i - (len(lines) - 1) / 2) * size * 1.02), l, f, cl.rgb(col), 'mm')
    if p < 1:                                                  # smeared along its path while it moves
        k = int(2 + 22 * (1 - p)); lay = lay.resize((max(2, W // k), LH), Image.BILINEAR).resize((W, LH), Image.BILINEAR)
    def lines_(dd):
        for i in range(16):
            y = LY + 120 + cl._rand(i) * 860; x = (W + 400) * (1 - ((t * (2.2 + cl._rand(i + 5)) + cl._rand(i + 9)) % 1)) - 200; ln = 120 + 260 * cl._rand(i + 2)
            dd.line([(x, y), (x + ln, y)], fill=cl.rgb(col, int(70 * (1 - cl.clamp((t - .5) / .5)))), width=3)
    if t < 1.0: cl.over(im, lines_)
    off = int((1 - p) * 900); k = 1 + .04 * cl.clamp(t / max(dur, .1))
    if .26 <= t < .40:                                         # the hit: a colour split for a few frames
        for dx, c in ((-12, (255, 60, 60)), (12, (60, 220, 255))):
            g2 = Image.new('RGBA', (W, LH), c + (0,)); g2.putalpha(lay.getchannel('A').point(lambda v: int(v * .55))); im.alpha_composite(g2, (max(0, dx), LY) if dx > 0 else (0, LY), (0, 0) if dx > 0 else (-dx, 0))
    put(im, _shift(lay, off), k)
    u = cl.ease((t - .4) / .35)
    if u > .02: ImageDraw.Draw(im).rounded_rectangle([CX - 160 * u, cl.FULL_Y + len(lines) * size * .56 + 30, CX + 160 * u, cl.FULL_Y + len(lines) * size * .56 + 46], 8, fill=cl.rgb(acc if col != cl.on(acc) or cl.THEME.get('bg') != 'field' else '#FFFFFF'))


def _shift(lay, dx):
    if dx <= 0: return lay.resize((W * S, LH * S), Image.BILINEAR)
    out = Image.new('RGBA', lay.size, (0, 0, 0, 0)); out.alpha_composite(lay.crop((0, 0, max(1, W - dx), LH)), (min(W - 1, dx), 0)); return out.resize((W * S, LH * S), Image.BILINEAR)


def behind(g, t, dur, b, fp):
    """behind: the one word the line hinges on, huge, with an accent glow. reel_edit cuts the speaker out of it,
    so it reads as sitting behind their head and shoulders. Returns a full transparent frame."""
    s = g['text'].upper(); size = fit(fp, s, 420, 950, 90); f = F(fp, size); acc = b['accent']; out = cl.ease((t - (dur - .3)) / .28)
    lay = Image.new('RGBA', (W, H), (0, 0, 0, 0)); x = CX - f.getlength(s) / 2; top = 610 + size * .5
    for i, ch in enumerate(s):
        p = cl.ease((t - i * .035) / .34)
        if p > 0: cl.blend_text(lay, (x, top + (1 - p) * 120 - out * 140), ch, f, (255, 255, 255, int(255 * p * (1 - out))), 'lm')
        x += f.getlength(ch)
    b0 = 18 * (1 - cl.ease(t / .4)) + 16 * out
    if b0 > .6: lay = lay.filter(ImageFilter.GaussianBlur(b0))
    gl = Image.new('RGBA', (W, H), cl.rgb(acc)[:3] + (0,)); gl.putalpha(lay.getchannel('A').filter(ImageFilter.GaussianBlur(26)).point(lambda v: int(min(255, v * 1.5))))
    gl.alpha_composite(lay); k = 1 + .04 * cl.clamp(t / max(dur, .1))
    if k > 1.002:
        z = gl.resize((int(W * k), int(H * k)), Image.BILINEAR); gl = z.crop(((z.width - W) // 2, int((z.height - H) * .36), (z.width - W) // 2 + W, int((z.height - H) * .36) + H))
    return gl


# ----------------------------------------------------------------------------- desk props (Explainer)
def prop(name):
    """A photo cut-out for the Explainer desk, if the studio has one for this icon: props/<name>.png, on a clear background."""
    key = ('prop', name)
    if key not in _C:
        p = os.path.join(PROPS, '%s.png' % name); _C[key] = Image.open(p).convert('RGBA') if name and os.path.exists(p) else None
    return _C[key]


def desk(im, g, t, dur, b, fp):
    """hero on paper, when there is a prop photo: the object drops onto the desk with a soft shadow."""
    ph = prop(g.get('icon')); k = min(620 / ph.width, 620 / ph.height); ph = ph.resize((int(ph.width * k), int(ph.height * k)), Image.LANCZOS)
    p = cl.back(t / .42, 1.3); rot = -6 + 4 * cl.clamp(p); ph = ph.rotate(rot, Image.BICUBIC, expand=True); y = cl.FULL_Y - ph.height // 2 - int((1 - cl.clamp(p)) * 260)
    sh = Image.new('RGBA', ph.size, (0, 0, 0, 0)); sh.putalpha(ph.getchannel('A').point(lambda v: int(v * .34))); sh = sh.filter(ImageFilter.GaussianBlur(20))
    im.alpha_composite(sh, (CX - ph.width // 2 + 18, max(0, cl.FULL_Y - ph.height // 2 + 30))); a = min(1, t / .12)
    if a < 1: ph.putalpha(ph.getchannel('A').point(lambda v: int(v * a)))
    im.alpha_composite(ph, (CX - ph.width // 2, max(0, y)))


def marker(im, cx, cy, w, h, col, p):
    """A hand-drawn marker ellipse that draws itself round a word."""
    if p <= 0: return
    pts = []
    for i in range(int(96 * cl.clamp(p)) + 1):
        a = -2.3 + i / 96 * 6.7; r = 1 + .035 * math.sin(a * 3.1) + .02 * i / 96; pts.append((cx + math.cos(a) * w / 2 * r, cy + math.sin(a) * h / 2 * r + 4 * math.sin(a * 2)))
    if len(pts) > 1: ImageDraw.Draw(im).line(pts, fill=cl.rgb(col), width=8, joint='curve')


# ----------------------------------------------------------------------------- which scene, if any, draws this graphic
def pick(g):
    """The painter for a full-screen graphic in the current look, or None for the everyday drawing."""
    ty = g['type']
    if ty == 'hologram': return hologram
    if ty == 'page': return page
    if cl.glassy():
        if ty == 'level': return vial
        if ty == 'compare': return tubes
        if ty == 'stat': return orb
    if ty == 'hero' and cl.THEME.get('mat') == 'paper' and prop(g.get('icon')): return desk
    return None


def dark(g): return g['type'] == 'hologram'
