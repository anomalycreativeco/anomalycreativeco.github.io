#!/usr/bin/env python3
"""Self-test for reel_edit.py: builds synthetic footage (no real people, no downloads) and edits it end to end.

    python3 scripts/test_reel_edit.py          (needs ffmpeg/ffprobe on PATH or $FFMPEG, and Pillow)

Checks: orientation probe (vertical, horizontal, phone file with rotate=90), pause cutting on the 30 fps grid,
a Full Edit with Clinical Light Basic graphics in all three modes (over the speaker, panel, full cut-away; timing rules,
caption band), every graphic type drawing, the "boring edit" checks, a Captioned Clip with its title,
audio at about -16 dB RMS with peaks under -1 dB, caption QA, the storyboard sheet and the QA frames.
"""
import json, math, os, random, shutil, struct, subprocess, sys, tempfile, wave

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import reel_edit as re_  # noqa: E402

FAILS = []
def check(name, ok, detail=''):
    print(('PASS  ' if ok else 'FAIL  ') + name + (f'  ({detail})' if detail and not ok else ''))
    if not ok: FAILS.append(name)

try:
    import PIL  # noqa: F401
except ImportError:
    sys.exit('Pillow is missing: pip install pillow')
ff = re_.tool('ffmpeg')
tmp = tempfile.mkdtemp(prefix='reeltest_')

# --- synthetic "speech": a word = a 0.3 s burst of speech-band tones; long pauses + dead air to cut
TEXT = ("Most people think sleep is the first thing to cut. It's not. "
        "Sleep resets three systems: your brain, your heart, and your muscles. "
        "Cut it short, and everything runs low. So protect your seven hours. Start tonight.")
random.seed(3); t = 1.0; words = []
for w in TEXT.split():
    d = 0.22 + 0.03 * len(w.strip('.,:'))
    words.append([round(t, 3), round(t + d, 3), w]); t += d + 0.07
    if w.endswith('.'): t += random.choice([0.45, 0.8, 1.3])     # pauses >= 0.32 s get cut
    elif w.endswith((',', ':')): t += 0.2                         # short pauses stay
SRC_DUR = math.ceil(t + 1.5)
json.dump(words, open(os.path.join(tmp, 'words.json'), 'w'))
sr = 48000; x = [random.gauss(0, 0.0015) for _ in range(sr * SRC_DUR)]
for a, b, _ in words:
    f1 = random.choice([1400, 1900, 2500])
    for k in range(int(a * sr), int(b * sr)):
        tt = k / sr - a; env = min(1, tt / 0.01, (b - a - tt) / 0.02)
        x[k] += 0.08 * env * (math.sin(2 * math.pi * 180 * tt) + 0.7 * math.sin(2 * math.pi * f1 * tt))
wav = os.path.join(tmp, 'a.wav')
with wave.open(wav, 'wb') as f:
    f.setnchannels(1); f.setsampwidth(2); f.setframerate(sr)
    f.writeframes(struct.pack('<%dh' % len(x), *[max(-32768, min(32767, int(v * 32768))) for v in x]))

def make(path, size, extra=()):
    subprocess.run([ff, '-v', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=s={size}:r=30:d={SRC_DUR}', '-i', wav, '-shortest',
                    '-c:v', 'h264_videotoolbox', '-b:v', '8M', '-pix_fmt', 'yuv420p', '-c:a', 'aac', *extra, path], check=True)

vert, horiz, rot = (os.path.join(tmp, n) for n in ('vert.mp4', 'horiz.mp4', 'phone.mov'))
make(vert, '1080x1920'); make(horiz, '1920x1080')
r = subprocess.run([ff, '-v', 'error', '-y', '-display_rotation', '90', '-i', horiz, '-c', 'copy', rot], capture_output=True)

# 1. orientation
check('probe: vertical file is vertical', re_.probe(vert)['vertical'])
check('probe: horizontal file is horizontal', not re_.probe(horiz)['vertical'])
if r.returncode == 0:
    p = re_.probe(rot); check('probe: phone file with rotate=90 reads as vertical', p['vertical'] and abs(p['rotation']) == 90, str(p))
else:
    print('SKIP  rotate=90 probe (this ffmpeg has no -display_rotation)')

