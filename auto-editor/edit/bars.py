"""Black Bars: the footage sits in a band across the middle of a vertical frame, with flat black above and below,
and the title is typed at the foot of the top bar for the whole clip. Light words with one bold phrase, white, no effects.

Measured from the studio's own finished videos (1080 x 1920):
  top bar 594 px, footage 732 px, bottom bar 594 px; the title's last line ends about 38 px above the footage.
"""
import os
import sys

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1080, 1920
WIN_H = 732                      # the footage band
SQ_H = 1080                      # Black Bars Square: the band is a square, so faces are bigger and the bars thinner
TOP = (H - WIN_H) // 2           # 594
GAP = 30                         # from the title's last baseline to the footage
SIZE = 74                        # title size at 1080 wide
LEAD = 1.03                      # line pitch, in font sizes
MAX_W = 850                      # the widest a title line may run (Daniel's pick, Dec 22): a long title shrinks to stay on two lines
FULL_BASE = 1250                 # Full Screen: the title's last baseline, on the chest, clear of the face and above the captions
SMALLEST = 58                    # a long title shrinks to this before it is allowed a third line
HERE = os.path.dirname(os.path.abspath(__file__))
FONTS = os.path.join(os.path.dirname(HERE), 'fonts', 'fifth-horseman')
SYSTEM = ('/System/Library/Fonts/HelveticaNeue.ttc', '/System/Library/Fonts/Helvetica.ttc')
_F = {}


def face(style, size):
    """Helvetica Neue Light or Bold from this Mac; Inter from the app's own fonts when it is missing."""
    key = (style, int(size))
    if key in _F: return _F[key]
    f = None
    for path in SYSTEM:
        if not os.path.exists(path): continue
        for i in range(20):
            try: cand = ImageFont.truetype(path, int(size), index=i)
            except Exception: break
            if cand.getname()[1] == style: f = cand; break
        if f: break
    if not f:
        f = ImageFont.truetype(os.path.join(FONTS, 'Inter.ttf'), int(size))
        try: f.set_variation_by_axes([700 if style == 'Bold' else 300] + [a['default'] for a in f.get_variation_axes()[1:]])
        except Exception: pass
    _F[key] = f; return f


def band(square=False):
    """(where the footage band starts, how tall it is)."""
    h = SQ_H if square else WIN_H
    return (H - h) // 2, h


def filter_for(info, focus_x=0.5, square=False):
    """The FFmpeg chain that puts any source into the band: filled edge to edge, cropped on the speaker, never stretched."""
    top, tall = band(square)
    if info['width'] / info['height'] >= W / tall:
        left = f"'{focus_x}'" if isinstance(focus_x, str) else f'(iw-{W})*{focus_x}'   # a string is the speaker's path from follow.py
        fit = f'scale=-2:{tall},crop={W}:{tall}:{left}:0'
    else:                        # vertical or squarish footage: keep the upper part, where the face is
        fit = f'scale={W}:-2,crop={W}:{tall}:0:(ih-{tall})*0.28'
    return f'{fit},pad={W}:{H}:0:{top}:0x000000'


def star(text):
    """Curse words are starred on the title the way the captions star them: the Captioning Bot's own rule, used as it is."""
    try:
        cb = os.path.join(os.path.dirname(os.path.dirname(HERE)), 'captioning-bot')
        if cb not in sys.path: sys.path.append(cb)
        from engine.layout import censor
        return censor(text)
    except Exception:
        return text


def runs(title):
    """[(word, is_bold)] with curse words starred. The bold choice is made on the words as typed, then each word is starred."""
    return [(star(w), b) for w, b in _runs(title)]


