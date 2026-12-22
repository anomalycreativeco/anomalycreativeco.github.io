"""clinical_light.py: the graphics for reel_edit.py, in every look and tier.

AUTO EDITOR: this began as Tyler Stienessen's Clinical Light · Basic renderer. The same 17 graphic types now draw
in each look's own materials (set_look): Clinical Flat light and dark, Glass Lab, 3D Science, Signal and Explainer,
at Basic, Moderate and Premium. A look changes the palette, the card and object material and the backdrop; a tier
adds depth (Moderate: backdrop detail, soft shadows, a kicker, a slow push; Premium: glow, rings, brackets, a light sweep).

Every graphic can be shown three ways ("mode" in the spec):
  over   a flat paper card (or bare pills) riding on the speaker footage, below the captions   <- the default, use it most
  panel  a paper panel slides up over the bottom third; the speaker keeps talking above it
  full   a full-screen paper cut-away (use one or two per edit, for the biggest ideas)

Flat shapes only: pop, slide, wipe, count, fill. No shadows, gradients, particles or camera moves (those are higher tiers).
"""
import math, os
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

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

# ----------------------------------------------------------------------------- looks: palette, material, backdrop
# paper/paper2: backdrop (top, bottom) and card. ink/mute/line: text, secondary text, rules. tints: the two colors beside the accent.
# chip/chip_p: a pill on footage / on paper. soft: an unlit object. dark: text on a light fill. mat: flat | glass | tile | paper.
THEMES = {
    'clinical-flat/light': dict(name='Clinical Flat · Light', paper='#F5F7FB', ink='#14213D', mute='#5C6B89', line='#DCE3F0', tints=['#2EC4B6', '#FFB703'],
                                chip='#FFFFFF', chip_p='#E6ECF7', soft='#C6D0E3', dark='#14213D', mat='flat', bg='dots', decor=True),
    'clinical-flat/dark': dict(name='Clinical Flat · Dark', paper='#1E1F22', ink='#FFFFFF', mute='#9FA3AD', line='#3A3C42', tints=['#FFFFFF', '#D9DBE0'],
                               chip='#2B2D32', chip_p='#30333A', soft='#4A4D55', dark='#14213D', mat='flat', bg='dots', decor=True),
    'glass-lab': dict(name='Glass Lab', paper='#061620', paper2='#0B1F2A', ink='#FFFFFF', mute='#8FA6B2', line='#1E3A48', tints=['#78C1D4', '#FFFFFF'],
                      chip='#0C2734', chip_p='#11313F', soft='#2B4A59', dark='#061620', mat='glass', bg='glow', glow='#1B4458'),
    '3d-science': dict(name='3D Science', paper='#06161F', paper2='#082230', ink='#FFFFFF', mute='#8FB3C2', line='#173846', tints=['#6CC6F2', '#FFB547'],
                       chip='#0A2632', chip_p='#0E2F3D', soft='#2A4D5C', dark='#06161F', mat='glass', bg='glow', glow='#1D4A5E', rings=True),
    'signal': dict(name='Signal', paper='#F4F1EC', ink='#141414', mute='#6B6B6B', line='#DAD6CF', tints=['#141414', '#8A8A8A'],
                   chip='#F4F1EC', chip_p='#E9E5DE', soft='#CFCAC2', dark='#141414', mat='tile', bg='field', radius=26),
    'explainer': dict(name='Explainer', paper='#F2F1EE', paper2='#E9E7E2', ink='#1A1A1A', mute='#6A665F', line='#D9D5CD', tints=['#1A1A1A', '#B8B2A6'],
                      chip='#FFFFFF', chip_p='#E6E2DA', soft='#CFC9BE', dark='#1A1A1A', mat='paper', bg='sketch', radius=18),
}
TIER_NAMES = ['basic', 'moderate', 'premium']
CHIP, CHIP_P, SOFT, DARK, THEME, TIER = '#FFFFFF', '#E6ECF7', '#C6D0E3', '#14213D', {}, 0


def look_key(look):
    look = look or {}; key = look.get('id') or 'clinical-flat'
    if key == 'clinical-flat': key += '/dark' if look.get('variant') == 'dark' else '/light'
    return key if key in THEMES else 'clinical-flat/light'