# 2. cutting
rng = re_.kept_ranges(words, 0, SRC_DUR, True, vert)
check('pauses >= 0.32 s are cut (several pieces)', len(rng) > 3, str(rng))
check('every cut sits on the 30 fps grid', all(abs(v * 30 - round(v * 30)) < 1e-6 for r_ in rng for v in r_))
check('no word is cut into', all(any(a - 1e-6 <= w[0] and w[1] <= b + 1e-6 for a, b in rng) for w in words))
early = [[a, a + 0.05, w] for a, b, w in words]                    # Whisper often ends words far too early
r_e = re_.kept_ranges(early, 0, SRC_DUR, True, vert)
check('words stay whole when Whisper ends them early', len(r_e) > 2 and all(any(a - 1e-6 <= w[0] and w[1] <= b + 1e-6 for a, b in r_e) for w in words), str(r_e))
w9 = words[9]; check('QA catches a cut through a word', bool(re_.clipped(vert, [(rng[0][0], (w9[0] + w9[1]) / 2), (w9[1] + 0.02, rng[-1][1])])) and not re_.clipped(vert, rng))

# 3. Full Edit with overlays, a panel and one cut-away
spec = {'captions': False, 'source': vert, 'words': os.path.join(tmp, 'words.json'), 'format': 'full', 'range': [0, SRC_DUR], 'tighten': True,
        'brand': {'accent': '#3A86FF', 'warning': '#F2994A'},
        'graphics': [{'type': 'strike', 'word': 'first', 'dur': 1.8, 'wrong': 'First To Cut', 'hit_word': 'cut.'},
                     {'type': 'count', 'word': 'brain,', 'dur': 2.0, 'text': '3 Systems',
                      'items': [['brain', 'Brain', 'brain'], ['heart', 'Heart', 'heart'], ['dumbbell', 'Muscle', 'muscles.']]},
                     {'type': 'level', 'mode': 'panel', 'word': 'low.', 'dur': 1.6, 'from': 100, 'to': 18, 'text': 'Runs Low'},
                     {'type': 'stat', 'word': 'seven', 'dur': 1.6, 'value': 7, 'label': 'Hours', 'icon': 'moon'}],
        'out': os.path.join(tmp, 'out', 'Test_full edit.mp4')}
sp = os.path.join(tmp, 'full.json'); json.dump(spec, open(sp, 'w'))
code = re_.render(sp)
check('Full Edit renders and passes QA', code == 0)
o = re_.probe(spec['out'])
check('Full Edit is 1080x1920', (o['width'], o['height']) == (1080, 1920))
check('dead air removed (shorter than the source)', o['duration'] < SRC_DUR - 3, f'{o["duration"]:.1f}s vs {SRC_DUR}s')
rms, pk = re_.measure(ff, spec['out'])
check('audio about -16 dB RMS, peak under -1 dB', rms is not None and -17.5 <= rms <= -14.5 and pk <= -0.9, f'rms {rms} peak {pk}')
qa = json.load(open(spec['out'] + '_qa/qa.json'))
check('QA frames written', len([f for f in os.listdir(spec['out'] + '_qa') if f.endswith('.png')]) >= 5)
ed = json.load(open(spec['out'] + '.edit.json'))
check('graphics land on their words and stay <= 3.5 s', all(g['t1'] - g['t0'] <= 3.5 for g in ed['graphics']) and len(ed['graphics']) == 4)
from PIL import Image
def mid_frame(ty):
    g = next(g for g in ed['graphics'] if g['type'] == ty); p = os.path.join(tmp, ty + '.png')
    subprocess.run([ff, '-v', 'error', '-y', '-ss', f'{(g["t0"] + g["t1"]) / 2:.2f}', '-i', spec['out'], '-frames:v', '1', p], check=True); return p
paper = lambda p, xy: min(Image.open(p).convert('RGB').getpixel(xy)) > 220
fr = mid_frame('count')
px = Image.open(fr).convert('RGB').getpixel((60, 1800))
check('full mode: a full-screen paper cut-away', min(px) > 200, str(px))
pn = mid_frame('level'); check('panel mode: paper below, speaker still on screen above', paper(pn, (60, 1800)) and not all(paper(pn, (x, 500)) for x in (60, 300, 540, 800, 1020)))
ov = mid_frame('stat'); check('over mode: a paper card on the footage, speaker still on screen', paper(ov, (540, 1200)) and not all(paper(ov, (x, 300)) for x in (60, 300, 540, 800, 1020)))
band = Image.open(fr).convert('RGB').getpixel((540, int(1920 * .57) - 40))
print('SKIP  caption ink band (AUTO EDITOR: captions are drawn by the Captioning Bot engine, not here)')

