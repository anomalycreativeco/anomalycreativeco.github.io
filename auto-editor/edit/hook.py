"""hook.py: the look "The Fifth Horseman". Hook text for the opening seconds of a clip.

AUTO EDITOR: the first few seconds are typeset as they are spoken. Each phrase is a small stack: one big word (or two)
with small helper words above and below it in a second face. The big word sits behind the speaker's head and shoulders
(reel_edit hands in a cut-out of the speaker), one accent colour marks the words that matter, every word fades up soft
and sharpens as it is said, and the footage pushes in slowly, punches in on the turn of the line, and whips with a
short blur into the rest of the clip. No boxes, bars or cards: only type and a soft shadow.

A hook in the spec:
  {"pairing": "signature" | "elegant" | "bold" | "clean", "end": seconds, "zoom": true,
   "stacks": [{"words": [["I", 0.10], ["was", 0.31], ...],      each word with the second it is said (output time)
               "big": [0, 1],                                     which of those words are the big line (first, last)
               "accent": true, "turn": false}]}                   accent colour on the big line; punch in on this one
"""
import math, os
from concurrent.futures import ThreadPoolExecutor
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

W, H, FPS = 1080, 1920, 30
FONTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'fonts', 'fifth-horseman')
# big: the key line. above / below: the helper words over and under it. A face is (file, weight or None, capitals?, size as a share of the big line).
# A file may name a face of a system font, "HelveticaNeue.ttc#3", with the free stand-in after a bar: it is used when this Mac has not got the first.
HN = lambda i, w: 'HelveticaNeue.ttc#%d|InterTight-Italic.ttf@%d' % (i, w)
PAIRINGS = {
    'signature': dict(name='Signature', big=(HN(3, 800), None, False), big_turn=(HN(3, 800), None, False),
                      above=(HN(8, 300), None, False, .70), below=(HN(8, 300), None, False, .70),
                      max=136, width=720, align='stagger', glow=False, track=-.055, strack=-.02, fills=('grad', 'sweep', 'solid')),
    'elegant': dict(name='Elegant', big=('PlayfairDisplay.ttf', 400, False), big_turn=('PlayfairDisplay.ttf', 800, True),
                    above=('PlayfairDisplay-Italic.ttf', 700, False, .40), below=('PlayfairDisplay-Italic.ttf', 700, False, .40),
                    max=220, width=800, align='centre', glow=True, track=-.01, strack=0, fills=('solid',)),
    'bold': dict(name='Bold', big=('Montserrat.ttf', 900, True), big_turn=('Montserrat-Italic.ttf', 900, True),
                 above=(HN(8, 300), None, False, .40), below=('PlayfairDisplay-Italic.ttf', 600, False, .52),
                 max=180, width=800, align='stagger', glow=False, track=-.035, strack=0, fills=('solid', 'grad')),
    'clean': dict(name='Clean', big=('Poppins-Bold.ttf', None, True), big_turn=('Poppins-Bold.ttf', None, True),
                  above=('Poppins-Light.ttf', None, False, .36), below=('Poppins-SemiBold.ttf', None, False, .40),
                  max=170, width=780, align='centre', glow=False, track=-.02, strack=0, fills=('solid',)),
}
SYSTEM_FONTS = ('/System/Library/Fonts', '/Library/Fonts', os.path.expanduser('~/Library/Fonts'))
_F = {}


def clamp(p): return max(0.0, min(1.0, p))
def ease(p): return 1 - (1 - clamp(p)) ** 3
def rgb(h, a=255): h = h.lstrip('#'); return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(max(0, min(255, a))))


def font(face, size):
    key = (face[0], face[1], int(size))
    if key in _F: return _F[key]
    f = None
    for opt in face[0].split('|'):
        name, w = (opt.split('@') + [None])[:2]; name, idx = (name.split('#') + [None])[:2]
        path = next((os.path.join(d, name) for d in (FONTS,) + SYSTEM_FONTS if os.path.exists(os.path.join(d, name))), None)
        if not path: continue
        try:
            f = ImageFont.truetype(path, int(size), index=int(idx or 0)); w = int(w) if w else face[1]
            if w:
                try: f.set_variation_by_axes([w] + [a['default'] for a in f.get_variation_axes()[1:]])
                except Exception: pass
            break
        except Exception: f = None
    _F[key] = f or ImageFont.truetype(os.path.join(FONTS, 'InterTight-Italic.ttf'), int(size)); return _F[key]


def shade(h, k):
    """A colour moved toward black (k < 0) or white (k > 0)."""
    r, g, b, _ = rgb(h); t = 255 if k > 0 else 0; k = abs(k); return (int(r + (t - r) * k), int(g + (t - g) * k), int(b + (t - b) * k))


