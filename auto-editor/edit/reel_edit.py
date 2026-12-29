#!/usr/bin/env python3
"""reel_edit.py: raw footage to a postable 9:16 reel.

From Tyler's Edit Desk kit (skills/reel-edit), carried into the Auto Editor with three changes, each
marked "AUTO EDITOR": video is encoded with Apple's hardware encoder (the studio Mac's FFmpeg has no
libx264), "captions": false in a spec leaves captions off so the Captioning Bot's engine can draw
them in the client's look (no libass), and clean_captions.py sits beside this file.

Needs Python 3.8+, ffmpeg + ffprobe (with libass) and Pillow (`pip install pillow`).
Uses ../../clean-captions/scripts/clean_captions.py for word timing and captions.

Commands
  probe       MEDIA                         displayed size + orientation (phone files carry rotate=90)
  transcript  WORDS [--from S --to E]       numbered sentences with start times, to pick moments from
  storyboard  SPEC                          one PNG sheet: hook frame + every graphic + the caption lines (show it first!)
  render      SPEC                          cut, level, frame, title, graphics, captions, export, then QA
  qa          SPEC                          re-run QA on a finished render (frames + numbers into <out>_qa/)

SPEC is a small JSON file (see ../examples/edit.example.json):
  source, words, format ("full" | "captioned"), range [start, end] (source seconds), tighten (true),
  brand {accent, warning|null, title1, title2, background, title_font, caption_font, animation_font, caption_size},
  title ["Line one", "Line two"] (captioned only), graphics [...] (Clinical Light Basic), out.

Graphics (drawn by clinical_light.py; the full table of 17 types is in ../SKILL.md -> "The graphics"):
  {"type": "stat", "word": "thirty", "dur": 2.5, "value": 30, "suffix": "%", "label": "Less Energy"}                 over the speaker (default)
  {"type": "stat", "mode": "panel", ...}   slides up over the bottom third        {"type": "hero", "mode": "full", ...}   full cut-away
"word" = the first time that word is said inside the range (or give "start" in source seconds).
"sparse": true in the spec turns off the "too bare / too many cut-aways / repeated type" checks.
"""
import argparse, array, json, math, os, re, shutil, subprocess, sys, tempfile, time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)      # AUTO EDITOR: clean_captions.py sits beside this file
import clean_captions as cc  # noqa: E402
sys.path.insert(0, HERE)
import clinical_light as cl  # noqa: E402

W, H, FPS = 1080, 1920, 30
GAP, PAD, LEAD, TAIL = 0.32, 0.10, 0.08, 0.25      # pause to cut, pad kept, before first / after last word
MAX_GFX, MIN_SPEAKER_GAP, MAX_BARE, MIN_GAP, MIN_GFX = 3.5, 2.0, 7.0, 0.3, 1.1     # longest graphic, speaker between cut-aways, longest stretch with nothing on screen, gap between any two, shortest readable graphic
DEFAULT_BRAND = {'accent': '#3A86FF', 'warning': '#F2994A', 'title1': '#FFFFFF', 'title2': '#3A86FF',
                 'background': '#000000', 'caption_size': 60}


def tool(name):
    env = {'ffmpeg': 'FFMPEG', 'ffprobe': 'FFPROBE'}[name]
    p = os.environ.get(env) or shutil.which(name)
    if not p and os.environ.get('FFMPEG'):
        p = os.path.join(os.path.dirname(os.environ['FFMPEG']), name)
    if not p or not os.path.exists(p):
        sys.exit(f'{name} not found: put it on PATH or set {env}=/path/to/{name}')
    return p


def matte_tool():
    """AUTO EDITOR: the speaker cut-out tool (edit/matte.swift, built by install.sh), or None. Without it, type cannot sit behind the speaker."""
    for p in (os.environ.get('MATTE'), os.path.join(os.path.dirname(os.environ.get('FFMPEG') or ''), 'matte'), os.path.join(HERE, 'matte')):
        if p and os.path.isfile(p) and os.access(p, os.X_OK): return p
    return None


def sound_events(gfx):
    """AUTO EDITOR: the quiet code-made sounds that go with the graphics (Premium, and the ticks of Signal Moderate)."""
    ev = []; paper = cl.THEME.get('mat') == 'paper'
    for g in gfx:
        m = cl.mode_of(g); t0 = g['t0']
        if cl.TIER < 2:
            ev += [(t0 + p, 'tick') for p in g['pops'] if p is not None] + ([(t0, 'tick')] if m == 'over' else []); continue
        ev.append((t0, 'paper' if paper and m != 'behind' else 'whoosh') if m in ('full', 'panel', 'behind') else (t0, 'pop'))
        ev += [(t0 + p, 'tick') for p in g['pops'] if p is not None]
        if g['type'] in ('stat', 'level', 'meter', 'blocks', 'compare', 'hologram'): ev.append((t0 + .3, 'rise', -3))
        if g['type'] == 'strike': ev.append((t0 + g.get('hit', .65), 'hit'))
        if g['type'] == 'reveal': ev.append((t0 + g.get('hit', .7), 'flip'))
        if m == 'behind' or (g['type'] == 'word' and m == 'full'): ev.append((t0 + .28, 'hit'))
    return ev