def set_look(look=None):
    """Pick the look and tier every graphic is drawn in: {'id': 'glass-lab', 'variant': 'light', 'tier': 'moderate'}."""
    global PAPER, INK, MUTE, LINE, TINTS, CHIP, CHIP_P, SOFT, DARK, THEME, TIER
    key = look_key(look); T = THEMES[key]
    PAPER, INK, MUTE, LINE, TINTS = T['paper'], T['ink'], T['mute'], T['line'], list(T['tints'])
    CHIP, CHIP_P, SOFT, DARK = T['chip'], T['chip_p'], T['soft'], T['dark']
    tier = str((look or {}).get('tier') or 'basic').lower()
    THEME, TIER = dict(T, key=key), TIER_NAMES.index(tier) if tier in TIER_NAMES else 0
    return '%s · %s' % (T['name'], TIER_NAMES[TIER].title())


def glassy(): return THEME.get('mat') == 'glass'

# type: (canvas height, default mode, which value of an item is the word it pops on)
TYPES = {'stat': (330, 'over', None), 'list': (400, 'over', 1), 'chips': (340, 'over', 2), 'strike': (330, 'over', None),
         'name': (170, 'over', None), 'meter': (250, 'over', None), 'people': (340, 'over', None), 'timeline': (290, 'over', 1),
         'word': (230, 'over', None), 'compare': (360, 'over', 2), 'trend': (340, 'over', None), 'note': (220, 'over', None),
         'hero': (440, 'full', None), 'count': (380, 'full', 2), 'level': (440, 'full', None), 'versus': (380, 'full', None),
         'photo': (440, 'full', None),
         # AUTO EDITOR: the special scenes. reveal and blocks are everyday elements; hologram and page are always full screen (scenes.py);
         # behind is big type that sits behind the speaker (reel_edit cuts the speaker out of it).
         'reveal': (380, 'over', None), 'blocks': (380, 'over', None), 'hologram': (440, 'full', None), 'page': (440, 'full', None), 'behind': (300, 'behind', None)}
FORCED = {'hologram': 'full', 'page': 'full', 'behind': 'behind'}
BARE = {'chips', 'strike', 'name', 'word', 'note', 'hero', 'count', 'versus', 'reveal'}      # no card behind these when they ride on footage


def height(g):
    if g['type'] == 'list': return 146 + 96 * len(g['items'][:3])
    if g['type'] == 'stat' and 'bar' not in g and g.get('suffix', '').strip() != '%': return 260      # no bar under the number
    return TYPES[g['type']][0]


def mode_of(g):
    return FORCED.get(g['type']) or g.get('mode') or TYPES[g['type']][1]


def rgb(h, a=255):
    h = h.lstrip('#'); return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(max(0, min(255, a))))