def turned(h, deg):
    """The same colour with its hue turned, for a two-colour sweep."""
    import colorsys
    r, g, b, _ = rgb(h); hh, l, sat = colorsys.rgb_to_hls(r / 255, g / 255, b / 255); r, g, b = colorsys.hls_to_rgb((hh + deg / 360) % 1, min(.78, l + .12), sat); return (int(r * 255), int(g * 255), int(b * 255))


def sprite(text, face, size, color, track=0.0, glow=None, fill='solid', lift=False):
    """One word as a picture: soft shadow, tight tracking, and its fill. fill: solid | grad (the colour running to a deep
    shade at the foot) | sweep (the colour running across into a second hue) | outline (a white line, nothing inside).
    Returns (image, width of the word, pad)."""
    f = font(face, size); adv = [f.getlength(ch) + track * size for ch in text]; w = int(sum(adv) - track * size) + 2; pad = int(size * .5) + 30
    im = Image.new('RGBA', (w + pad * 2, int(size * 1.5) + pad * 2), (0, 0, 0, 0)); ink = Image.new('L', im.size, 0); d = ImageDraw.Draw(ink); x = pad
    for ch, a in zip(text, adv):
        if fill == 'outline': d.text((x, pad + size * 1.12), ch, font=f, fill=0, anchor='ls', stroke_width=max(3, int(size * .035)), stroke_fill=255)
        else: d.text((x, pad + size * 1.12), ch, font=f, fill=255, anchor='ls')
        x += a
    sh = Image.new('RGBA', im.size, (0, 0, 0, 0)); sh.putalpha(ImageChops.offset(ink, 0, max(2, int(size * .025))).filter(ImageFilter.GaussianBlur(max(5, size * .06))).point(lambda v: int(v * .42)))
    im.alpha_composite(sh)
    if glow:
        g = Image.new('RGBA', im.size, rgb(glow)[:3] + (0,)); g.putalpha(ink.filter(ImageFilter.GaussianBlur(size * .16)).point(lambda v: int(min(255, v * .9)))); im.alpha_composite(g)
    c = rgb(color)[:3]; top, bot = pad + size * .32, pad + size * 1.18
    if fill == 'grad':
        col = Image.new('RGB', (1, im.height)); px = col.load(); lo = shade(color, .62 if lift else -.82)      # toward light on a dark picture, toward deep on a bright one
        if lift: c, lo = lo, c
        for y in range(im.height): k = clamp((y - top) / (bot - top)) ** 1.25; px[0, y] = tuple(int(c[i] + (lo[i] - c[i]) * k) for i in range(3))
        t = col.resize(im.size).convert('RGBA')
    elif fill == 'sweep':
        row = Image.new('RGB', (im.width, 1)); px = row.load(); a2, a3 = turned(color, -28), turned(color, 46)
        for xx in range(im.width):
            k = clamp((xx - pad) / max(1, w)); u, v, kk = (c, a2, k * 2) if k < .5 else (a2, a3, k * 2 - 1); px[xx, 0] = tuple(int(u[i] + (v[i] - u[i]) * kk) for i in range(3))
        t = row.resize(im.size).convert('RGBA')
    else:
        t = Image.new('RGBA', im.size, (255, 255, 255, 0) if fill == 'outline' else c + (0,))
    t.putalpha(ink); im.alpha_composite(t)
    return im, w, pad