def mix_sound(ff, cut, gain, events, dur, tmp):
    """The speech at its gain with the sounds laid under it, as one WAV (this FFmpeg build has no mixer, so it is done here)."""
    import wave
    import numpy as np
    import sfx
    sp, fx, out = (os.path.join(tmp, n) for n in ('speech.wav', 'sfx.wav', 'mix.wav'))
    run([ff, '-v', 'error', '-y', '-i', cut, '-vn', '-ar', '48000', '-c:a', 'pcm_s16le', sp]); sfx.build(events, dur + .5, fx)
    def read(path):
        w = wave.open(path); ch = w.getnchannels(); a = np.frombuffer(w.readframes(w.getnframes()), dtype='<i2').reshape(-1, ch).astype(np.float32); w.close(); return a
    a, b = read(sp) * 10 ** (gain / 20), read(fx); n, ch = a.shape; b = b[:n] if len(b) >= n else np.concatenate([b, np.zeros((n - len(b), 2), np.float32)])
    if ch == 1: a += b.mean(1, keepdims=True)                  # the speech keeps its own channels; the sounds join the first two
    else: a[:, :2] += b
    m = np.clip(a, -32767, 32767).astype('<i2'); w = wave.open(out, 'wb'); w.setnchannels(ch); w.setsampwidth(2); w.setframerate(48000); w.writeframes(m.tobytes()); w.close()
    return out


def run(args, **kw):
    return subprocess.run(args, check=True, capture_output=True, text=True, **kw)


def snap(t):
    return round(t * FPS) / FPS


def hexrgb(h, a=255):
    h = h.lstrip('#'); return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)


# ----------------------------------------------------------------------------- fonts
def find_font(path=None):
    cands = [path] if path else []
    cands += ['/System/Library/Fonts/Supplemental/Arial Bold.ttf', '/Library/Fonts/Arial Bold.ttf', '/System/Library/Fonts/Helvetica.ttc',
              'C:/Windows/Fonts/arialbd.ttf', '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', '/usr/share/fonts/TTF/DejaVuSans-Bold.ttf']
    for c in cands:
        if c and os.path.exists(c):
            return c
    sys.exit('no font found: set brand.title_font / caption_font / animation_font to a .ttf or .otf you are licensed to use')


def font(path, size):
    from PIL import ImageFont
    return ImageFont.truetype(find_font(path), size)