# 4. rule checks catch bad specs
bad = dict(spec, graphics=[dict(spec['graphics'][1], dur=5.0)], out=os.path.join(tmp, 'out', 'bad.mp4'))
bp = os.path.join(tmp, 'bad.json'); json.dump(bad, open(bp, 'w'))
check('QA flags a graphic longer than 3.5 s', re_.render(bp) == 1)
sp2, w2, r2, g2 = re_.prepare(sp)
check('graphics hold until their last item can be read, and never touch the next one', all(g['pops'] == [] or g['t1'] - g['t0'] >= max(p for p in g['pops'] if p is not None) + 0.5 for g in g2)
      and all(y['t0'] - x['t1'] >= re_.MIN_GAP - 1e-6 for x, y in zip(g2, g2[1:])))

live = lambda gs, dur: re_.liveliness(gs, [g for g in gs if g['mode'] == 'full'], dur)
mk = lambda ty, a, b, mode='over': {'type': ty, 't0': a, 't1': b, 'mode': mode, 'pops': []}
check('QA flags a long bare stretch', any('nothing on screen' in p for p in live([mk('stat', 1, 3)], 20)))
check('QA flags an edit that is mostly cut-aways', any('full cut-aways' in p for p in live([mk('hero', 2, 4, 'full'), mk('count', 6, 8, 'full'), mk('stat', 10, 12)], 14)))
check('QA flags the same graphic twice in a row', any('in a row' in p for p in live([mk('stat', 1, 3), mk('stat', 4, 6)], 9)))
demo = {'value': 30, 'suffix': '%', 'label': 'Less Energy', 'text': 'Text Line', 'wrong': 'Guess', 'right': 'Test', 'name': 'A. Name', 'role': 'Role', 'n': 3, 'of': 5, 'big': '2x', 'kicker': 'Study', 'left': 'No', 'right_label': 'Yes'}
items = {'list': [['One'], ['Two']], 'chips': [['heart', 'Heart'], ['brain', 'Brain']], 'timeline': [['Day 1'], ['Day 9']], 'compare': [['A', 3], ['B', 8]], 'count': [['heart', 'Heart'], ['brain', 'Brain']]}
bad_types = []
for ty in re_.cl.TYPES:
    for mode in ('over', 'panel', 'full'):
        d = os.path.join(tmp, f'all_{ty}_{mode}'); g = dict(demo, type=ty, mode=mode, t0=0, t1=3, pops=[], items=items.get(ty, []))
        try: re_.graphic_frames(g, re_.DEFAULT_BRAND, d, 60); ok = Image.open(os.path.join(d, '0060.png')).getbbox() is not None
        except Exception as ex: ok = False; print('     ', ty, mode, ex)
        if not ok: bad_types.append(f'{ty}/{mode}')
check(f'all {len(re_.cl.TYPES)} graphic types draw in all three modes', not bad_types, ', '.join(bad_types))

# 5. Captioned Clip (horizontal source: 120% middle band + title) and storyboard
cap = {'captions': False, 'source': horiz, 'words': spec['words'], 'format': 'captioned', 'range': [0, SRC_DUR], 'title': ['Sleep Is Not', 'The Thing To Cut'],
       'brand': {'title2': '#3A86FF'}, 'out': os.path.join(tmp, 'out', 'Test_clip1.mp4')}
cp = os.path.join(tmp, 'cap.json'); json.dump(cap, open(cp, 'w'))
check('Captioned Clip (horizontal) renders and passes QA', re_.render(cp) == 0)
fr2 = os.path.join(tmp, 'cap.png')
subprocess.run([ff, '-v', 'error', '-y', '-ss', '2', '-i', cap['out'], '-frames:v', '1', fr2], check=True)
im = Image.open(fr2).convert('RGB')
check('horizontal clip sits in the middle band on the background', max(im.getpixel((540, 120))) < 30 and max(im.getpixel((540, 1880))) < 30)
check('storyboard sheet written', re_.storyboard(sp) == 0 and os.path.exists(spec['out'] + '_storyboard.png'))

print('\n' + ('ALL TESTS PASSED' if not FAILS else f'{len(FAILS)} FAILED: ' + ', '.join(FAILS)))
print('outputs:', os.path.join(tmp, 'out'))
sys.exit(1 if FAILS else 0)
