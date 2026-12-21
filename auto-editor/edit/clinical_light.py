"""clinical_light.py: the Clinical Light · Basic graphics for reel_edit.py.

Every graphic can be shown three ways ("mode" in the spec):
  over   a flat paper card (or bare pills) riding on the speaker footage, below the captions   <- the default, use it most
  panel  a paper panel slides up over the bottom third; the speaker keeps talking above it
  full   a full-screen paper cut-away (use one or two per edit, for the biggest ideas)

Flat shapes only: pop, slide, wipe, count, fill. No shadows, gradients, particles or camera moves (those are higher tiers).
"""
import math, os
from PIL import Image, ImageChops, ImageDraw, ImageFont

W, H, FPS = 1080, 1920, 30
PAPER, INK, MUTE, LINE, TINTS = '#F5F7FB', '#14213D', '#5C6B89', '#DCE3F0', ['#2EC4B6', '#FFB703']
CW, SS = 900, 2                      # element canvas width, supersampling
# AUTO EDITOR: Anomaly's Instagram Reel safe zones (Daniel's reference, Dec 21 2026), on a 1080x1920 frame.
# Text stays inside SAFE, except on a full-screen cut-away, which runs at full scale. The caption band belongs to the captions, so graphics sit just above it,
# below the speaker's eyeline, and a title line that goes with a panel or cut-away sits just below it.
SAFE_X, SAFE_Y = (141, 919), (297, 1616)
CAP_BAND = (1290, 1465)              # 67 to 76 percent down
SAFE_W = SAFE_X[1] - SAFE_X[0]
FIT = SAFE_W / CW                    # scale that brings a full-width element inside the safe sides
LOW_BOTTOM, TOP_Y = CAP_BAND[0] - 24, SAFE_Y[0]      # bottom edge of a card above the captions / top edge of a card above the head
UNDER_Y = (CAP_BAND[1] + SAFE_Y[1]) // 2              # a title line under the captions

# type: (canvas height, default mode, which value of an item is the word it pops on)
TYPES = {'stat': (330, 'over', None), 'list': (400, 'over', 1), 'chips': (340, 'over', 2), 'strike': (330, 'over', None),
         'name': (170, 'over', None), 'meter': (250, 'over', None), 'people': (340, 'over', None), 'timeline': (290, 'over', 1),
         'word': (230, 'over', None), 'compare': (360, 'over', 2), 'trend': (340, 'over', None), 'note': (220, 'over', None),
         'hero': (440, 'full', None), 'count': (380, 'full', 2), 'level': (440, 'full', None), 'versus': (380, 'full', None),
         'photo': (440, 'full', None)}
BARE = {'chips', 'strike', 'name', 'word', 'note', 'hero', 'count', 'versus'}      # no card behind these when they ride on footage


def height(g):
    if g['type'] == 'list': return 146 + 96 * len(g['items'][:3])
    if g['type'] == 'stat' and 'bar' not in g and g.get('suffix', '').strip() != '%': return 260      # no bar under the number
    return TYPES[g['type']][0]


def mode_of(g):
    return g.get('mode') or TYPES[g['type']][1]


def rgb(h, a=255):
    h = h.lstrip('#'); return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(max(0, min(255, a))))


def on(color):
    """Readable text color on a flat fill."""
    r, g, b, _ = rgb(color)
    return INK if (0.299 * r + 0.587 * g + 0.114 * b) > 165 else '#FFFFFF'


def clamp(p): return max(0.0, min(1.0, p))
def ease(p): return 1 - (1 - clamp(p)) ** 3
def back(p, s=1.5):
    p = clamp(p); return 0.0 if p <= 0 else 1 + (s + 1) * (p - 1) ** 3 + s * (p - 1) ** 2