def _runs(title):
    """title: {"text": "...", "bold": "a phrase inside it", "marks": [word positions]} -> [(word, is_bold)].
    marks, when given, are the words a person chose. Otherwise the bold phrase; with neither, the second half is bold."""
    curl = lambda t: str(t or '').replace("'", '\u2019')      # a typed apostrophe is drawn as a real one
    words = curl(title.get('text')).split()
    marks = {int(i) for i in (title.get('marks') or []) if str(i).lstrip('-').isdigit()}
    if marks & set(range(len(words))):                         # a person chose the bold words themselves, by position
        return [(w, i in marks) for i, w in enumerate(words)]
    bold = curl(title.get('bold')).split()
    norm = lambda w: ''.join(c for c in w.lower() if c.isalnum())
    hit = next((i for i in range(len(words) - len(bold) + 1) if [norm(w) for w in words[i:i + len(bold)]] == [norm(b) for b in bold]), None) if bold else None
    if hit is None:
        cut = next((i for i, w in enumerate(words) if i and norm(w) == 'without'), max(1, len(words) // 2)); hit, bold = cut, words[cut:]
    return [(w, hit <= i < hit + len(bold)) for i, w in enumerate(words)]


def lay_out(title, size=SIZE):
    """Break the title into the fewest lines that fit, evened out so no line is left with one word. Returns (lines, size)."""
    rs = runs(title); best = None; start = size

    def fit(n, size, whole=False):
        """The evenest way to cut the words into n lines that all fit at this size, or None."""
        lt, bd = face('Light', size), face('Bold', size); space = lt.getlength(' ')
        wd = [(bd if b else lt).getlength(w) for w, b in rs]
        width = lambda i, j: sum(wd[i:j]) + space * (j - i - 1)

        def cuts(first, left):
            if left == 1: yield [(first, len(rs))]; return
            for k in range(first + 1, len(rs) - left + 2):
                for rest in cuts(k, left - 1): yield [(first, k)] + rest
        opts = [c for c in cuts(0, n) if all(width(i, j) <= MAX_W for i, j in c)] if len(rs) >= n else []
        norm = lambda w: ''.join(ch for ch in w.lower() if ch.isalnum())
        # a line never breaks inside the bold phrase if it can be helped; a break just before "without" is the natural one; then the evenest
        split = lambda c: sum(1 for i, j in c[1:] if rs[i - 1][1] and rs[i][1])
        natural = lambda c: 0 if all(norm(rs[i][0]) == 'without' for i, j in c[1:]) else 1
        if whole: opts = [c for c in opts if not split(c)]       # only the ways that keep the bold phrase on one line
        return min(opts, key=lambda c: (split(c), natural(c), max(width(i, j) for i, j in c) - min(width(i, j) for i, j in c))) if opts else None

    # two lines whenever it can be done; smaller type before the bold phrase is broken, and before a third line
    for n, floor, whole in ((2, SMALLEST, True), (2, SMALLEST, False), (3, 44, False)):
        size = start
        while size >= floor and not best:
            best = fit(n, size, whole) or (fit(1, size) if len(rs) < 2 else None)
            if not best: size -= 2
        if best: break
    if not best: best = [(0, len(rs))]
    return [rs[i:j] for i, j in best], size


def title_png(title, path):
    """The whole frame, clear except for the title: at the foot of the top bar, or (title["full"], the Full Screen look)
    over the footage below the face, with a drop shadow down and to the right."""
    lines, size = lay_out(title); full = bool(title.get('full'))
    lt, bd = face('Light', size), face('Bold', size); space = lt.getlength(' ')
    drop = (len(lines) - 1) * size * LEAD; at = title.get('at') if full else ''
    base = (FULL_BASE if full else band(title.get('square'))[0] - GAP) - drop          # the first line's baseline
    if at: base = H * float(at) / 100 - drop / 2 + size * .36 # a person moved the Full Screen title: its middle sits this far down the frame, in percent

    def draw(fill, off=0):
        im = Image.new('RGBA', (W, H), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
        for k, line in enumerate(lines):
            total = sum((bd if b else lt).getlength(w) for w, b in line) + space * (len(line) - 1); x = (W - total) / 2 + off; y = base + k * size * LEAD + off
            for w, b in line:
                f = bd if b else lt; d.text((x, y), w, font=f, fill=fill, anchor='ls'); x += f.getlength(w) + space
        return im
    im = draw((255, 255, 255, 255))
    if full:                                                  # one drop shadow, down and to the right, close and soft (Daniel's pick, Dec 28)
        im = Image.alpha_composite(draw((0, 0, 0, 190), 3).filter(ImageFilter.GaussianBlur(2)), im)
    im.save(path)
    return lines


CAPTIONS = {                     # the caption look that goes with it: small, bold, tight, white, low on the footage
    'font': 'Helvetica Neue Bold', 'size': 54, 'letterSpacing': -6, 'wordSpacing': 100, 'text': '#FFFFFF',
    'outline': 0, 'shadow': 5, 'highlight': {'mode': 'none'}, 'position': 85, 'positionBars': 85,
    'wordsPerLine': 3, 'lines': 1, 'maxWidth': 80, 'casing': 'asis', 'punctuation': 'keep', 'autoShadow': True,
}

if __name__ == '__main__':
    title_png({'text': sys.argv[1], 'bold': sys.argv[2] if len(sys.argv) > 2 else ''}, sys.argv[3] if len(sys.argv) > 3 else 'bars_title.png')