def lay_out(stack, P, accent, top, nth=0, lift=False, bright=0):
    # bright: 0 an ordinary picture, 1 a bright one (colour runs deep so it holds), 2 near white (the small words go dark too)
    """Where every word of a stack sits. Returns [{'im','x','y','t','behind'}] and the size of the big line."""
    words = stack['words']; b0, b1 = stack.get('big') or [0, 0]; b0 = max(0, min(len(words) - 1, b0)); b1 = max(b0, min(len(words) - 1, b1))
    turn = bool(stack.get('turn')); face = P['big_turn'] if turn else P['big']; up = face[2] or (stack.get('accent') and P is PAIRINGS['clean'])
    show = lambda w, cap: (w.upper() if cap else w).strip()
    bigs = [show(w[0].strip('.,!;:"'), up) for w in words[b0:b1 + 1]]; size = P['max']
    def width(sz, toks, fc, tr):
        f = font(fc, sz); return sum(sum(f.getlength(ch) + tr * sz for ch in t) - tr * sz for t in toks) + f.getlength(' ') * .8 * (len(toks) - 1)
    while size > 84 and width(size, bigs, face, P['track']) > P['width']: size -= 4
    number = all(ch.isdigit() or ch in ',.$%' for ch in ''.join(bigs)) and any(ch.isdigit() for ch in ''.join(bigs))
    fill = 'outline' if number and 'grad' in P['fills'] and not bright else (P['fills'][nth % len(P['fills'])] if stack.get('accent') else 'solid')
    if bright and stack.get('accent'): fill = 'grad'; lift = False
    col = accent if stack.get('accent') and fill != 'outline' else '#FFFFFF'; out = []; bw = width(size, bigs, face, P['track']); x = (W - bw) / 2; left, right = x, x + bw
    yb = top                                                    # top of the big line's box
    for tok, w in zip(bigs, words[b0:b1 + 1]):
        im, ww, pad = sprite(tok, (HN(1, 800), None, False) if fill == 'outline' else face, size, col, P['track'], accent if (P['glow'] and stack.get('accent')) else None, fill, lift)   # a number stands upright
        out.append(dict(im=im, x=x - pad, y=yb - pad, t=w[1], behind=True)); x += ww + font(face, size).getlength(' ') * .8
    for part, toks, sign in (('above', words[:b0], -1), ('below', words[b1 + 1:], 1)):
        if not toks: continue
        fc = P[part]; sz = max(44, min(110, size * fc[3])); texts = [show(w[0], fc[2]) for w in toks]
        while sz > 40 and width(sz, texts, fc, P['strack']) > P['width']: sz -= 3
        tw = width(sz, texts, fc, P['strack'])
        if P['align'] == 'centre': x = (W - tw) / 2
        elif sign < 0: x = left - size * .42 if P['align'] == 'stagger' else left + size * .04      # the helper words step down from upper left ...
        else: x = right - tw + size * .34 if P['align'] == 'stagger' else right - tw - size * .04   # ... to lower right
        x = max(64, min(W - 64 - tw, x)); y = yb + size * .34 - sz * 1.0 if sign < 0 else yb + size * (.98 if P['align'] == 'stagger' else 1.16)
        for tok, w in zip(texts, toks):
            im, ww, pad = sprite(tok, fc, sz, '#1B1B1B' if bright > 1 else '#FFFFFF', P['strack']); out.append(dict(im=im, x=x - pad, y=y - pad, t=w[1], behind=False)); x += ww + font(fc, sz).getlength(' ') * .9
    return out, size