# ----------------------------------------------------------------------------- icons: line drawings on a 24-unit grid centred on 0,0
# l = line through points, p = filled polygon, c = circle outline, d = dot, r = rounded box outline, a = arc (cx, cy, r, from, to)
ICONS = {
    'moon': [('moon',)], 'heart': [('heart',)],
    'bolt': [('p', [(1, -10), (-7, 2), (-1, 2), (-2, 10), (7, -3), (1, -3)])],
    'check': [('l', [(-8, 0), (-2, 6), (8, -6)])], 'cross': [('l', [(-6, -6), (6, 6)]), ('l', [(6, -6), (-6, 6)])],
    'plus': [('l', [(0, -8), (0, 8)]), ('l', [(-8, 0), (8, 0)])],
    'dumbbell': [('l', [(-5, 0), (5, 0)]), ('l', [(-6, -6), (-6, 6)]), ('l', [(6, -6), (6, 6)]), ('l', [(-10, -3), (-10, 3)]), ('l', [(10, -3), (10, 3)])],
    'clock': [('c', 0, 0, 9), ('l', [(0, -5), (0, 0), (4, 2)])],
    'drop': [('a', 0, 3, 6.5, -25, 205), ('l', [(-5.9, .3), (0, -9), (5.9, .3)])],
    'sun': [('c', 0, 0, 4)] + [('l', [(7.2 * math.cos(i * math.pi / 4), 7.2 * math.sin(i * math.pi / 4)), (10 * math.cos(i * math.pi / 4), 10 * math.sin(i * math.pi / 4))]) for i in range(8)],
    'person': [('c', 0, -5, 4), ('a', 0, 10, 8, 180, 360)],
    'people': [('c', -4, -4, 3.4), ('a', -4, 9, 6.5, 180, 360), ('a', 5, -4, 3.4, -100, 100), ('a', 4.5, 9, 6.5, 285, 360)],
    'brain': [('a', -3.5, -4.5, 4, 90, 330), ('a', -5, 2.5, 4.5, 60, 270), ('a', 3.5, -4.5, 4, 210, 450), ('a', 5, 2.5, 4.5, 270, 480), ('l', [(0, -7), (0, 9)]), ('l', [(-2.8, 6.4), (0, 9), (2.8, 6.4)])],
    'doc': [('l', [(-6, -9), (3, -9), (7, -5), (7, 9), (-6, 9), (-6, -9)]), ('l', [(-2.5, -1), (3.5, -1)]), ('l', [(-2.5, 4), (3.5, 4)])],
    'chart': [('l', [(-9, 9), (9, 9)]), ('l', [(-5, 5), (-5, 0)]), ('l', [(0, 5), (0, -4)]), ('l', [(5, 5), (5, -8)])],
    'up': [('l', [(0, 8), (0, -8)]), ('l', [(-6, -2), (0, -8), (6, -2)])], 'down': [('l', [(0, -8), (0, 8)]), ('l', [(-6, 2), (0, 8), (6, 2)])],
    'lock': [('r', -7, -1, 7, 9, 2), ('a', 0, -2, 4.5, 180, 360)], 'warn': [('l', [(0, -8), (9, 8), (-9, 8), (0, -8)]), ('l', [(0, -2), (0, 2)]), ('d', 0, 5, 1.1)],
    'question': [('a', 0, -4, 4.6, 180, 395), ('l', [(3.6, -1.2), (0, 1.2), (0, 3)]), ('d', 0, 7.5, 1.3)],
    'money': [('c', 0, 0, 9), ('a', 0, -2, 2.8, 100, 330), ('a', 0, 2.6, 2.8, 280, 510), ('l', [(0, -6.6), (0, 7)])],
    'building': [('r', -7, -9, 7, 9, 1.5), ('d', -3, -4, 1.1), ('d', 3, -4, 1.1), ('d', -3, 1, 1.1), ('d', 3, 1, 1.1), ('l', [(0, 9), (0, 5.5)])],
    'pill': [('l', [(-6.5, 1.5), (1.5, -6.5)]), ('a', 4, -4, 3.6, 225, 405), ('l', [(6.5, -1.5), (-1.5, 6.5)]), ('a', -4, 4, 3.6, 45, 225), ('l', [(-2.5, -2.5), (2.5, 2.5)])],
    'calendar': [('r', -8, -7, 8, 9, 2), ('l', [(-8, -2), (8, -2)]), ('l', [(-4, -10), (-4, -6)]), ('l', [(4, -10), (4, -6)])],
    'search': [('c', -2, -2, 6), ('l', [(2.5, 2.5), (8, 8)])], 'chat': [('r', -9, -8, 9, 5, 3), ('l', [(-4, 5), (-4, 9.5), (1, 5)])],
    'fire': [('a', 0, 3.5, 6.3, -10, 190), ('l', [(-6.2, 2.4), (-4.2, -2.5), (-2, -.5), (.5, -9.5), (6.2, 2.4)])],
    'target': [('c', 0, 0, 9), ('c', 0, 0, 4.6), ('d', 0, 0, 1.4)], 'phone': [('r', -5.5, -10, 5.5, 10, 2), ('d', 0, 6.6, 1)],
    'food': [('a', 0, 2, 7.5, -60, 240), ('l', [(-3.6, -4.6), (0, -3.2), (3.6, -4.6)]), ('l', [(0, -3.4), (1.8, -9)])],
    'shield': [('l', [(0, -10), (8, -7), (8, 0), (5, 6), (0, 10), (-5, 6), (-8, 0), (-8, -7), (0, -10)]), ('l', [(-3.4, 0), (-1, 2.6), (3.8, -2.8)])],
    'sad': [('c', 0, 0, 9), ('d', -3.2, -2.5, 1.2), ('d', 3.2, -2.5, 1.2), ('a', 0, 6.4, 4, 215, 325)],
    'smile': [('c', 0, 0, 9), ('d', -3.2, -2.5, 1.2), ('d', 3.2, -2.5, 1.2), ('a', 0, .6, 4.4, 30, 150)],
}