def on(color):
    """Readable text color on a flat fill."""
    r, g, b, _ = rgb(color)
    return DARK if (0.299 * r + 0.587 * g + 0.114 * b) > 165 else '#FFFFFF'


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
        box = [(cx - s / 2) * SS, (cy - s / 2) * SS, (cx + s / 2) * SS, (cy + s / 2) * SS]
        if glassy():
            self.d.ellipse(box, fill=rgb(fill, 62), outline=rgb(fill), width=max(3, int(s * .05 * SS)))
            if TIER >= 1 and s > 60:                 # specular streak, upper left
                hl = Image.new('RGBA', self.im.size, (0, 0, 0, 0))
                ImageDraw.Draw(hl).ellipse([(cx - s * .30) * SS, (cy - s * .36) * SS, (cx - s * .02) * SS, (cy - s * .18) * SS], fill=(255, 255, 255, 70))
                self.im.alpha_composite(hl); self.d = ImageDraw.Draw(self.im)
            icon(self.d, ic, cx * SS, cy * SS, s * .56 * SS, rgb('#FFFFFF'))
        else:
            self.d.ellipse(box, fill=rgb(fill))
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
                c.pill(x, y, its[k][1], size, CHIP if not paper else CHIP_P, (t - pop(k)) / .32, its[k][0], cols[k % 3]); x += ws[k] + 22

    elif ty == 'strike':                           # the wrong idea gets crossed out, the right one pops in under it
        s = c.fit(g['wrong'], 80, 760); w = c.width(g['wrong'], s) + s * 1.24; x = (CW - w) / 2; y = 84 if g.get('right') else c.h / 2
        hit = g.get('hit', .65); c.pill(x, y, g['wrong'], s, CHIP if not paper else CHIP_P, t / .3)
        p = ease((t - hit) / .28)
        if p > 0: c.line([(x - 16, y + 12), (x - 16 + (w + 32) * p, y - 8 * p + 12 * (1 - p))], rgb(bad), 14)
        if g.get('right'):
            r = c.fit(g['right'], 80, 640); rw = r * 1.75 * .92 + r * .62 * 1.45 + c.width(g['right'], r)
            c.pill((CW - rw) / 2, 246, g['right'], r, acc, (t - (pops[0] if pops and pops[0] is not None else hit + .35)) / .32, 'check', DARK if on(acc) == '#FFFFFF' else '#FFFFFF')

    elif ty == 'name':                             # name tag, bottom left
        p = ease(t / .35); q = ease((t - .18) / .35); s = c.fit(g['name'], 64, 760)
        w = max(c.width(g['name'], s) + 76, 200); c.box(30, 18, 30 + w * p, 104, 18, rgb(CHIP if not paper else CHIP_P)); c.box(30, 18, 48, 104, 9, rgb(acc, 255 * p))
        if p > .75: c.text(70, 61, g['name'], s, rgb(on(CHIP if not paper else CHIP_P), 255 * (p - .75) * 4))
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
            q = clamp((t - .6 - i * .13) / .2) if i < n else 0; fill = tuple(int(u + (v - u) * q) for u, v in zip(rgb(SOFT), rgb(tone)))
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
            p = (t - ts[i]) / .3; last = i == k - 1; c.d.ellipse([(xs[i] - 20) * SS, (y - 20) * SS, (xs[i] + 20) * SS, (y + 20) * SS], fill=rgb(SOFT))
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
            y = 152 + i * (190 / max(1, len(its) - 1) if len(its) > 2 else 120); p = ease((t - pop(i, .35, .3)) / .6); col = tone if i == len(its) - 1 else SOFT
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
        if glassy() and TIER >= 2 and k > 1:           # a dashed signal travels from object to object
            xa, xb = CW / 2 - (k - 1) / 2 * (size + (44 if k < 4 else 30)), CW / 2 + (k - 1) / 2 * (size + (44 if k < 4 else 30)); head = xa + (xb - xa) * ease((t - .5) / 1.2); x = xa + (t * 60) % 36
            while x < head: c.line([(x, 155), (min(head, x + 18), 155)], rgb(acc, 200), 6); x += 36
        for i, it in enumerate(its):
            x = CW / 2 + (i - (k - 1) / 2) * (size + (44 if k < 4 else 30)); p = (t - pop(i, .16, 0)) / .38; c.disc(x, 155, size, cols[i % 3], it[0], p)
            if p > 0:
                s = c.fit(it[1], 40, size + 24); wd = c.width(it[1], s) + 40
                if not paper: c.box(x - wd / 2, 300, x + wd / 2, 364, 32, rgb(CHIP))
                c.text(x, 332, it[1], s, rgb(INK if paper else on(CHIP), 255 * clamp(p)), 'mm')

    elif ty == 'versus':                           # cross and check, side by side
        for x, col, ic, lab, t0 in ((250, bad, 'cross', g.get('left', ''), 0), (650, acc, 'check', g.get('right', ''), g.get('hit', .5))):
            p = (t - t0) / .38; c.disc(x, 150, 250, col, ic, p)
            if p > 0 and lab:
                s = c.fit(lab, 46, 370); wd = c.width(lab, s) + 44
                if not paper: c.box(x - wd / 2, 296, x + wd / 2, 366, 35, rgb(CHIP))
                c.text(x, 331, lab, s, rgb(INK if paper else on(CHIP), 255 * clamp(p)), 'mm')

    elif ty == 'reveal':                           # a "?" tile flips to the answer on its word
        hit = g.get('hit', .7); ans = g.get('text', ''); sz = c.fit(ans, 96, 700, 40); tw = max(300, c.width(ans, sz) + 96); cy = 170 if g.get('kicker') else c.h / 2
        if g.get('kicker'): q = ease(t / .3); kk = g['kicker']; ks = c.fit(kk, 44, 800); wd = c.width(kk, ks) + 48; c.box((CW - wd) / 2, 318, (CW + wd) / 2, 378, 30, rgb(CHIP if not paper else CHIP_P, 255 * q)); c.text(CW / 2, 348, kk, ks, rgb(on(CHIP if not paper else CHIP_P), 255 * q), 'mm')
        pin = back(t / .38)
        if t < hit + .11:                          # the question face, squashing shut
            sx = pin * (1 - clamp((t - hit) / .11)); w = 300 * sx
            if w > 2: c.box(CW / 2 - w / 2, cy - 150 * pin, CW / 2 + w / 2, cy + 150 * pin, THEME.get('radius', 40), rgb(CHIP if not paper else CHIP_P))
            if sx > .5: c.text(CW / 2, cy, '?', 200 * pin, rgb(on(CHIP if not paper else CHIP_P), 255 * (sx - .5) * 2), 'mm')
        else:                                      # the answer face, springing open
            sx = back((t - hit - .11) / .16, 2.2); w = tw * sx
            c.box(CW / 2 - w / 2, cy - 150, CW / 2 + w / 2, cy + 150, THEME.get('radius', 40), rgb(tone))
            if sx > .6: c.text(CW / 2, cy, ans, sz, rgb(on(tone), 255 * clamp((sx - .6) * 3)), 'mm')

    elif ty == 'blocks':                           # cubes that build to the spoken number
        n = max(1, min(24, int(g['value']))); per = 6 if n > 12 else (4 if n > 6 else 3); s = 62 if n > 12 else 76; rows = math.ceil(n / per); span = min(1.6, .11 * n)
        top, left, right = [tuple(int(u + (v - u) * k) for u, v in zip(rgb(tone), rgb(m))) for m, k in (('#FFFFFF', .3), (tone, 0), ('#000000', .28))]
        x0 = 70 + (per - 1) * s * .0; base = c.h / 2 + rows * s * .36 + 40
        for i in range(n):
            col_, row = i % per, i // per; p = back((t - .2 - span * i / n) / .3)
            if p <= 0: continue
            x = x0 + col_ * s * 1.16; y = base - row * s * .92 - (1 - clamp(p)) * 46; h = s * .5 * min(1, p); P = lambda *pts: [(a * SS, b_ * SS) for a, b_ in pts]
            c.d.polygon(P((x, y - h), (x + s / 2, y - h - s * .27), (x + s, y - h), (x + s / 2, y - h + s * .27)), fill=top)
            c.d.polygon(P((x, y - h), (x + s / 2, y - h + s * .27), (x + s / 2, y + s * .27), (x, y)), fill=left)
            c.d.polygon(P((x + s / 2, y - h + s * .27), (x + s, y - h), (x + s, y), (x + s / 2, y + s * .27)), fill=right)
        lx = x0 + per * s * 1.16 + 44; now = min(n, int(n * clamp((t - .2) / span) + .999)) if t > .2 else 0; big = g.get('prefix', '') + number(float(g['value']) if now >= n else now) + (g.get('suffix', '') if now >= n else '')
        c.text(lx, c.h / 2 - 34, big, c.fit(g.get('prefix', '') + number(float(g['value'])) + g.get('suffix', ''), 150, CW - lx - 40, 60), rgb(tone))
        lab = g.get('label', ''); c.text(lx, c.h / 2 + 76, lab, c.fit(lab, 46, CW - lx - 30), rgb(INK, 255 * ease((t - .3) / .3)))

    elif ty == 'photo':                            # labeled spot for a real photo
        q = 255 * ease(t / .3); c.box(60, 10, 840, c.h - 10, 30, rgb(LINE, q)); c.disc(450, c.h / 2 - 34, 130, MUTE, 'search', t / .38)
        c.text(450, c.h / 2 + 80, g.get('label', 'PHOTO'), c.fit(g.get('label', 'PHOTO'), 38, 700), rgb(MUTE, q), 'mm')