# ----------------------------------------------------------------------------- probe
def probe(media):
    d = json.loads(run([tool('ffprobe'), '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                        'stream=width,height:stream_side_data=rotation:stream_tags=rotate:format=duration', '-of', 'json', media]).stdout)
    s = d['streams'][0]; w, h = s['width'], s['height']
    rot = 0
    for sd in s.get('side_data_list', []) or []:
        if 'rotation' in sd: rot = int(float(sd['rotation']))
    if not rot and s.get('tags', {}).get('rotate'): rot = int(s['tags']['rotate'])
    if abs(rot) % 180 == 90: w, h = h, w
    return {'width': w, 'height': h, 'rotation': rot, 'vertical': h > w, 'duration': float(d['format']['duration'])}


# ----------------------------------------------------------------------------- words / ranges
def load_words(spec):
    return json.load(open(spec['words']))


def loudness(media, a, b):
    """Level of the source audio in dB, one value per 10 ms from a to b (rumble under 80 Hz removed)."""
    raw = subprocess.run([tool('ffmpeg'), '-v', 'error', '-ss', f'{a:.3f}', '-t', f'{b - a:.3f}', '-i', media, '-vn', '-ac', '1', '-ar', '16000', '-af', 'highpass=f=80', '-f', 's16le', '-'],
                         capture_output=True, check=True).stdout
    x = array.array('h'); x.frombytes(raw[:len(raw) // 2 * 2])
    if sys.byteorder == 'big': x.byteswap()
    return [10 * math.log10(sum(v * v for v in x[k:k + 160]) / 160 / 32768 ** 2 + 1e-10) for k in range(0, len(x) - 159, 160)]


def quiet_level(e):
    """Anything under this is silence. Sits just over the room noise and well under the voice, so soft word endings count as speech.
    In a noisy room the two are too close: nothing counts as silence and the natural pace is kept."""
    o = sorted(e); floor, voice = o[len(o) // 20], o[len(o) * 9 // 10]
    return min(voice - 22, max(floor + 8, voice - 26))


def silences(e, t0, level, shortest=GAP):
    """[(start, end)] of real silence in source seconds. A click under 30 ms doesn't end one."""
    runs, start, loud = [], None, 0
    for k, v in enumerate(list(e) + [0, 0, 0]):
        if v < level:
            if start is None: start = k
            loud = 0
        elif start is not None:
            loud += 1
            if loud == 3:
                if (k - 2 - start) / 100 >= shortest: runs.append((t0 + start / 100, t0 + (k - 2) / 100))
                start, loud = None, 0
    return runs


def kept_ranges(words, a, b, tighten=True, media=None):
    """The pieces to keep. Cuts go only where the AUDIO is silent. Whisper's word END times run up to 0.6 s early, so they are never used to place a cut."""
    ws = [w for w in words if w[0] >= a - 0.01 and w[1] <= b + 0.3 and (w[0] + w[1]) / 2 <= b]
    if not ws:
        sys.exit(f'no words between {a} and {b}: check range and words file')
    total = probe(media)['duration']; before = [w for w in words if w[0] < ws[0][0]]; after = [w for w in words if w[0] > ws[-1][0]]
    t0 = max(0.0, ws[0][0] - 1.0); t1 = min(total, ws[-1][1] + 2.0); e = loudness(media, t0, t1); lv = quiet_level(e); short = silences(e, t0, lv, 0.08)
    # start: the real beginning of the first word, even if Whisper marked it late
    lead = [y for x, y in short if y <= ws[0][0] + 0.05 and (not before or y > before[-1][0])]
    start = max(0.0, min(ws[0][0], lead[-1] if lead and ws[0][0] - lead[-1] < 0.5 else ws[0][0]) - LEAD)
    if not lead and not before and ws[0][0] < 0.5: start = 0.0           # the file opens on the voice: keep its first frame
    # end: where the last word really goes quiet, never into the next word
    stop = after[0][0] - 0.03 if after else total
    tail = [(x, y) for x, y in short if x >= max(ws[-1][0] + 0.1, ws[-1][1] - 0.1) and x < stop]
    end = min(stop, (tail[0][0] if tail else max(ws[-1][1], min(stop, ws[-1][1] + 0.6))) + TAIL, total)
    out = [[start, end]]
    if tighten:
        for x, y in silences(e, t0, lv):
            x, y = math.ceil((x + PAD) * FPS - 1e-6) / FPS, math.floor((y - PAD) * FPS + 1e-6) / FPS      # rounded inward: a cut never lands closer to a word than the pad
            if x <= start or y >= end or y - x < 3 / FPS - 1e-6 or any(x - 0.02 <= w[0] <= y for w in ws): continue
            out[-1][1] = x; out.append([y, end])
    frame = lambda v, f: f(v * FPS - 1e-6 if f is math.ceil else v * FPS + 1e-6) / FPS
    return [(frame(x, math.floor), min(frame(y, math.ceil), math.floor(total * FPS + 1e-6) / FPS)) for x, y in out]


def clipped(media, ranges):
    """Cuts with a voice on the cut itself, or speech inside the part that was thrown away: [(source time, what)]."""
    t0 = max(0.0, ranges[0][0] - 0.5); e = loudness(media, t0, ranges[-1][1] + 0.5); lv = quiet_level(e); bad = []
    at = lambda x, y: e[max(0, round((x - t0) * 100)):max(0, round((y - t0) * 100))]
    for (_, b), (c, _) in zip(ranges, ranges[1:]):
        if sum(v >= lv for v in at(b, c)) > 4: bad.append((b, 'speech was cut out'))
        elif min(at(b - 0.03, b) or [-99]) >= lv or min(at(c, c + 0.03) or [-99]) >= lv: bad.append((b, 'the cut lands on a word'))
    if ranges[-1][1] < probe(media)['duration'] - 0.06 and min(at(ranges[-1][1] - 0.05, ranges[-1][1]) or [-99]) >= lv: bad.append((ranges[-1][1], 'the last word is cut off'))
    if ranges[0][0] > 0.001 and min(at(ranges[0][0], ranges[0][0] + 0.02) or [-99]) >= lv: bad.append((ranges[0][0], 'the first word is cut into'))
    return bad


def map_time(t, ranges):
    acc = 0.0
    for a, b in ranges:
        if t < a: return acc
        if t <= b: return acc + t - a
        acc += b - a
    return acc


def unmap_time(t, ranges):
    for a, b in ranges:
        if t <= b - a: return a + t
        t -= b - a
    return ranges[-1][1] - 0.05


def word_time(words, key, after, ranges):
    k = re.sub(r'[^a-z0-9]', '', key.lower())
    for w in words:
        if w[0] >= after - 0.01 and re.sub(r'[^a-z0-9]', '', w[2].lower()) == k and any(a <= w[0] <= b for a, b in ranges):
            return w[0]
    sys.exit(f'word "{key}" not found inside the kept range')


def place_graphics(spec, words, ranges):
    """Returns graphics with output-time start/end, popping on their words."""
    out = []
    a = spec['range'][0]
    for g in spec.get('graphics', []):
        g = dict(g)
        src = g['start'] if 'start' in g else word_time(words, g['word'], a, ranges)
        g['t0'] = snap(map_time(src, ranges)); g['t1'] = snap(g['t0'] + float(g.get('dur', 2.5)))
        if g['type'] not in cl.TYPES: sys.exit(f'unknown graphic type "{g["type"]}": use one of {", ".join(cl.TYPES)}')
        if cl.mode_of(g) not in ('over', 'panel', 'full', 'behind'): sys.exit(f'unknown mode "{g["mode"]}": use over, panel or full')
        if cl.mode_of(g) == 'behind' and not matte_tool(): continue      # AUTO EDITOR: no cut-out tool on this Mac, so no type behind the speaker
        at = lambda w: snap(map_time(word_time(words, w, src, ranges), ranges)) - g['t0']
        wi = cl.TYPES[g['type']][2]
        g['pops'] = [at(it[wi]) if len(it) > wi else None for it in g.get('items', [])] if wi is not None else []
        if g.get('right_word'): g['pops'] = [at(g['right_word'])]
        if g.get('hit_word'): g['hit'] = at(g['hit_word'])
        out.append(g)
    out.sort(key=lambda g: g['t0'])
    for i, g in enumerate(out): g['n'] = i + 1                # AUTO EDITOR: its place in the edit, for kickers and chapter numbers
    for g in out:                                              # AUTO EDITOR: the first full cut-away is the biggest beat (Signal Premium flashes on it)
        if cl.mode_of(g) == 'full': g['flash'] = True; break
    for i, g in enumerate(out):                # fit the timing: hold 0.9 s after the last item lands (up to the max), and clear out before the next graphic
        last = max([p for p in g['pops'] if p is not None], default=None)
        if last is not None and g['t1'] - g['t0'] < last + 0.9: g['t1'] = snap(g['t0'] + min(MAX_GFX, last + 0.9))
        if i + 1 < len(out): g['t1'] = min(g['t1'], snap(out[i + 1]['t0'] - MIN_GAP - 0.034))
    return out


# ----------------------------------------------------------------------------- drawing: see clinical_light.py
def graphic_frames(g, brand, outdir, only=None):
    return cl.graphic_frames(g, brand, outdir, find_font(brand.get('animation_font')), only)      # the look was set in main()


def title_png(lines, brand, path, y_center):
    from PIL import Image, ImageDraw
    im = Image.new('RGBA', (W, H), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    size = 74
    while size > 36 and max(font(brand.get('title_font'), size).getlength(l) for l in lines) > cl.SAFE_W: size -= 2      # AUTO EDITOR: inside the safe sides
    f = font(brand.get('title_font'), size)
    for i, (l, c) in enumerate(zip(lines, (brand['title1'], brand['title2']))):
        y = y_center + (i - (len(lines) - 1) / 2) * size * 1.12
        d.text((W / 2 + 3, y + 4), l, font=f, fill=(0, 0, 0, 150), anchor='mm'); d.text((W / 2, y), l, font=f, fill=hexrgb(c), anchor='mm')
    im.save(path)


# ----------------------------------------------------------------------------- captions with an ink band over paper
def write_ass(caps, gfx, path, brand):
    fam = font(brand.get('caption_font'), 60).getname()[0]
    size = int(brand.get('caption_size', 60))
    cc.write_ass(caps, path, fam, size)
    if not gfx:
        return
    lines = open(path).read().split('\n')
    i = next(k for k, l in enumerate(lines) if l.startswith('Style: Cap,'))
    lines.insert(i + 1, f'Style: Band,{fam},{size},&H00FFFFFF,&H00FFFFFF,&H26141414,&H26141414,0,0,0,0,100,100,0,0,3,14,0,5,0,0,0,1')
    ev = [l for l in lines if l.startswith('Dialogue:')]; rest = [l for l in lines if not l.startswith('Dialogue:') and l]
    out = []
    for (a, b, t) in caps:
        cuts = sorted({a, b} | {x for g in gfx for x in (g['t0'], g['t1']) if a < x < b})
        for x, y in zip(cuts, cuts[1:]):
            on_paper = any(g['t0'] <= x and y <= g['t1'] for g in gfx)
            style, tag = ('Band', '') if on_paper else ('Cap', '\\blur4')
            out.append(f'Dialogue: 0,{cc.ts_ass(x)},{cc.ts_ass(y)},{style},,0,0,0,,{{\\pos({W // 2},{int(H * cc.CAP_Y)}){tag}}}{t}')
    open(path, 'w').write('\n'.join(rest) + '\n' + '\n'.join(out) + '\n')


# ----------------------------------------------------------------------------- render
def frame_filter(info, fmt, bg, focus_x=0.5):
    if info['vertical']:      # 100%, full frame, never cropped; pad only if the aspect isn't exactly 9:16
        return f'scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:{bg}'
    if fmt == 'captioned':    # 120% in the middle band
        sw = int(W * 1.2) // 2 * 2
        return f'scale={sw}:-2,crop={W}:ih:(iw-{W})/2:0,pad={W}:{H}:0:(oh-ih)/2:{bg}'
    sh = H                    # full edit: 320% of the fit-to-width size, cropped on the speaker
    tall = max(sh, int(W / info["width"] * info["height"] * 3.2) // 2 * 2)   # footage wider than 16:9 still has to fill the frame's height
    left = f"'{focus_x}'" if isinstance(focus_x, str) else f'(iw-{W})*{focus_x}'   # a string is the speaker's path from follow.py
    return f'scale=-2:{tall},crop={W}:{sh}:{left}:(ih-{sh})/2'


def measure(ff, path):
    r = subprocess.run([ff, '-v', 'info', '-i', path, '-af', 'astats=metadata=0:measure_perchannel=none', '-vn', '-f', 'null', '-'], capture_output=True, text=True).stderr
    rms = re.search(r'RMS level dB:\s*(-?[\d.inf]+)', r); pk = re.search(r'Peak level dB:\s*(-?[\d.inf]+)', r)
    return (float(rms.group(1)) if rms else None), (float(pk.group(1)) if pk else None)


def prepare(spec_path):
    spec = json.load(open(spec_path)); base = os.path.dirname(os.path.abspath(spec_path))
    for k in ('source', 'words', 'out'):
        if not os.path.isabs(spec[k]): spec[k] = os.path.normpath(os.path.join(base, spec[k]))
    spec['brand'] = {**DEFAULT_BRAND, **spec.get('brand', {})}
    for k in ('title_font', 'caption_font', 'animation_font'):
        v = spec['brand'].get(k)
        if v and not os.path.isabs(v): spec['brand'][k] = os.path.normpath(os.path.join(base, v))
    words = load_words(spec)
    ranges = kept_ranges(words, *spec['range'], spec.get('tighten', True), spec['source'])
    if spec.get('whole'):                                      # AUTO EDITOR: a finished reel is kept from its first frame to its last, music and all
        ranges = [(snap(spec['range'][0]), snap(min(spec['range'][1], probe(spec['source'])['duration'])))]
    gfx = place_graphics(spec, words, ranges)
    if spec.get('hook'):                                       # AUTO EDITOR: The Fifth Horseman. Its words carry source times; move them to output time
        hk = spec['hook']; a0 = spec['range'][0]; dur = sum(b - a for a, b in ranges)
        for st in hk['stacks']: st['words'] = [[w[0], snap(map_time(max(a0, float(w[1])), ranges))] for w in st['words']]
        hk['stacks'] = [st for st in hk['stacks'] if st['words']]; hk['end'] = min(dur - .5, snap(map_time(float(hk['end']), ranges)))
        if not hk['stacks'] or hk['end'] < 1: spec['hook'] = None
    if spec.get('format') == 'captioned' and gfx:
        sys.exit('Captioned Clips have no graphics: use format "full"')
    return spec, words, ranges, gfx


def sweep_scratch(hours=6):
    """Clear working folders left by renders that were killed. The runner stops a render after an hour, so nothing this old is in use."""
    root = tempfile.gettempdir()
    for n in os.listdir(root):
        p = os.path.join(root, n)
        try:
            if re.fullmatch(r'(reel|reeltest)_[a-z0-9_]{8}', n) and os.path.isdir(p) and not os.path.islink(p) and time.time() - os.path.getmtime(p) > hours * 3600:
                shutil.rmtree(p, ignore_errors=True)
        except OSError: pass


def render(spec_path):
    sweep_scratch(); tmp = tempfile.mkdtemp(prefix='reel_')
    try: return render_in(spec_path, tmp)
    finally: shutil.rmtree(tmp, ignore_errors=True)      # the frames run to several GB a render


def render_in(spec_path, tmp):
    spec, words, ranges, gfx = prepare(spec_path)
    ff = tool('ffmpeg'); info = probe(spec['source']); brand = spec['brand']; fmt = spec.get('format', 'full')
    dur = snap(sum(b - a for a, b in ranges))
    os.makedirs(os.path.dirname(spec['out']) or '.', exist_ok=True)
    print(f'source {info["width"]}x{info["height"]} ({"vertical" if info["vertical"] else "horizontal"}, rotate {info["rotation"]}) · {fmt} · {len(ranges)} pieces · {dur:.2f}s')
    # 1. cut + join (10 ms audio fades at every cut), framed per the orientation rule
    bg = brand.get('background', '#000000').replace('#', '0x')
    fc = []
    # AUTO EDITOR: jump to just before the clip instead of reading the long video from its first frame. The seek lands on
    # the exact frame, so the cut is the same; the times below are counted from the jump.
    jump = float(max(0, int(ranges[0][0]) - 2)); reach = ranges[-1][1] - jump + 2
    for i, (a, b) in enumerate(ranges):
        fc.append(f'[0:v]trim={a - jump:.4f}:{b - jump:.4f},setpts=PTS-STARTPTS[v{i}]')
        fc.append(f'[0:a]atrim={a - jump:.4f}:{b - jump:.4f},asetpts=PTS-STARTPTS,afade=t=in:d=0.01,afade=t=out:st={max(0, b - a - 0.01):.4f}:d=0.01[a    focus = spec.get('focus_x', 0.5)
    if not info['vertical'] and fmt != 'captioned' and spec.get('follow', True) and 'focus_x' not in spec:
        import follow as follow_                                # AUTO EDITOR: horizontal footage is cropped on whoever is speaking
        found = follow_.follow(ff, spec['source'], ranges, W, jump, os.path.dirname(spec.get('words') or ''))
        if found: focus = found[0]; print(f'following the speaker · {len(found[1])} framings')
    if spec.get('bars') and not spec['bars'].get('full'):       # AUTO EDITOR: Black Bars. The footage sits in a band across the middle, whatever shape it came in
        import bars as bars_
        framing = bars_.filter_for(info, focus, bool(spec['bars'].get('square')))
    elif spec.get('bars'):     # AUTO EDITOR: Full Screen. The footage is framed as usual and the same title sits over it
        import bars as bars_
        framing = frame_filter(info, fmt, bg, focus)
    else:
        framing = frame_filter(info, fmt, bg, focus)
    if isinstance(focus, str):                                  # following the speaker: each piece is framed before it is joined, while it
        # still carries the video's own times, so the crop moves on the video's own frames and lands on the camera's cuts
        fc = [x.replace(',setpts=PTS-STARTPTS[v', f',{framing},setpts=PTS-STARTPTS[v') if x.startswith('[0:v]trim') else x for x in fc]
        fc.append(f'[vc]fps={FPS},setsar=1,format=yuv420p[vf]')
    else:
        fc.append(f'[vc]fps={FPS},{framing},setsar=1,format=yuv420p[vf]')e_filter(info, fmt, bg, spec.get('focus_x', 0.5))
    fc.append(f'[vc]fps={FPS},{framing},setsar=1,format=yuv420p[vf]')
    cut = os.path.join(tmp, 'cut.mov')
    run([ff, '-v', 'error', '-y', '-ss', f'{jump:.3f}', '-t', f'{reach:.3f}', '-i', spec['source'], '-filter_complex', ';'.join(fc), '-map', '[vf]', '-map', '[ac]',
         '-c:v', 'h264_videotoolbox', '-b:v', '45M', '-profile:v', 'high', '-c:a', 'pcm_s16le', '-ar', '48000', cut])
    # 2. static gain to about -16 dB RMS, peaks under -1 dB (no loudnorm)
    rms, pk = measure(ff, cut); gain = 0.0
    if rms is not None and rms > -90:
        gain = min(-16 - rms, -1.0 - pk)
    # 3. captions (clean-captions), title, graphics
    caps, items = cc.build_captions(words, ranges, brand.get('caption_font') and find_font(brand.get('caption_font')), int(brand.get('caption_size', 60)))
    ass = os.path.join(tmp, 'caps.ass'); write_ass(caps, [dict(g, t1=snap(g['t1'] - 5 / FPS)) for g in gfx if cl.mode_of(g) == 'full'], ass, brand)     # the paper has wiped off the caption by then
    inputs, chain, last = ['-i', cut], [], '0:v'
    if spec.get('hook'):       # AUTO EDITOR: the hook is typeset over the opening seconds, with the speaker cut out so the big words sit behind them
        import hook as hk_
        hk = spec['hook']; span = min(dur, hk['end'] + .24); fr, md, hd = (os.path.join(tmp, x) for x in ('hf', 'hm', 'hk')); os.makedirs(fr)
        run([ff, '-v', 'error', '-y', '-i', cut, '-t', f'{span:.3f}', '-start_number', '0', os.path.join(fr, '%04d.png')]); nf = len(os.listdir(fr))
        ok = matte_tool() and subprocess.run([matte_tool(), cut, '0', f'{nf / FPS:.4f}', md, str(FPS)], capture_output=True, text=True).returncode == 0
        if not ok: print('  no speaker cut-out, so the hook text sits above the speaker instead of behind')
        hk_.render(fr, md if ok else None, hk, brand, hd)
        inputs += ['-framerate', str(FPS), '-i', os.path.join(hd, '%04d.png')]; chain.append(f'[{last}][1:v]overlay=0:0:eof_action=pass[h0]'); last = 'h0'
    elif spec.get('bars'):     # AUTO EDITOR: the title stays in the top bar from the first frame to the last
        tp = os.path.join(tmp, 'title.png'); bars_.title_png(spec['bars'], tp)
        inputs += ['-loop', '1', '-t', f'{dur:.3f}', '-i', tp]; chain.append(f'[{last}][1:v]overlay=0:0[t0]'); last = 't0'
    elif spec.get('title'):      # AUTO EDITOR: a Full Edit may carry the on-screen title too, at the top of the safe area, clear of its graphics
        tp = os.path.join(tmp, 'title.png')
        if fmt != 'captioned':
            title_png(spec['title'], brand, tp, cl.SAFE_Y[0] + 110); until = min(5.0, dur)
        elif info['vertical']:   # first 5 s only, in the safe band below captions and faces
            title_png(spec['title'], brand, tp, cl.CAP_BAND[0] - 120); until = min(5.0, dur)      # AUTO EDITOR: just above the caption band
        else:                  # above the video band, whole clip
            title_png(spec['title'], brand, tp, int((H - W * 1.2 * 9 / 16) / 2 - 150)); until = dur
        inputs += ['-loop', '1', '-t', f'{dur:.3f}', '-i', tp]
        chain.append(f"[{last}][1:v]overlay=0:0:enable='lt(t,{until:.3f})'[t0]"); last = 't0'
    with ThreadPoolExecutor(4) as ex:
        list(ex.map(lambda kg: graphic_frames(kg[1], brand, os.path.join(tmp, f'g{kg[0]}')), enumerate(gfx)))
    for k, g in enumerate(gfx):
        d = os.path.join(tmp, f'g{k}')
        if cl.mode_of(g) == 'behind':                          # AUTO EDITOR: cut the speaker out of the big type, so it sits behind them
            from PIL import Image, ImageChops
            md = os.path.join(tmp, f'm{k}'); n = len(os.listdir(d))
            r = subprocess.run([matte_tool(), cut, f'{g["t0"]:.4f}', f'{n / FPS:.4f}', md, str(FPS)], capture_output=True, text=True)
            if r.returncode != 0 or len([x for x in os.listdir(md) if x.endswith('.png')]) < n:
                print('  no speaker cut-out for the type at %.1fs, so it was left out (%s)' % (g['t0'], (r.stderr or '').strip()[:120])); continue
            for i in range(n):
                fp = os.path.join(d, f'{i:04d}.png'); im = Image.open(fp).convert('RGBA'); mk = Image.open(os.path.join(md, f'{i:04d}.png')).convert('L').resize(im.size)
                im.putalpha(ImageChops.multiply(im.getchannel('A'), mk.point(lambda v: 255 - v))); im.save(fp, compress_level=1)
        idx = len([x for x in inputs if x == '-i'])
        inputs += ['-framerate', str(FPS), '-i', os.path.join(d, '%04d.png')]
        chain.append(f'[{idx}:v]format=rgba,setpts=PTS-STARTPTS+{g["t0"]:.4f}/TB[gp{k}];[{last}][gp{k}]overlay=0:0:eof_action=pass[gv{k}]'); last = f'gv{k}'
    fd = os.path.dirname(find_font(brand.get('caption_font')))
    esc = lambda p: p.replace('\\', '/').replace(':', r'\:').replace("'", r"\'")
    if spec.get('captions', True):
        chain.append(f"[{last}]ass='{esc(ass)}':fontsdir='{esc(fd)}',format=yuv420p[vout]")
    else:                      # AUTO EDITOR: captions are drawn afterwards, in the client's look
        chain.append(f'[{last}]format=yuv420p[vout]')
    events = sound_events(gfx) if spec.get('sound', True) and (cl.TIER >= 2 or (cl.TIER == 1 and cl.THEME.get('mat') == 'tile')) else []
    if events:                                                 # AUTO EDITOR: quiet sounds under the speech
        ai = len([x for x in inputs if x == '-i']); inputs += ['-i', mix_sound(ff, cut, gain, events, dur, tmp)]; amap = f'{ai}:a'
    else:
        chain.append(f'[0:a]volume={gain:.2f}dB[aout]'); amap = '[aout]'
    run([tool('ffmpeg'), '-v', 'error', '-y'] + inputs + ['-filter_complex', ';'.join(chain), '-map', '[vout]', '-map', amap,
         '-t', f'{dur:.3f}', '-r', str(FPS), '-c:v', 'h264_videotoolbox', '-b:v', '14M', '-profile:v', 'high', '-pix_fmt', 'yuv420p',
         '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-c:a', 'aac_at', '-b:a', '192k', '-movflags', '+faststart', spec['out']])
    json.dump({'ranges': ranges, 'duration': dur, 'captions': caps, 'graphics': [{**{k: g[k] for k in ('type', 't0', 't1', 'text') if k in g}, 'mode': cl.mode_of(g)} for g in gfx],
               'gain_db': round(gain, 2), 'sounds': len(events), 'hook_end': (spec.get('hook') or {}).get('end')}, open(spec['out'] + '.edit.json', 'w'), indent=1)
    print(f'wrote {spec["out"]}  (gain {gain:+.1f} dB)')
    return qa(spec_path)


# ----------------------------------------------------------------------------- QA
def liveliness(gfx, full, dur):
    """A Full Edit that is mostly bare talking head, all cut-aways, or one graphic repeated is a boring edit. Set "sparse": true in the spec to skip."""
    probs = []
    edges = [0.0] + [x for g in gfx for x in (g['t0'], g['t1'])] + [dur]
    for a, b in zip(edges[::2], edges[1::2]):
        if b - a > MAX_BARE: probs.append(f'nothing on screen from {a:.1f}s to {b:.1f}s: add a graphic there (max {MAX_BARE:.0f}s bare)')
    if len(gfx) >= 3 and len(full) > len(gfx) / 3: probs.append(f'{len(full)} of {len(gfx)} graphics are full cut-aways (max a third): switch some to "mode": "over" or "panel"')
    for x, y in zip(gfx, gfx[1:]):
        if x['type'] == y['type']: probs.append(f'two "{x["type"]}" graphics in a row at {x["t0"]:.1f}s and {y["t0"]:.1f}s: use a different type')
    if len(gfx) >= 6 and len({g['type'] for g in gfx}) < 5: probs.append('fewer than 5 different graphic types: vary them')
    return probs


def qa(spec_path):
    spec, words, ranges, gfx = prepare(spec_path); ff = tool('ffmpeg'); out = spec['out']
    dur = snap(sum(b - a for a, b in ranges)); probs = []
    o = probe(out)
    if (o['width'], o['height']) != (W, H): probs.append(f'output is {o["width"]}x{o["height"]}, not {W}x{H}')
    if abs(o['duration'] - dur) > 0.1: probs.append(f'output is {o["duration"]:.2f}s, expected {dur:.2f}s')
    caps, items = cc.build_captions(words, ranges)
    if spec.get('captions', True): probs += cc.qa(caps, items, dur)      # AUTO EDITOR: the Captioning Bot's engine has its own rules
    # speaker rule: open and close on the speaker; cut-aways >= 2 s apart and under half the edit. Overlays and panels keep the speaker on screen.
    full = [g for g in gfx if cl.mode_of(g) == 'full']
    for i, g in enumerate(gfx):
        if g['t1'] - g['t0'] > MAX_GFX + 1e-6: probs.append(f'graphic {i} ({g["type"]}) is {g["t1"] - g["t0"]:.1f}s (max {MAX_GFX})')
        if i and g['t0'] - gfx[i - 1]['t1'] < MIN_GAP - 1e-6: probs.append(f'graphics {i - 1} and {i} overlap or touch: drop one or start it on a later word')
        if g['t1'] - g['t0'] < MIN_GFX - 1e-6: probs.append(f'graphic {i} ({g["type"]}) only gets {g["t1"] - g["t0"]:.1f}s before the next one: drop one, or start it on an earlier word'); continue
        for k, p in enumerate(g['pops']):
            if p is not None and p > g['t1'] - g['t0'] - 0.5: probs.append(f'graphic {i} ({g["type"]}): item {k + 1} pops too late to read: make "dur" longer or split it')
    for x, y in zip(full, full[1:]):
        if y['t0'] - x['t1'] < MIN_SPEAKER_GAP - 1e-6: probs.append(f'only {y["t0"] - x["t1"]:.1f}s of speaker between cut-aways at {x["t0"]:.1f}s and {y["t0"]:.1f}s')
    if full and full[0]['t0'] < 1.0: probs.append('a cut-away starts before 1 s: open on the speaker')
    if full and full[-1]['t1'] > dur - 1.0: probs.append('a cut-away ends in the final second: close on the speaker')
    if sum(g['t1'] - g['t0'] for g in full) > dur / 2: probs.append('speaker is on screen less than half the edit')
    if spec.get('format', 'full') == 'full' and not spec.get('sparse'): probs += liveliness(gfx, full, dur)
    probs += [f'{what} at {t:.2f}s in the source: move the range or set "tighten": false' for t, what in clipped(spec['source'], ranges)]
    rms, pk = measure(ff, out)
    if rms is not None and not (-17.5 <= rms <= -14.5): probs.append(f'audio RMS {rms:.1f} dB (target about -16)')
    if pk is not None and pk > -0.9: probs.append(f'audio peak {pk:.1f} dB (keep under -1)')
    # frames to look at: start, middle, end, every caption change, every graphic
    qd = out + '_qa'; os.makedirs(qd, exist_ok=True)
    ts = sorted({0.0, dur / 2, max(0, dur - 0.05)} | {c[0] + 0.05 for c in caps} | {(g['t0'] + g['t1']) / 2 for g in gfx})
    for t in ts:
        subprocess.run([ff, '-v', 'error', '-y', '-ss', f'{t:.3f}', '-i', out, '-frames:v', '1', '-vf', 'scale=270:480', os.path.join(qd, f'{t:07.3f}.png')])
    rep = {'duration': dur, 'rms_db': rms, 'peak_db': pk, 'captions': len(caps), 'graphics': len(gfx), 'frames': qd, 'problems': probs}
    json.dump(rep, open(os.path.join(qd, 'qa.json'), 'w'), indent=1)
    print(f'QA: {"OK" if not probs else "PROBLEMS"} · {dur:.2f}s · RMS {rms} dB · peak {pk} dB · {len(ts)} frames in {qd}')
    for p in probs: print('  -', p)
    return 0 if not probs else 1


# ----------------------------------------------------------------------------- storyboard + transcript
def storyboard(spec_path):
    tmp = tempfile.mkdtemp(prefix='sb_')
    try: return storyboard_in(spec_path, tmp)
    finally: shutil.rmtree(tmp, ignore_errors=True)


def storyboard_in(spec_path, tmp):
    from PIL import Image, ImageDraw
    spec, words, ranges, gfx = prepare(spec_path); ff = tool('ffmpeg'); brand = spec['brand']
    caps, _ = cc.build_captions(words, ranges); info = probe(spec['source'])
    panels = []
    hook = os.path.join(tmp, 'hook.png')
    subprocess.run([ff, '-v', 'error', '-y', '-ss', f'{ranges[0][0] + 0.5:.3f}', '-i', spec['source'], '-frames:v', '1', '-vf', f'scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2', hook], check=True)
    panels.append((Image.open(hook).convert('RGB'), f'0:00 HOOK · "{caps[0][2]}"'))
    for k, g in enumerate(gfx):
        d = os.path.join(tmp, f'g{k}'); n = int(round((g['t1'] - g['t0']) * FPS))
        show = min((n - 1) / FPS - 0.3, max([1.5] + [x + 0.45 for x in g['pops'] if x is not None]))     # after everything has landed
        graphic_frames(g, brand, d, int(show * FPS)); bg = os.path.join(tmp, f'b{k}.png'); src_t = unmap_time(g['t0'] + show, ranges)
        subprocess.run([ff, '-v', 'error', '-y', '-ss', f'{src_t:.3f}', '-i', spec['source'], '-frames:v', '1', '-vf', frame_filter(info, 'full', 'black', spec.get('focus_x', 0.5)), bg], check=True)
        im = Image.open(bg).convert('RGBA'); im.alpha_composite(Image.open(os.path.join(d, f'{int(show * FPS):04d}.png'))); im = im.convert('RGB')
        cap = next((c[2] for c in caps if c[0] <= g['t0'] + show < c[1]), ''); cf = font(brand.get('caption_font'), int(brand.get('caption_size', 60))); dc = ImageDraw.Draw(im)
        if cl.mode_of(g) == 'full' and cap: hw = cf.getlength(cap) / 2 + 24; dc.rounded_rectangle([540 - hw, H * cc.CAP_Y - 48, 540 + hw, H * cc.CAP_Y + 48], 16, fill=(20, 20, 20))
        dc.text((540, H * cc.CAP_Y), cap, font=cf, fill='white', anchor='mm', stroke_width=0 if cl.mode_of(g) == 'full' else 2, stroke_fill='black')
        line = ' '.join(c[2] for c in caps if c[0] < g['t1'] and c[1] > g['t0'])
        panels.append((im, f'{g["t0"]:.1f}-{g["t1"]:.1f}s {g["type"].upper()} ({cl.mode_of(g)}) · "{line[:60]}"'))
    pw, ph, per = 270, 480, 6; rows = math.ceil(len(panels) / per); cell = ph + 116
    sheet = Image.new('RGB', (min(per, len(panels)) * (pw + 16) + 16, rows * cell + 16), 'white'); dr = ImageDraw.Draw(sheet); lf = font(None, 15)
    for i, (im, lab) in enumerate(panels):
        x, y = 16 + i % per * (pw + 16), 16 + i // per * cell; sheet.paste(im.resize((pw, ph), Image.LANCZOS), (x, y))
        for j in range(0, len(lab), 34): dr.text((x, y + ph + 8 + j // 34 * 20), lab[j:j + 34], font=lf, fill='black')
    out = spec['out'] + '_storyboard.png'; os.makedirs(os.path.dirname(out) or '.', exist_ok=True); sheet.save(out)
    print(f'storyboard: {out}\nlook: {cl.set_look(spec.get("look"))} · {len(gfx)} graphics · {sum(b - a for a, b in ranges):.1f}s after cuts')
    dur = snap(sum(b - a for a, b in ranges)); fixes = liveliness(gfx, [g for g in gfx if cl.mode_of(g) == 'full'], dur) if spec.get('format', 'full') == 'full' and not spec.get('sparse') else []
    for p in fixes: print('  fix before showing it -', p)
    return 0


def transcript(words_path, a=None, b=None):
    ws = [w for w in json.load(open(words_path)) if (a is None or w[0] >= a) and (b is None or w[0] <= b)]
    line, t0, n = [], None, 1
    for w in ws:
        if t0 is None: t0 = w[0]
        line.append(w[2])
        if re.search(r'[.?!]["\')]*$', w[2]):
            print(f'{n:3d}  {int(t0 // 60)}:{t0 % 60:05.2f}  {" ".join(line)}'); line, t0, n = [], None, n + 1
    if line: print(f'{n:3d}  {int(t0 // 60)}:{t0 % 60:05.2f}  {" ".join(line)}')
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest='cmd', required=True)
    p = sp.add_parser('probe'); p.add_argument('media')
    t = sp.add_parser('transcript'); t.add_argument('words'); t.add_argument('--from', dest='a', type=float); t.add_argument('--to', dest='b', type=float)
    for c in ('storyboard', 'render', 'qa'):
        sp.add_parser(c).add_argument('spec')
    a = ap.parse_args(argv)
    if a.cmd in ('storyboard', 'render', 'qa'):                # AUTO EDITOR: the look and tier this edit is drawn in
        try: cl.set_look(json.load(open(a.spec)).get('look'))
        except (OSError, ValueError): pass
    if a.cmd == 'probe':
        print(json.dumps(probe(a.media))); return 0
    if a.cmd == 'transcript':
        return transcript(a.words, a.a, a.b)
    return {'storyboard': storyboard, 'render': render, 'qa': qa}[a.cmd](a.spec)


if __name__ == '__main__':
    sys.exit(main())