def icon(d, name, cx, cy, size, col, bg=None, sw=None):
    """Draws an icon about `size` px across on ImageDraw d (already in canvas pixels)."""
    k = size / 24; w = max(2, sw or size * .09); o = lambda p: (cx + p[0] * k, cy + p[1] * k)
    def dot(p, r): d.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=col)
    def path(pts):
        d.line(pts, fill=col, width=int(round(w)), joint='curve')
        for p in (pts[0], pts[-1]): dot(p, w / 2 - .4)
    if name not in ICONS: name = 'plus'
    for s in ICONS[name]:
        if s[0] == 'l': path([o(p) for p in s[1]])
        elif s[0] == 'p': d.polygon([o(p) for p in s[1]], fill=col)
        elif s[0] == 'd': dot(o(s[1:3]), s[3] * k)
        elif s[0] == 'r': a, b = o(s[1:3]), o(s[3:5]); d.rounded_rectangle([*a, *b], s[5] * k, outline=col, width=int(round(w)))
        elif s[0] in 'ca':
            x, y, r = s[1:4]; a0, a1 = (0, 360) if s[0] == 'c' else s[4:6]; n = max(8, int((a1 - a0) / 5))
            path([o((x + r * math.cos(math.radians(a0 + (a1 - a0) * i / n)), y + r * math.sin(math.radians(a0 + (a1 - a0) * i / n)))) for i in range(n + 1)])
        elif s[0] == 'heart':
            pts = [(.56 * 16 * math.sin(t) ** 3, -.56 * (13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t)) - .6) for t in [i * math.pi / 40 for i in range(81)]]
            path([o(p) for p in pts])
        elif s[0] == 'moon':
            pts = [(9 * math.cos(math.radians(a)), 9 * math.sin(math.radians(a))) for a in range(10, 261, 5)]
            b0, b1 = pts[-1], pts[0]; cxm, cym, rr = 3.6, -3.6, math.hypot(b0[0] - 3.6, b0[1] + 3.6)
            a0, a1 = math.degrees(math.atan2(b0[1] - cym, b0[0] - cxm)), math.degrees(math.atan2(b1[1] - cym, b1[0] - cxm))
            while a1 > a0: a1 -= 360
            pts += [(cxm + rr * math.cos(math.radians(a0 + (a1 - a0) * i / 24)), cym + rr * math.sin(math.radians(a0 + (a1 - a0) * i / 24))) for i in range(25)]
            path([o(p) for p in pts])


def blend_text(im, xy, s, f, col, anchor):
    """Text that fades properly: Pillow would punch a see-through hole when the color has alpha."""
    d = ImageDraw.Draw(im)
    if not s or col[3] <= 0: return
    if col[3] >= 255: d.text(xy, s, font=f, fill=col, anchor=anchor); return
    x0, y0, x1, y1 = d.textbbox(xy, s, font=f, anchor=anchor); x0, y0 = max(0, int(x0) - 2), max(0, int(y0) - 2); x1, y1 = min(im.width, int(x1) + 3), min(im.height, int(y1) + 3)
    if x1 <= x0 or y1 <= y0: return
    lay = Image.new('RGBA', (x1 - x0, y1 - y0), col[:3] + (0,)); ImageDraw.Draw(lay).text((xy[0] - x0, xy[1] - y0), s, font=f, fill=col, anchor=anchor)
    im.alpha_composite(lay, (x0, y0))


# ----------------------------------------------------------------------------- canvas: draws in 1x units, stores SS x
class Canvas:
    def __init__(self, h, font_path):
        self.h, self.fp, self.im = h, font_path, Image.new('RGBA', (CW * SS, h * SS), (0, 0, 0, 0)); self.d = ImageDraw.Draw(self.im)

    def font(self, size): return ImageFont.truetype(self.fp, max(4, int(size * SS)))
    def width(self, s, size): return self.font(size).getlength(s) / SS

    def fit(self, s, size, maxw, lo=26):
        while size > lo and self.width(s, size) > maxw: size -= 2
        return size

    def box(self, x0, y0, x1, y1, r, fill):
        if x1 - x0 >= 1 and y1 - y0 >= 1:
            self.d.rounded_rectangle([x0 * SS, y0 * SS, x1 * SS, y1 * SS], min(r, (x1 - x0) / 2, (y1 - y0) / 2) * SS, fill=fill)

    def text(self, x, y, s, size, col, anchor='lm'): blend_text(self.im, (x * SS, y * SS), s, self.font(size), col, anchor)

    def line(self, pts, col, w):
        p = [(x * SS, y * SS) for x, y in pts]; self.d.line(p, fill=col, width=int(w * SS), joint='curve')
        for x, y in (p[0], p[-1]): r = w * SS / 2 - .5; self.d.ellipse([x - r, y - r, x + r, y + r], fill=col)

    def disc(self, cx, cy, size, fill, ic, p=1.0):
        s = size * (.5 + .5 * back(p)) if p < 1 else size
        if p <= 0: return
        self.d.ellipse([(cx - s / 2) * SS, (cy - s / 2) * SS, (cx + s / 2) * SS, (cy + s / 2) * SS], fill=rgb(fill))
        icon(self.d, ic, cx * SS, cy * SS, s * .58 * SS, rgb(on(fill)))

    def pill(self, x, cy, s, size, fill, p=1.0, ic=None, ic_fill=None):
        """A flat pill that wipes open from its left edge. Returns its full width."""
        hh = size * 1.75; pad = size * .62; iw = hh * .92 if ic else 0
        full = pad * (1.0 if not ic else .45) + iw + self.width(s, size) + pad
        if p > 0:
            lay = Canvas(self.h, self.fp); lay.box(x, cy - hh / 2, x + max(hh, full * ease(p)), cy + hh / 2, hh / 2, rgb(fill))
            mask = lay.im.getchannel('A').copy()
            tx = x + pad
            if ic: lay.disc(x + hh / 2, cy, hh * .78, ic_fill or fill, ic, p * 1.6); tx = x + iw + pad * .5
            lay.text(tx, cy, s, size, rgb(on(fill)))
            lay.im.putalpha(ImageChops.multiply(lay.im.getchannel('A'), mask)); self.im.alpha_composite(lay.im); self.d = ImageDraw.Draw(self.im)
        return full