# ----------------------------------------------------------------------------- backdrops, shadows and other look furniture (built once, reused)
_CACHE = {}


def _rand(i): x = math.sin(i * 127.1 + 311.7) * 43758.5453; return x - math.floor(x)


def _gradient(top, bot):
    col = Image.new('RGBA', (1, H)); px = col.load(); a, b = rgb(top), rgb(bot)
    for y in range(H): k = y / (H - 1); px[0, y] = tuple(int(a[i] + (b[i] - a[i]) * k) for i in range(3)) + (255,)
    return col.resize((W, H))


def _soft_disc(cx, cy, r, color, alpha, blur):
    """A blurred disc as a full-frame layer (made at quarter size: it is soft anyway)."""
    q = 4; lay = Image.new('L', (W // q, H // q), 0)
    ImageDraw.Draw(lay).ellipse([(cx - r) / q, (cy - r) / q, (cx + r) / q, (cy + r) / q], fill=int(alpha))
    lay = lay.filter(ImageFilter.GaussianBlur(blur / q)).resize((W, H), Image.BILINEAR)
    out = Image.new('RGBA', (W, H), rgb(color)[:3] + (0,)); out.putalpha(lay); return out


def over(im, paint):
    """Draw see-through shapes onto im: paint(d) draws on a clear layer, which is then laid over."""
    lay = Image.new('RGBA', im.size, (0, 0, 0, 0)); paint(ImageDraw.Draw(lay)); im.alpha_composite(lay)


class _Lay:
    """Stands in for an ImageDraw on a backdrop: every call goes through over()."""
    def __init__(self, im): self.im = im
    def __getattr__(self, name): return lambda *a, **k: over(self.im, lambda d: getattr(d, name)(*a, **k))


def backdrop(acc):
    """The full-screen background for this look and tier."""
    key = ('bg', THEME['key'], TIER, acc)
    if key in _CACHE: return _CACHE[key]
    pat = THEME.get('bg'); im = _gradient(acc, acc) if pat == 'field' else _gradient(PAPER, THEME.get('paper2') or PAPER); d = _Lay(im)
    if pat == 'field':                                         # Signal: a flat field of the accent color
        if TIER >= 1: im.alpha_composite(_soft_disc(540, 420, 760, '#000000', 46, 260))
    if pat == 'dots' and TIER >= 1:                            # Clinical Flat: a dot grid
        def dots(dd):
            for y in range(40, H, 48):
                for x in range(36, W, 48): dd.ellipse([x - 3, y - 3, x + 3, y + 3], fill=rgb(INK, 34))
        over(im, dots)
    if pat == 'glow' and TIER >= 1:                            # Glass Lab, 3D Science: a soft centre glow
        im.alpha_composite(_soft_disc(540, FULL_Y, 520, THEME['glow'], 235, 230))
    if pat == 'sketch':                                        # Explainer: paper, with faint construction lines from Moderate up
        if TIER >= 1:
            for x in (150, 540, 930): d.line([(x, 120), (x, H - 120)], fill=rgb(INK, 11), width=2)
            for y in (FULL_Y - 420, FULL_Y, FULL_Y + 420): d.line([(70, y), (W - 70, y)], fill=rgb(INK, 11), width=2)
            for r in (300, 470): d.ellipse([540 - r, FULL_Y - r, 540 + r, FULL_Y + r], outline=rgb(INK, 13), width=2)
            for x, y in ((150, FULL_Y - 420), (930, FULL_Y - 420), (150, FULL_Y + 420), (930, FULL_Y + 420)):
                d.line([(x - 22, y), (x + 22, y)], fill=rgb(INK, 60), width=3); d.line([(x, y - 22), (x, y + 22)], fill=rgb(INK, 60), width=3)
    if TIER >= 2:
        if pat == 'dots':                                      # pastel depth blobs
            im.alpha_composite(_soft_disc(210, 470, 300, TINTS[0], 60, 170)); im.alpha_composite(_soft_disc(900, 880, 340, TINTS[1] if TINTS[1] != '#FFFFFF' else acc, 54, 190))
        if pat in ('glow', 'sketch'):                          # faint rings that frame the object
            for r, a in ((380, 96), (520, 64), (680, 40)): d.ellipse([540 - r, FULL_Y - r, 540 + r, FULL_Y + r], outline=rgb(acc if pat == 'glow' else INK, a), width=3)
        if pat in ('glow', 'field'):                           # vignette
            v = Image.new('L', (W // 4, H // 4), 150); ImageDraw.Draw(v).ellipse([-60, -40, W // 4 + 60, H // 4 + 40], fill=0)
            dark = Image.new('RGBA', (W, H), (0, 0, 0, 0)); dark.putalpha(v.filter(ImageFilter.GaussianBlur(60)).resize((W, H), Image.BILINEAR)); im.alpha_composite(dark)
    if THEME.get('rings') and TIER >= 1:                       # 3D Science: concentric rings
        for r in (250, 420, 600): d.ellipse([540 - r, FULL_Y - r, 540 + r, FULL_Y + r], outline=rgb(acc, 84), width=2)
    _CACHE[key] = im; return im


def light_paper():
    r, g, b, _ = rgb(PAPER); return (0.299 * r + 0.587 * g + 0.114 * b) > 150


def caption_band(im, a):
    """On light paper the white captions need a dark band to sit on."""
    cy = (CAP_BAND[0] + CAP_BAND[1]) / 2 - 4
    if a > .02: over(im, lambda dd: dd.rounded_rectangle([SAFE_X[0] - 30, cy - 78, SAFE_X[1] + 30, cy + 78], 22, fill=(20, 20, 20, int(218 * a))))


def card_shadow(w, h, r):
    """A soft drop shadow for a card w x h (1x units), with 80 px of room all round."""
    key = ('sh', w, h, r)
    if key not in _CACHE:
        m = Image.new('L', (w + 160, h + 160), 0); ImageDraw.Draw(m).rounded_rectangle([80, 96, 80 + w, 96 + h], r, fill=120 if THEME.get('mat') == 'tile' else 84)
        sh = Image.new('RGBA', m.size, (0, 0, 0, 0)); sh.putalpha(m.filter(ImageFilter.GaussianBlur(26))); _CACHE[key] = sh
    return _CACHE[key]


def card_for(el, ch, acc, font_path):
    """The card an element rides on over footage, in this look's material."""
    card = Canvas(ch, font_path); r = THEME.get('radius', 40)
    if glassy():
        card.box(0, 0, CW, ch, r, rgb(CHIP, 228))
        card.d.rounded_rectangle([1 * SS, 1 * SS, (CW - 1) * SS, (ch - 1) * SS], r * SS, outline=rgb(acc, 170), width=3 * SS)
        if TIER >= 1: card.d.line([(60 * SS, 3 * SS), ((CW - 60) * SS, 3 * SS)], fill=(255, 255, 255, 90), width=2 * SS)      # light on the top edge
    else:
        card.box(0, 0, CW, ch, r, rgb(PAPER))
        if THEME.get('mat') == 'paper' and TIER >= 1: card.d.rounded_rectangle([0, 0, CW * SS - 1, ch * SS - 1], r * SS, outline=rgb(INK, 40), width=2 * SS)
    card.im.alpha_composite(el); return card.im


FULL_Y = 640      # centre of a full cut-away's picture, above the captions
DECOR = [(130, 250, 'plus', 34), (950, 210, 'ring', 40), (985, 900, 'dot', 20), (90, 880, 'ring', 26), (150, 1620, 'dot', 26), (930, 1600, 'plus', 38), (330, 1730, 'ring', 30), (735, 1740, 'dot', 18)]


# ----------------------------------------------------------------------------- one RGBA frame per video frame
def graphic_frames(g, brand, outdir, font_path, only=None):
    os.makedirs(outdir, exist_ok=True)
    n = int(round((g['t1'] - g['t0']) * FPS)); dur = n / FPS; mode = mode_of(g); ch = height(g); acc = brand['accent']
    import scenes                                              # AUTO EDITOR: the special scenes (it imports this module, so not at the top)
    if mode == 'behind':
        for f in (range(n) if only is None else [min(n - 1, only)]): scenes.behind(g, f / FPS, dur, brand, font_path).save(os.path.join(outdir, f'{f:04d}.png'), compress_level=1)
        return n
    scene = scenes.pick(g) if mode == 'full' else None; night = bool(scene) and scenes.dark(g); kin = mode == 'full' and g['type'] == 'word' and TIER >= 1
    title = g.get('title') or (g.get('text') if g['type'] in ('hero', 'count', 'level', 'versus', 'photo', 'hologram') or (scene and g['type'] == 'compare') else None)
    if g['type'] == 'page': title = None
    mat = THEME.get('mat'); field = THEME.get('bg') == 'field'; shadowed = TIER >= 1 or mat == 'tile'
    head = '#FFFFFF' if night else (on(acc) if field else INK)  # the title's color on a full cut-away
    push = (0, .035, .05)[TIER]
    for f in (range(n) if only is None else [min(n - 1, only)]):
        t = f / FPS; out = ease((t - (dur - .24)) / .2); im = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        c = Canvas(ch, font_path); draw(c, g, t, brand, mode != 'over'); el = c.im
        if mode == 'over':
            carded = g['type'] not in BARE
            if carded: el = card_for(el, ch, acc, font_path)
            p = 1 if g['type'] in ('chips', 'strike', 'name', 'word') else back(t / .34, 1.1); s = FIT * (.86 + .14 * p)
            el = el.resize((int(CW * s), int(ch * s)), Image.LANCZOS); a = min(1, t / .12 + .25) * (1 - out)
            cy = TOP_Y + ch * FIT / 2 if g.get('pos') == 'top' else LOW_BOTTOM - ch * FIT / 2
            if a < 1: el.putalpha(el.getchannel('A').point(lambda v: int(v * a)))
            x0, y0 = int((W - el.width) / 2), int(cy - el.height / 2 + (1 - clamp(p)) * 60 + out * 40)
            if carded and shadowed:
                sh = card_shadow(CW, ch, THEME.get('radius', 40)); sh = sh.resize((int(sh.width * s), int(sh.height * s)), Image.BILINEAR)
                if a < 1: sh = sh.copy(); sh.putalpha(sh.getchannel('A').point(lambda v: int(v * a)))
                im.alpha_composite(sh, (max(0, x0 - int(80 * s)), max(0, y0 - int(80 * s))))
            im.alpha_composite(el, (x0, y0))
        elif mode == 'panel':
            el = el.resize((int(CW * FIT), int(ch * FIT)), Image.LANCZOS); panel_y = LOW_BOTTOM - el.height - 70
            up = ease(t / .32) * (1 - out); y0 = int(H - (H - panel_y) * up); d = ImageDraw.Draw(im)
            d.rectangle([0, y0, W, H], fill=rgb(PAPER)); d.rectangle([0, y0, W, y0 + 12], fill=rgb(acc))
            if TIER >= 1 and y0 > 60:                          # a soft shadow where the panel meets the footage
                for k in range(12): d.rectangle([0, y0 - 3 * (k + 1), W, y0 - 3 * k], fill=(0, 0, 0, int(46 * (1 - k / 12))))
            lay = Image.new('RGBA', (W, H), (0, 0, 0, 0))
            lay.alpha_composite(el, (int((W - el.width) / 2), min(H - 1, y0 + 70))); im.alpha_composite(lay)
            if light_paper(): caption_band(im, clamp(up * 1.4 - .4))
            if title:
                fs = 58
                while fs > 30 and ImageFont.truetype(font_path, fs).getlength(title) > SAFE_W: fs -= 2
                ty = UNDER_Y + (y0 - panel_y)
                if ty < H: ImageDraw.Draw(im).text((W / 2, ty), title, font=ImageFont.truetype(font_path, fs), fill=rgb(INK), anchor='mm')
        else:
            im = (scenes.navy() if night else backdrop(acc)).copy(); d = ImageDraw.Draw(im); q = ease(t / .6)
            if mat == 'flat' and not scene and not kin:                                  # flat tinted disc behind the object
                tint = tuple(int(u + (v - u) * .13) for u, v in zip(rgb(PAPER), rgb(acc)))
                r = 520 * (.7 + .3 * q); d.ellipse([540 - r, FULL_Y - r, 540 + r, FULL_Y + r], fill=tint[:3] + (255,))
            if THEME.get('decor') and not night:               # flat shapes around the edges, popping in one after another
                for i, (x, y, kind, sz) in enumerate(DECOR):
                    z = sz * back((t - .12 - i * .05) / .35); col = ([acc] + TINTS)[i % 3]; x, y = x + (x - 540) * .04 * ease(t / 2.5), y
                    if z <= 1: continue
                    if kind == 'dot': d.ellipse([x - z, y - z, x + z, y + z], fill=rgb(col))
                    elif kind == 'ring': d.ellipse([x - z, y - z, x + z, y + z], outline=rgb(col), width=12)
                    else: d.rounded_rectangle([x - z, y - 8, x + z, y + 8], 8, fill=rgb(col)); d.rounded_rectangle([x - 8, y - z, x + 8, y + z], 8, fill=rgb(col))
            if (glassy() or night) and TIER >= 1:              # slow bokeh drifting up
                def bokeh(dd):
                    for i in range(20):
                        bx = 60 + _rand(i) * (W - 120); by = (H * _rand(i + 40) - t * (26 + 40 * _rand(i + 80))) % H; br = 5 + 11 * _rand(i + 120)
                        dd.ellipse([bx - br, by - br, bx + br, by + br], fill=rgb(acc if i % 3 else TINTS[0], int(26 + 30 * _rand(i + 160))))
                over(im, bokeh)
            if field and TIER >= 1 and g.get('n') and not kin:  # Signal chapter card: a giant ghost numeral
                gf = ImageFont.truetype(font_path, 900); blend_text(im, (W / 2 + 40, FULL_Y + 40), str(g['n']), gf, (0, 0, 0, 34), 'mm')
            k = (1.5 if g['type'] in ('hero', 'level') else 1.14) * (1 + push * t / max(dur, .1))      # full-screen graphics run at full scale; higher tiers push in slowly
            if scene or kin:                                   # a special scene paints the whole picture itself
                if kin: scenes.kinetic(im, g, t, dur, brand, font_path, head)
                else: scene(im, g, t, dur, brand, font_path)
                ew = None
            elif field or mat == 'paper':                        # the object sits on a tile (Signal) or a sheet (Explainer)
                tile = Canvas(ch, font_path); tile.box(0, 0, CW, ch, THEME.get('radius', 26), rgb(PAPER if field else '#FFFFFF')); tile.im.alpha_composite(el); el = tile.im
                tk = min(k, 1.0) if field else min(k, 1.06); sh = card_shadow(CW, ch, THEME.get('radius', 26)); sh = sh.resize((int(sh.width * tk), int(sh.height * tk)), Image.BILINEAR)
                if field or TIER >= 1: im.alpha_composite(sh, (int((W - sh.width) / 2), int(FULL_Y - sh.height / 2)))
                k = tk
            if not (scene or kin):
                ew = el.resize((int(CW * k), int(ch * k)), Image.LANCZOS)
                if TIER >= 2 and g['type'] in ('hero', 'level', 'count', 'versus') and not field:      # Premium: the object turns in, then drifts
                    pt = ease(t / .7); ew = scenes.tilt(ew, 38 * (1 - pt) + (7 * math.sin((t - .7) * .9) if pt > .98 else 0))
                ex, ey = int((W - ew.width) / 2), int(FULL_Y - ew.height / 2)
                if ex < 0: ew = ew.crop((-ex, 0, -ex + W, ew.height)); ex = 0
                im.alpha_composite(ew, (ex, max(0, ey)))
            if TIER >= 2 and not field and ew is not None:                        # HUD brackets round the object
                d = ImageDraw.Draw(im); bw, bh = min(W - 120, ew.width + 40) / 2, ew.height / 2 + 46; L = 64 * ease((t - .2) / .4); col = rgb(acc)
                for sx in (-1, 1):
                    for sy in (-1, 1):
                        px, py = 540 + sx * bw, FULL_Y + sy * bh
                        if L > 2: d.line([(px, py), (px - sx * L, py)], fill=col, width=6); d.line([(px, py), (px, py - sy * L)], fill=col, width=6)
            if title:
                fs = 92; a = ease((t - .12) / .3)
                while fs > 40 and ImageFont.truetype(font_path, fs).getlength(title) > 940: fs -= 2
                tf = ImageFont.truetype(font_path, fs); tyy = UNDER_Y - 14 + (1 - a) * 40
                if mat == 'paper' and not night and TIER == 0: scenes.marker(im, W / 2, tyy + fs * .06, tf.getlength(title) + 90, fs * 1.5, acc, ease((t - .35) / .55))      # Explainer Basic: one marker circle
                elif mat == 'paper' and not night and a > .2:  # Explainer: a highlighter stroke behind the line
                    tw = tf.getlength(title) * ease((t - .3) / .45); hx = 540 - tf.getlength(title) / 2 - 14; over(im, lambda dd: dd.rectangle([hx, tyy - fs * .12, hx + tw + 28, tyy + fs * .46], fill=rgb(acc, 70)))
                blend_text(im, (W / 2, tyy), title, tf, rgb(head, 255 * a), 'mm')
                u = ease((t - .35) / .4)
                if u > .05 and mat != 'paper': ImageDraw.Draw(im).rounded_rectangle([540 - 90 * u, UNDER_Y + 44, 540 + 90 * u, UNDER_Y + 56], 6, fill=rgb('#FFFFFF' if field else acc))
                if TIER >= 1 and g.get('kicker'):              # a kicker with the title, when the graphic has one of its own: "02 · STUDY"
                    kk = '%02d · %s' % (int(g.get('n') or 1), str(g['kicker']).upper()); kf = ImageFont.truetype(font_path, 34); kx = W / 2 - (kf.getlength(kk) + 5 * (len(kk) - 1)) / 2
                    ka = ease((t - .05) / .3); kc = rgb(head if field else MUTE, 200 * ka)
                    for chh in kk: blend_text(im, (kx, UNDER_Y + 104), chh, kf, kc, 'lm'); kx += kf.getlength(chh) + 5      # under the title: the space above it belongs to the captions
            if not field and not night and light_paper(): caption_band(im, ease(t / .3))
            if field and not night and TIER >= 2 and g.get('flash') and .42 <= t < .52:       # Signal Premium: a negative flash on the biggest beat
                im = Image.merge('RGBA', [ch_.point(lambda v: 255 - v) for ch_ in im.split()[:3]] + [im.getchannel('A')])
            if TIER >= 2 and t < .7:                           # a light sweep on the way in
                sw = Image.new('RGBA', (W, H), (0, 0, 0, 0)); x = -500 + (W + 1000) * ease(t / .7)
                ImageDraw.Draw(sw).polygon([(x - 140, 0), (x + 140, 0), (x - 260, H), (x - 540, H)], fill=(255, 255, 255, 34)); im.alpha_composite(sw)
            wipe = min(ease((t + 1 / FPS) / .4), 1 - out)                                                                       # circle wipe in and out, not a hard cut
            if wipe < 1:
                m = Image.new('L', (W // 2, H // 2), 0); rr = 1130 * wipe / 1.0; ImageDraw.Draw(m).ellipse([270 - rr, 480 - rr, 270 + rr, 480 + rr], fill=255)
                im.putalpha(ImageChops.multiply(im.getchannel('A'), m.resize((W, H), Image.BILINEAR)))
        im.save(os.path.join(outdir, f'{f:04d}.png'), compress_level=1)
    return n


set_look()