def person(m):
    """From a cut-out mask: (top of the head, centre of the head) in frame pixels, or None when nobody is found."""
    s = m.resize((W // 8, H // 8)); px = s.load(); rows = [sum(1 for x in range(s.width) if px[x, y] > 128) for y in range(s.height)]
    top = next((y for y, n in enumerate(rows) if n >= 4), None)
    if top is None: return None
    band = [x for y in range(top, min(s.height, top + 10)) for x in range(s.width) if px[x, y] > 128]
    foot = max(y for y, n in enumerate(rows) if n >= 4) + 1
    return top * 8, (sum(band) / len(band)) * 8 if band else W / 2, foot * 8


def zoom_at(t, hook):
    """How far the footage is pushed in at second t, and how much it is blurred (the whip at the end of the hook)."""
    if not hook.get('zoom', True): return 1.0, 0.0
    end = hook['end']; z = 1 + .06 * clamp(t / max(end, .1))                     # the slow push
    for s in hook['stacks']:
        if s.get('turn'):
            a = s['words'][0][1]; z += .09 * ease((t - a) / .08) * (1 - ease((t - (s.get('until') or end)) / .3))      # the punch on the turn
    if t > end: z = 1 + (z - 1) * (1 - ease((t - end) / .18))                     # settle back to the plain framing of the rest of the clip
    w = (t - (end - .16)) / .34                                                  # the whip: a short blurred push across the hand-over
    if 0 < w < 1: k = math.sin(math.pi * w); return z + .2 * k, 15 * k
    return z, 0.0


def push(im, z, cx, cy, mode=Image.BILINEAR):
    if abs(z - 1) < .002: return im
    w, h = W / z, H / z; x0 = min(max(0, cx - w / 2), W - w); y0 = min(max(0, cy - h * (cy / H)), H - h)
    return im.resize((W, H), mode, box=(x0, y0, x0 + w, y0 + h))


def render(frames, mattes, hook, brand, outdir):
    """frames: folder of the clip's opening frames (0000.png ...). mattes: the same frames as speaker cut-outs, or None.
    Writes finished frames to outdir and returns how many."""
    os.makedirs(outdir, exist_ok=True); P = PAIRINGS.get(hook.get('pairing'), PAIRINGS['signature']); acc = brand.get('accent') or '#FFFFFF'
    names = sorted(n for n in os.listdir(frames) if n.endswith('.png')); n = len(names); stacks = hook['stacks']; end = hook['end']
    matte = lambda i: Image.open(os.path.join(mattes, names[min(i, n - 1)])).convert('L') if mattes and os.path.exists(os.path.join(mattes, names[min(i, n - 1)])) else None
    placed = []; focus = next((p for p in (person(m) for m in (matte(i) for i in range(0, n, 6)) if m) if p), None) if mattes else None      # the first frame someone is in
    cx, cy = (focus[1], focus[0] + 160) if focus else (W / 2, H * .36)
    # Two places a stack can sit: over the heads (a little behind them) and across the chest. Stacks take turns, and each stays
    # until the next one in its place arrives, so two are on screen at once. On a close shot there is no room above: one place only.
    def seen(s):                                                # the speaker as the frame is pushed in while this stack shows
        tm = (s['words'][0][1] + min(s['until'], s['words'][0][1] + 1.2)) / 2; m = matte(int(tm * FPS)); m = push(m, zoom_at(tm, hook)[0], cx, cy) if m else None
        return tm, (person(m) if m else None)
    for k, s in enumerate(stacks): s['until'] = end
    probe = lay_out(stacks[0], P, acc, 0)[1]; first = seen(stacks[0])[1]; two = bool(first) and first[0] - probe * 1.05 >= 250 and len(stacks) > 1; nth = 0
    for k, s in enumerate(stacks):
        nxt = k + (2 if two else 1); s['until'] = min(end, stacks[nxt]['words'][0][1] - .04) if nxt < len(stacks) else end
    for k, s in enumerate(stacks):
        tm, who = seen(s); b0, b1 = s.get('big') or [0, 0]; ws, size = lay_out(s, P, acc, 0, nth); extra = size * .55 if b0 > 0 else 0
        if not who: top, front = H * .17, True
        elif two and k % 2 == 0: top, front = max(250 + extra, who[0] - size * .92), False       # over the heads, its foot just behind them
        else: top, front = min(H * .58, who[0] + max(size * 1.5, (who[2] - who[0]) * (.30 if two else .36))), True      # across the chest, in front
        fr = Image.open(os.path.join(frames, names[min(n - 1, int(tm * FPS))])).convert('L').crop((240, int(max(0, top + size * .3)), 840, int(min(H, top + size * 1.2)))).resize((8, 2))
        lum = sum(fr.getdata()) / 16; dark = lum < 105; bright = 2 if lum > 205 else (1 if lum > 160 else 0)      # what the big line will sit on
        if bright and not s.get('accent'): s = dict(s, accent=True)                  # white would vanish on a bright picture: give it the colour
        ws = lay_out(s, P, acc, top, nth, dark, bright)[0]; nth += 1 if s.get('accent') else 0
        if front:
            for w in ws: w['behind'] = False
        placed.append(ws)

    def one(i):
        t = i / FPS; z, blur = zoom_at(t, hook); im = push(Image.open(os.path.join(frames, names[i])).convert('RGBA'), z, cx, cy)
        m = matte(i); m = push(m, z, cx, cy) if m else None
        back, front = Image.new('RGBA', (W, H), (0, 0, 0, 0)), Image.new('RGBA', (W, H), (0, 0, 0, 0))
        for s, words in zip(stacks, placed):
            gone = ease((t - s['until']) / .14)
            if t < s['words'][0][1] - .02 or gone >= 1: continue
            for wd in words:
                p = ease((t - wd['t']) / .24)
                if p <= 0: continue
                sp = wd['im']; a = p * (1 - gone); soft = 9 * (1 - p) + 8 * gone; k = 1.07 - .07 * p
                if soft > .5: sp = sp.filter(ImageFilter.GaussianBlur(soft))
                if k > 1.004: sp = sp.resize((int(sp.width * k), int(sp.height * k)), Image.BILINEAR)
                if a < 1: sp = sp.copy(); sp.putalpha(sp.getchannel('A').point(lambda v: int(v * a)))
                x = int(wd['x'] - (sp.width - wd['im'].width) / 2); y = int(wd['y'] - (sp.height - wd['im'].height) / 2 + 12 * (1 - p))
                (back if wd['behind'] and m is not None else front).alpha_composite(sp, (max(0, x), max(0, y)), (max(0, -x), max(0, -y)))
        if m is not None: back.putalpha(ImageChops.multiply(back.getchannel('A'), m.point(lambda v: 255 - v)))
        im.alpha_composite(back); im.alpha_composite(front)
        if blur > .6: im = im.filter(ImageFilter.GaussianBlur(blur))
        im.convert('RGB').save(os.path.join(outdir, names[i]), compress_level=1)
    with ThreadPoolExecutor(4) as ex: list(ex.map(one, range(n)))
    return n