def number(v, dec=0): return f'{v:,.{dec}f}'


# ----------------------------------------------------------------------------- the graphics. t = seconds since the graphic appeared
def draw(c, g, t, b, paper):
    ty, acc, warn = g['type'], b['accent'], b.get('warning'); bad = warn or INK
    cols = [acc] + TINTS; ink, mute = rgb(INK), rgb(MUTE); pops = g.get('pops') or []
    pop = lambda i, step=.28, base=.15: max(0.0, pops[i]) if i < len(pops) and pops[i] is not None else base + i * step
    tone = bad if g.get('tone') == 'bad' else acc

    if ty == 'stat':                               # counts to the number; a bar fills to it if it's a percentage
        v, dec = float(g['value']), len(str(g['value']).split('.')[1]) if '.' in str(g['value']) else 0
        p = ease((t - .15) / .9); a = float(g.get('from', 0)); now = a + (v - a) * p; x = 56
        if g.get('icon'): c.disc(140, 130, 168, tone, g['icon'], (t - .05) / .35); x = 256
        suf = g.get('suffix', ''); final = g.get('prefix', '') + number(v, dec) + suf; sz = c.fit(final, 168, 320)
        c.text(x, 130, g.get('prefix', '') + number(now, dec) + suf, sz, rgb(tone), 'lm'); lx = x + c.width(final, sz) + 34
        words = g.get('label', '').split(); lines, cur = [], ''
        for w in words:                            # label wraps beside the number
            if cur and c.width(cur + ' ' + w, 50) > CW - lx - 40: lines.append(cur); cur = w
            else: cur = (cur + ' ' + w).strip()
        lines = (lines + [cur])[:3]; q = ease((t - .3) / .35)
        for i, l in enumerate(lines): c.text(lx + (1 - q) * 24, 130 + (i - (len(lines) - 1) / 2) * 58, l, c.fit(l, 50, CW - lx - 30), rgb(INK, 255 * q))
        share = g.get('bar', v if suf.strip() == '%' else None)
        if share is not None:
            c.box(56, 246, 844, 278, 16, rgb(LINE)); c.box(56, 246, 56 + max(32, 788 * clamp(float(share) / 100) * p), 278, 16, rgb(tone))

    elif ty == 'list':                             # rows tick on their words; empty boxes show what's coming
        its = g['items'][:3]; y0 = 74
        c.text(56, y0, g.get('text', ''), c.fit(g.get('text', ''), 46, 780), ink)
        for i, it in enumerate(its):
            y = y0 + 92 + i * 96; p = (t - pop(i, .5, .4)) / .3; ok = g.get('mark', 'check')
            fill = bad if ok == 'cross' else acc
            c.d.ellipse([60 * SS, (y - 32) * SS, 124 * SS, (y + 32) * SS], outline=rgb(LINE), width=5 * SS)
            if p > 0: c.disc(92, y, 72, fill, ok, p)
            c.text(156, y, it[0], c.fit(it[0], 52, 700), rgb(INK, 255 * (.28 + .72 * clamp(p))))

    elif ty == 'chips':                            # one labeled pill per thing named, wrapping to two rows
        its = g['items'][:4]; size = 58 if len(its) > 2 else 66
        ws = [size * 1.75 * .92 + size * .62 * 1.45 + c.width(it[1], size) for it in its]; rows, cur = [], []
        for i in range(len(its)):
            if cur and sum(ws[k] for k in cur) + 22 * len(cur) + ws[i] > CW - 20: rows.append(cur); cur = []
            cur.append(i)
        rows.append(cur)
        while len(rows) > 2 or max(sum(ws[k] for k in r) + 22 * (len(r) - 1) for r in rows) > CW:       # too long: shrink and re-wrap to two rows
            size -= 3; ws = [size * 1.75 * .92 + size * .62 * 1.45 + c.width(it[1], size) for it in its]; rows, cur = [], []
            for i in range(len(its)):
                if cur and sum(ws[k] for k in cur) + 22 * len(cur) + ws[i] > CW: rows.append(cur); cur = []
                cur.append(i)
            rows.append(cur)
        rh = size * 1.75 + 24
        for r, row in enumerate(rows):
            x = (CW - sum(ws[k] for k in row) - 22 * (len(row) - 1)) / 2; y = c.h / 2 + (r - (len(rows) - 1) / 2) * rh
            for k in row:
                c.pill(x, y, its[k][1], size, '#FFFFFF' if not paper else '#E6ECF7', (t - pop(k)) / .32, its[k][0], cols[k % 3]); x += ws[k] + 22

    elif ty == 'strike':                           # the wrong idea gets crossed out, the right one pops in under it
        s = c.fit(g['wrong'], 80, 760); w = c.width(g['wrong'], s) + s * 1.24; x = (CW - w) / 2; y = 84 if g.get('right') else c.h / 2
        hit = g.get('hit', .65); c.pill(x, y, g['wrong'], s, '#FFFFFF' if not paper else '#E6ECF7', t / .3)
        p = ease((t - hit) / .28)
        if p > 0: c.line([(x - 16, y + 12), (x - 16 + (w + 32) * p, y - 8 * p + 12 * (1 - p))], rgb(bad), 14)
        if g.get('right'):
            r = c.fit(g['right'], 80, 640); rw = r * 1.75 * .92 + r * .62 * 1.45 + c.width(g['right'], r)
            c.pill((CW - rw) / 2, 246, g['right'], r, acc, (t - (pops[0] if pops and pops[0] is not None else hit + .35)) / .32, 'check', INK if on(acc) == '#FFFFFF' else '#FFFFFF')

    elif ty == 'name':                             # name tag, bottom left
        p = ease(t / .35); q = ease((t - .18) / .35); s = c.fit(g['name'], 64, 760)
        w = max(c.width(g['name'], s) + 76, 200); c.box(30, 18, 30 + w * p, 104, 18, rgb('#FFFFFF' if not paper else '#E6ECF7')); c.box(30, 18, 48, 104, 9, rgb(acc, 255 * p))
        if p > .75: c.text(70, 61, g['name'], s, rgb(INK, 255 * (p - .75) * 4))
        if g.get('role') and q > 0:
            rw = c.width(g['role'], 38) + 56; c.box(30, 112, 30 + rw * q, 168, 16, rgb(acc))
            if q > .75: c.text(58, 140, g['role'], 38, rgb(on(acc), 255 * (q - .75) * 4))

    elif ty in ('meter', 'level'):                 # fills or drains to a level; turns to the warning color when it's low
        a, z = float(g.get('from', 100)), float(g.get('to', 20)); v = (a + (z - a) * ease((t - .35) / 1.2)) / 100
        col = bad if v < .35 else TINTS[0]
        if ty == 'meter':
            lab = g.get('text', ''); c.disc(116, 125, 136, col, g.get('icon', 'bolt'), t / .35)
            c.text(216, 78, lab, c.fit(lab, 54, 470), ink); 
            if g.get('show'): c.text(848, 78, f'{v * 100:.0f}%', 54, rgb(col), 'rm')      # only if the speaker said the number
            c.box(216, 138, 848, 186, 24, rgb(LINE)); c.box(216, 138, 216 + max(48, 632 * v), 186, 24, rgb(col))
        else:
            s = .6 + .4 * back(t / .38); x, y, w, h = 450, c.h / 2 + 12, 230 * s, 380 * s
            c.box(x - 38 * s, y - h / 2 - 26 * s, x + 38 * s, y - h / 2 + 8, 8, ink); c.box(x - w / 2, y - h / 2, x + w / 2, y + h / 2, 42 * s, ink)
            c.box(x - w / 2 + 13 * s, y - h / 2 + 13 * s, x + w / 2 - 13 * s, y + h / 2 - 13 * s, 30 * s, rgb(PAPER)); ih = (h - 52 * s) * v
            c.box(x - w / 2 + 26 * s, y + h / 2 - 26 * s - ih, x + w / 2 - 26 * s, y + h / 2 - 26 * s, 20 * s, rgb(col))

    elif ty == 'people':                           # "3 in 5": people fill in one by one
        n, m = int(g['n']), min(10, int(g['of'])); per = m if m <= 5 else math.ceil(m / 2); sz = 124 if m <= 5 else 96; rows = math.ceil(m / per)
        for i in range(m):
            x = CW / 2 + (i % per - (per - 1) / 2) * sz * 1.12; y = (112 if rows == 1 else 80) + i // per * 104; p = clamp((t - .15 - i * .05) / .25)
            q = clamp((t - .6 - i * .13) / .2) if i < n else 0; fill = tuple(int(u + (v - u) * q) for u, v in zip(rgb('#C6D0E3'), rgb(tone)))
            k = sz * (.5 + .5 * back(p)) * (1 + .14 * math.sin(math.pi * q)) / 124
            if p > 0:
                c.d.ellipse([(x - 22 * k) * SS, (y - 56 * k) * SS, (x + 22 * k) * SS, (y - 12 * k) * SS], fill=fill)
                c.d.pieslice([(x - 42 * k) * SS, (y - 6 * k) * SS, (x + 42 * k) * SS, (y + 106 * k) * SS], 180, 360, fill=fill)
        lab = g.get('text', f'{n} in {m}'); c.text(CW / 2, 282, lab, c.fit(lab, 56, 800), rgb(INK, 255 * ease((t - .4) / .3)), 'mm')

    elif ty == 'timeline':                         # a line draws left to right, stops land on their words
        its = g['items'][:4]; k = len(its); xs = [140 + i * 620 / max(1, k - 1) for i in range(k)]; y = 112
        ts = [pop(i, .55, .25) for i in range(k)]; c.line([(140, y), (760, y)], rgb(LINE), 12); x = 140
        for i in range(k - 1): x += (xs[i + 1] - xs[i]) * ease((t - ts[i + 1] + .35) / .35)
        c.line([(140, y), (x, y)], rgb(acc), 12)
        for i, it in enumerate(its):
            p = (t - ts[i]) / .3; last = i == k - 1; c.d.ellipse([(xs[i] - 20) * SS, (y - 20) * SS, (xs[i] + 20) * SS, (y + 20) * SS], fill=rgb('#C6D0E3'))
            if p > 0: c.disc(xs[i], y, 92 if last else 64, tone if last else acc, g.get('icon', 'target') if last else 'check', p)
            c.text(xs[i], 206, it[0], c.fit(it[0], 46, 660 / k + 40), rgb(INK, 255 * clamp(p)), 'mm')

    elif ty == 'word':                             # one big spoken word or phrase on a flat accent block
        s = c.fit(g['text'], 120, 800, 48); w = c.width(g['text'], s) + 76; x = (CW - w) / 2; p = ease(t / .3); hh = s * 1.32; y = c.h / 2
        lay = Canvas(c.h, c.fp); lay.box(x, y - hh / 2, x + max(30, w * p), y + hh / 2, 24, rgb(tone)); mask = lay.im.getchannel('A').copy()
        lay.text(CW / 2, y + (1 - ease((t - .12) / .3)) * s, g['text'], s, rgb(on(tone)), 'mm')
        lay.im.putalpha(ImageChops.multiply(lay.im.getchannel('A'), mask)); c.im.alpha_composite(lay.im); c.d = ImageDraw.Draw(c.im)
        u = ease((t - .45) / .35)
        if u > 0: c.line([(x + 20, y + hh / 2 + 22), (x + 20 + (w - 40) * u, y + hh / 2 + 22)], rgb('#FFFFFF' if not paper else INK), 10)

    elif ty == 'compare':                          # horizontal bars racing to their values
        its = g['items'][:3]; top = max(float(i[1]) for i in its) or 1; c.text(56, 62, g.get('text', ''), c.fit(g.get('text', ''), 46, 780), ink)
        for i, it in enumerate(its):
            y = 152 + i * (190 / max(1, len(its) - 1) if len(its) > 2 else 120); p = ease((t - pop(i, .35, .3)) / .6); col = tone if i == len(its) - 1 else '#C6D0E3'
            ww = 150 + 638 * float(it[1]) / top; c.box(56, y - 40, 56 + max(20, ww * p), y + 40, 18, rgb(col))
            if p > .3: c.text(82, y, it[0], c.fit(it[0], 44, ww - 150), rgb(on(col), 255 * clamp((p - .3) * 3))); c.text(56 + ww - 26, y, f'{it[1]:g}' + g.get('unit', ''), 44, rgb(on(col), 255 * clamp((p - .6) * 3)), 'rm')

    elif ty == 'trend':                            # a line chart that climbs or falls
        dn = g.get('dir', 'down') == 'down'; pts = [(0, .12), (.2, .2), (.38, .14), (.58, .5), (.78, .6), (1, .95)]
        pts = [(410 + x * 420, 62 + (y if dn else 1 - y) * 190) for x, y in pts]; p = ease((t - .25) / 1.1) * (len(pts) - 1); i = min(int(p), len(pts) - 2); f = p - i
        head = (pts[i][0] + (pts[i + 1][0] - pts[i][0]) * f, pts[i][1] + (pts[i + 1][1] - pts[i][1]) * f)
        for k in range(3): c.line([(400, 72 + k * 92), (844, 72 + k * 92)], rgb(LINE), 4)
        c.line(pts[:i + 1] + [head], rgb(tone), 14); c.disc(head[0], head[1], 70, tone, 'down' if dn else 'up', t / .35)
        big = g.get('big', ''); c.text(56, 122, big, c.fit(big, 104, 320), rgb(tone, 255 * ease(t / .3)))
        words, lines, cur = g.get('text', '').split(), [], ''
        for w in words:
            if cur and c.width(cur + ' ' + w, 42) > 320: lines.append(cur); cur = w
            else: cur = (cur + ' ' + w).strip()
        for k, l in enumerate((lines + [cur])[:2]): c.text(56, 208 + k * 50, l, 42, rgb(INK, 255 * ease((t - .2) / .3)))

    elif ty == 'note':                             # a source, study or definition card
        ks, ts = g.get('kicker', '').upper(), c.fit(g['text'], 66, 620); tw = max(c.width(ks, 34), c.width(g['text'], ts)); w = tw + 262; x = (CW - w) / 2
        if not paper: c.box(x, 10, x + w, 210, 40, rgb(PAPER))
        c.disc(x + 110, 110, 140, tone, g.get('icon', 'doc'), t / .35); q = ease((t - .15) / .3)
        c.text(x + 206 + (1 - q) * 24, 70, ks, 34, rgb(MUTE, 255 * q)); q = ease((t - .28) / .3)
        c.text(x + 206 + (1 - q) * 24, 134, g['text'], ts, rgb(INK, 255 * q))

    elif ty == 'hero':                             # topic icon with a ring that draws round it and two satellites
        y = c.h / 2; r = 205 * ease((t - .2) / .7)
        if t > .2: c.d.arc([(450 - 205) * SS, (y - 205) * SS, (450 + 205) * SS, (y + 205) * SS], -90, -90 + 360 * r / 205, fill=rgb(tone, 110), width=10 * SS)
        c.disc(450, y, 310, tone, g.get('icon', 'plus'), t / .38)
        for (x, yy, col, t0) in ((262, y - 96, TINTS[0], .45), (640, y + 104, TINTS[1], .6)): c.disc(x, yy, 84, col, (g.get('also') or ['plus', 'bolt'])[0 if x < 450 else -1], (t - t0) / .35)

    elif ty == 'count':                            # one big labeled object per item named
        its = g['items'][:4]; k = len(its); size = {1: 280, 2: 260, 3: 236, 4: 190}[k]
        for i, it in enumerate(its):
            x = CW / 2 + (i - (k - 1) / 2) * (size + (44 if k < 4 else 30)); p = (t - pop(i, .16, 0)) / .38; c.disc(x, 155, size, cols[i % 3], it[0], p)
            if p > 0:
                s = c.fit(it[1], 40, size + 24); wd = c.width(it[1], s) + 40
                if not paper: c.box(x - wd / 2, 300, x + wd / 2, 364, 32, rgb('#FFFFFF'))
                c.text(x, 332, it[1], s, rgb(INK, 255 * clamp(p)), 'mm')

    elif ty == 'versus':                           # cross and check, side by side
        for x, col, ic, lab, t0 in ((250, bad, 'cross', g.get('left', ''), 0), (650, acc, 'check', g.get('right', ''), g.get('hit', .5))):
            p = (t - t0) / .38; c.disc(x, 150, 250, col, ic, p)
            if p > 0 and lab:
                s = c.fit(lab, 46, 370); wd = c.width(lab, s) + 44
                if not paper: c.box(x - wd / 2, 296, x + wd / 2, 366, 35, rgb('#FFFFFF'))
                c.text(x, 331, lab, s, rgb(INK, 255 * clamp(p)), 'mm')

    elif ty == 'photo':                            # labeled spot for a real photo
        q = 255 * ease(t / .3); c.box(60, 10, 840, c.h - 10, 30, rgb(LINE, q)); c.disc(450, c.h / 2 - 34, 130, MUTE, 'search', t / .38)
        c.text(450, c.h / 2 + 80, g.get('label', 'PHOTO'), c.fit(g.get('label', 'PHOTO'), 38, 700), rgb(MUTE, q), 'mm')


FULL_Y = 640      # centre of a full cut-away's picture, above the captions
DECOR = [(130, 250, 'plus', 34), (950, 210, 'ring', 40), (985, 900, 'dot', 20), (90, 880, 'ring', 26), (150, 1620, 'dot', 26), (930, 1600, 'plus', 38), (330, 1730, 'ring', 30), (735, 1740, 'dot', 18)]


# ----------------------------------------------------------------------------- one RGBA frame per video frame
def graphic_frames(g, brand, outdir, font_path, only=None):
    os.makedirs(outdir, exist_ok=True)
    n = int(round((g['t1'] - g['t0']) * FPS)); dur = n / FPS; mode = mode_of(g); ch = height(g); acc = brand['accent']
    title = g.get('title') or (g.get('text') if g['type'] in ('hero', 'count', 'level', 'versus', 'photo') else None)
    for f in (range(n) if only is None else [min(n - 1, only)]):
        t = f / FPS; out = ease((t - (dur - .24)) / .2); im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        c = Canvas(ch, font_path); draw(c, g, t, brand, mode != 'over'); el = c.im
        if mode == 'over':
            if g['type'] not in BARE:
                card = Canvas(ch, font_path); card.box(0, 0, CW, ch, 40, rgb(PAPER)); card.box(0, 0, CW, ch, 40, rgb(PAPER)); card.im.alpha_composite(el); el = card.im
            p = 1 if g['type'] in ('chips', 'strike', 'name', 'word') else back(t / .34, 1.1); s = FIT * (.86 + .14 * p)
            el = el.resize((int(CW * s), int(ch * s)), Image.LANCZOS); a = min(1, t / .12 + .25) * (1 - out)
            cy = TOP_Y + ch * FIT / 2 if g.get('pos') == 'top' else LOW_BOTTOM - ch * FIT / 2
            if a < 1: el.putalpha(el.getchannel('A').point(lambda v: int(v * a)))
            im.alpha_composite(el, (int((W - el.width) / 2), int(cy - el.height / 2 + (1 - clamp(p)) * 60 + out * 40)))
        elif mode == 'panel':
            el = el.resize((int(CW * FIT), int(ch * FIT)), Image.LANCZOS); panel_y = LOW_BOTTOM - el.height - 70
            up = ease(t / .32) * (1 - out); y0 = int(H - (H - panel_y) * up); d = ImageDraw.Draw(im)
            d.rectangle([0, y0, W, H], fill=rgb(PAPER)); d.rectangle([0, y0, W, y0 + 12], fill=rgb(acc))
            lay = Image.new('RGBA', (W, H), (0, 0, 0, 0))
            lay.alpha_composite(el, (int((W - el.width) / 2), min(H - 1, y0 + 70))); im.alpha_composite(lay)
            if title:
                fs = 58
                while fs > 30 and ImageFont.truetype(font_path, fs).getlength(title) > SAFE_W: fs -= 2
                ty = UNDER_Y + (y0 - panel_y)
                if ty < H: ImageDraw.Draw(im).text((W / 2, ty), title, font=ImageFont.truetype(font_path, fs), fill=rgb(INK), anchor='mm')
        else:
            d = ImageDraw.Draw(im); d.rectangle([0, 0, W, H], fill=rgb(PAPER)); q = ease(t / .6); tint = tuple(int(u + (v - u) * .13) for u, v in zip(rgb(PAPER), rgb(acc)))
            r = 520 * (.7 + .3 * q); d.ellipse([540 - r, FULL_Y - r, 540 + r, FULL_Y + r], fill=tint[:3] + (255,))      # flat tinted disc behind the object
            for i, (x, y, kind, sz) in enumerate(DECOR):                       # flat shapes around the edges, popping in one after another
                z = sz * back((t - .12 - i * .05) / .35); col = ([acc] + TINTS)[i % 3]; x, y = x + (x - 540) * .04 * ease(t / 2.5), y
                if z <= 1: continue
                if kind == 'dot': d.ellipse([x - z, y - z, x + z, y + z], fill=rgb(col))
                elif kind == 'ring': d.ellipse([x - z, y - z, x + z, y + z], outline=rgb(col), width=12)
                else: d.rounded_rectangle([x - z, y - 8, x + z, y + 8], 8, fill=rgb(col)); d.rounded_rectangle([x - 8, y - z, x + 8, y + z], 8, fill=rgb(col))
            k = 1.5 if g['type'] in ('hero', 'level') else 1.14;      # full-screen graphics run at full scale: they need not stay inside the safe sides
             ew = el.resize((int(CW * k), int(ch * k)), Image.LANCZOS); im.alpha_composite(ew, (int((W - ew.width) / 2), int(FULL_Y - ew.height / 2)))
            if title:
                fs = 92; a = ease((t - .12) / .3)
                while fs > 40 and ImageFont.truetype(font_path, fs).getlength(title) > 940: fs -= 2
                blend_text(im, (W / 2, UNDER_Y - 14 + (1 - a) * 40), title, ImageFont.truetype(font_path, fs), rgb(INK, 255 * a), 'mm')
                u = ease((t - .35) / .4); (u > .05) and ImageDraw.Draw(im).rounded_rectangle([540 - 90 * u, UNDER_Y + 44, 540 + 90 * u, UNDER_Y + 56], 6, fill=rgb(acc))
            wipe = min(ease((t + 1 / FPS) / .4), 1 - out)                                                                       # circle wipe in and out, not a hard cut
            if wipe < 1:
                m = Image.new('L', (W // 2, H // 2), 0); rr = 1130 * wipe / 1.0; ImageDraw.Draw(m).ellipse([270 - rr, 480 - rr, 270 + rr, 480 + rr], fill=255)
                im.putalpha(ImageChops.multiply(im.getchannel('A'), m.resize((W, H), Image.BILINEAR)))
        im.save(os.path.join(outdir, f'{f:04d}.png'), compress_level=1)
    return n
