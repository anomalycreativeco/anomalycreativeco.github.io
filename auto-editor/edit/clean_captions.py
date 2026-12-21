#!/usr/bin/env python3
"""clean_captions.py: the caption system, as one standalone script.

Plain white captions, 3-5 words on ONE line, each starting on its first word's real onset, back to back
with no gaps or overlaps, never ending on a weak word (a / an / the / to / of / and), profanity censored in
the TEXT only (the audio is never touched).

Needs only Python 3.8+. Optional extras:
  * whisper.cpp (whisper-cli + a ggml model) for `transcribe`
  * ffmpeg for `transcribe` (audio extraction) and `burn` (needs libass, most builds have it)
  * Pillow, to measure one-line width in real pixels with your caption font (else a character count is used)

Commands
  transcribe MEDIA --out words.json [--start S --end E] [--name Name ...] [--fix Wrong=Right ...] [--no-snap]
  build      words.json --out caps.json [--start S --end E] [--font F.ttf] [--srt caps.srt] [--ass caps.ass]
  burn       MEDIA caps.ass --out OUT.mp4 [--start S --end E]
  qa         caps.json words.json [--start S --end E]

words.json is [[start, end, "word"], ...] in seconds, in the media's own timeline. caps.json is
[[start, end, "text"], ...] in output time (0 = --start).

Where it comes from: whisper.cpp large-v3-turbo with DTW token timestamps (`-ojf -nfa --dtw large.v3.turbo`).
DTW word starts run ~0.1-0.4 s LATE, worst under music, so captions would lag the voice. Each start is
snapped onto the real speech onset: the first/last >10 dB rise in the 1-4 kHz band (see snap_onsets).
"""
import argparse, json, math, os, re, shutil, struct, subprocess, sys, tempfile, wave

W, H, FPS = 1080, 1920, 30          # 9:16 vertical
CAP_Y = 0.717                       # caption centre, fraction of frame height (AUTO EDITOR: Anomaly's safe-zone caption band, 67 to 76 percent)
CAP_SIZE = 60                       # px, ONE fixed size for every caption (regroup words, never shrink)
CAP_MAXW = 940                      # px, max one-line width
CHAR_LIMIT = 24                     # fallback one-line limit when Pillow/font aren't available

WEAK = set('a an the to of and or but with that this is in on at for are was be by as from your our my his her '
           'their it its so if than then like we you i'.split())
NEVER_END = {'a', 'an', 'the', 'to', 'of', 'and'}
FILLERS = {'um', 'uh', 'erm', 'uhm'}

# Censor in text only. Root -> censored root, matched case-insensitively inside words.
# '^' roots only match at the start of a word, so "Dickens" and "Scunthorpe" stay clean.
PROFANITY = {'motherfuck': 'motherf*ck', 'fuck': 'f*ck', 'shit': 'sh*t', 'bitch': 'b*tch', 'asshole': 'a**hole',
             '^cunt': 'c*nt', '^dick': 'd*ck', '^pussy': 'p*ssy', '^bastard': 'b*stard', 'goddamn': 'godd*mn'}
SHORT_OK = re.compile(r'^dick(ens|inson|son|ey)', re.I)

# A short punctuated prompt makes Whisper emit punctuation + capitals, which the sentence-end breaks need.
PROMPT = "Hi, welcome back. Today, we're talking about health, science, and the research."


def bare(w):
    return re.sub(r'[^a-z]', '', w.lower())


def censor(word):
    out = word
    for bad, good in PROFANITY.items():
        if bad.startswith('^'):
            if SHORT_OK.match(re.sub(r'^[^a-zA-Z]+', '', out)):
                continue
            bad = r'(?<![a-z])' + bad[1:]

        def rep(m, good=good):
            s = m.group(0)
            return ''.join(g.upper() if c.isupper() else g for c, g in zip(s, good))
        out = re.sub(bad, rep, out, flags=re.I)
    return out


def snap(t):
    return round(t * FPS) / FPS


# ----------------------------------------------------------------------------- audio: 1-4 kHz band energy
def _biquad(x, kind, f, sr, q=0.7071):
    """RBJ biquad (same 2-pole Butterworth as ffmpeg highpass/lowpass)."""
    w0 = 2 * math.pi * f / sr; cw = math.cos(w0); al = math.sin(w0) / (2 * q)
    if kind == 'hp':
        b0, b1, b2 = (1 + cw) / 2, -(1 + cw), (1 + cw) / 2
    else:
        b0, b1, b2 = (1 - cw) / 2, 1 - cw, (1 - cw) / 2
    a0, a1, a2 = 1 + al, -2 * cw, 1 - al
    b0, b1, b2, a1, a2 = b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0
    y = [0.0] * len(x); x1 = x2 = y1 = y2 = 0.0
    for i, v in enumerate(x):
        o = b0 * v + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        x2, x1, y2, y1 = x1, v, y1, o
        y[i] = o
    return y


def read_wav_mono16k(path):
    with wave.open(path, 'rb') as w:
        if w.getsampwidth() != 2 or w.getframerate() != 16000 or w.getnchannels() != 1:
            raise ValueError('need 16 kHz mono 16-bit WAV (transcribe makes one with ffmpeg)')
        raw = w.readframes(w.getnframes())
    return [s / 32768 for s in struct.unpack('<%dh' % (len(raw) // 2), raw)]


def band_energy(samples, sr=16000):
    """1-4 kHz energy in 10 ms frames (dBFS), lightly smoothed."""
    b = samples
    for kind, f in (('hp', 1000), ('hp', 1000), ('lp', 4000), ('lp', 4000)):
        b = _biquad(b, kind, f, sr)
    hop = sr // 100; n = len(b) // hop
    e = [20 * math.log10(math.sqrt(sum(v * v for v in b[k * hop:(k + 1) * hop]) / hop) + 1e-7) for k in range(n)]
    return [(e[max(k - 1, 0)] + e[k] + e[min(k + 1, n - 1)]) / 3 for k in range(n)]


def snap_onsets(rows, e):
    """rows: [[dtw, offset_from, segment_id], ...] in wav time (s). Returns snapped starts (never later than DTW).

    Per Whisper segment, decide whether its offsets can be trusted: every word's offset sits 0-0.6 s before
    its DTW time, the mean gap is <= 0.35 s, and the offsets aren't lumped together.
      trusted   -> first band onset in [offset - 0.1, min(DTW, offset + 0.25)], else the offset
      untrusted (or trusted landing > 0.5 s before DTW) -> last band onset in [DTW - 0.35, DTW + 0.02], else DTW - 0.1
    An onset = a >10 dB rise over 30 ms in the 1-4 kHz band, landing above -40 dBFS.
    """
    def onsets(a, z):
        ks = range(max(1, int(a * 100)), min(len(e) - 4, int(z * 100)) + 1)
        return [(k + 2) / 100 for k in ks
                if e[k + 3] - e[k] > 10 and e[k + 3] > -40 and not (e[k + 2] - e[k - 1] > 10 and e[k + 2] > -40)]
    segs = {}
    for dtw, off, sid in rows:
        segs.setdefault(sid, []).append((dtw, off))

    def trusted(v):
        gaps = [d - o for d, o in v]; offs = [o for _, o in v]
        lumped = any(b - a < .03 for a, b in zip(offs, offs[1:]))
        return all(-.05 <= g <= .6 for g in gaps) and sum(gaps) / len(gaps) <= .35 and not lumped
    ok = {sid: trusted(v) for sid, v in segs.items()}
    out, prev = [], -1.0
    for dtw, off, sid in rows:
        st = None
        if ok[sid]:
            c = onsets(max(prev + .06, off - .1), max(prev + .1, min(dtw, off + .25)))
            st = c[0] if c else off
            if st < dtw - .5:
                st = None
        if st is None:
            c = onsets(max(prev + .06, dtw - .35), dtw + .02)
            st = c[-1] if c else dtw - .1
        st = max(prev + .03, min(st, dtw))
        out.append(round(st, 3)); prev = st
    return out


# ----------------------------------------------------------------------------- transcription (whisper.cpp)
def tool(name, env):
    p = os.environ.get(env) or shutil.which(name)
    if not p:
        sys.exit(f'{name} not found: put it on PATH or set {env}=/path/to/{name}')
    return p


def transcribe(media, start, end, out, names=(), fixes=None, do_snap=True, model=None):
    ffmpeg = tool('ffmpeg', 'FFMPEG'); whisper = tool('whisper-cli', 'WHISPER_CLI')
    model = model or os.environ.get('WHISPER_MODEL')
    if not model or not os.path.exists(model):
        sys.exit('set WHISPER_MODEL=/path/to/ggml-large-v3-turbo.bin (or pass --model)')
    tmp = tempfile.mkdtemp(); wav = os.path.join(tmp, 'a.wav')
    cut = ['-ss', f'{start:.3f}'] + (['-t', f'{end - start:.3f}'] if end else [])
    subprocess.run([ffmpeg, '-v', 'error', '-y'] + cut + ['-i', media, '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', wav], check=True)
    prompt = PROMPT + (' ' + ', '.join(names) + '.' if names else '')
    subprocess.run([whisper, '-m', model, '-f', wav, '-l', 'en', '-ojf', '-of', os.path.join(tmp, 'o'), '-np', '-nfa',
                    '--dtw', 'large.v3.turbo', '--prompt', prompt], check=True, capture_output=True)
    d = json.load(open(os.path.join(tmp, 'o.json')))
    words, offs = [], []
    for si, seg in enumerate(d['transcription']):
        for t in seg['tokens']:
            tx = t['text']
            if tx.startswith('[_') or not tx.strip():
                continue
            ts = (t['t_dtw'] if t['t_dtw'] >= 0 else t['offsets']['from'] / 10) / 100
            te = t['offsets']['to'] / 1000
            if tx.startswith(' ') or not words:           # a new word
                words.append([start + ts, start + max(te, ts + 0.05), tx.strip()])
                offs.append((t['offsets']['from'] / 1000, si))
            else:                                         # token continues the word ("Coca" + "-Cola")
                words[-1][2] += tx
                words[-1][1] = max(words[-1][1], start + te)
    if do_snap and words:
        st = snap_onsets([[w[0] - start, o, si] for w, (o, si) in zip(words, offs)], band_energy(read_wav_mono16k(wav)))
        for w, s_ in zip(words, st):
            w[0] = start + s_
    for i in range(len(words) - 1):
        words[i][1] = min(max(words[i][1], words[i][0] + 0.05), max(words[i + 1][0], words[i][0] + 0.05))
    for w in words:
        for bad, good in (fixes or {}).items():
            w[2] = re.sub(re.escape(bad), good, w[2], flags=re.I)
    json.dump([[round(a, 3), round(b, 3), t] for a, b, t in words], open(out, 'w'), indent=0)
    return words


# ----------------------------------------------------------------------------- grouping
def caption_groups_words(items, dur, lo=3, hi=5, width=None):
    """items: [(t_out, word)] in output time. Returns [[start, end, text]] covering 0..dur.

    Dynamic programming over the word stream: 3-5 word chunks, prefer breaks at sentence ends and commas,
    never end on a/an/the/to/of/and, avoid running across a sentence end, keep each chunk on one line."""
    n = len(items)
    if n == 0:
        return []
    txt = [w for _, w in items]
    ws = [re.sub(r'["\'\u201c\u201d\u2019)\]]+$', '', w) for w in txt]   # 'branches."' still ends a sentence

    def weak(w):
        return bare(w) in WEAK and not re.search(r'[.,:;?!]$', w)

    def cost(i, j):                       # chunk = words i..j-1
        c = 0.0; last = ws[j - 1]; size = j - i
        if re.search(r'[.?!]$', last): c -= 4
        elif re.search(r'[,:;]$', last): c -= 2
        elif bare(last) in NEVER_END: c += 60
        elif weak(last): c += 6
        for k in range(i, j - 1):         # a sentence ending inside the chunk
            if re.search(r'[.?!]$', ws[k]): c += 7
            elif re.search(r'[,:;]$', ws[k]): c += 1.5
        c += abs(size - 4) * 0.6          # 4 words is the sweet spot
        if size < lo: c += 20             # 2-word chunk only as a last resort
        if j < n and re.search(r'[.,:;?!]$', ws[j]) and not re.search(r'[.,:;?!]$', last): c += 3.5
        if width:
            over = width(' '.join(txt[i:j])) - CAP_MAXW
            if over > 0: c += 200 + over
        else:
            ch = len(' '.join(ws[i:j]))
            if ch > CHAR_LIMIT: c += (ch - CHAR_LIMIT) * 2.5
        t0 = items[i][0]; t1 = items[j][0] if j < n else dur
        if t1 - t0 < 0.7: c += 3          # would flash by
        if t1 - t0 < 0.6: c += 8
        return c

    INF = 1e9; best = [INF] * (n + 1); prev = [-1] * (n + 1); best[0] = 0
    for j in range(1, n + 1):
        for size in range(max(lo - 1, 1), hi + 1):
            i = j - size
            if i < 0 or best[i] >= INF: continue
            v = best[i] + cost(i, j)
            if v < best[j]: best[j] = v; prev[j] = i
        if best[j] >= INF and j == n:     # too few words at the end: allow one short chunk
            for size in range(1, lo):
                i = j - size
                if i >= 0 and best[i] < INF:
                    v = best[i] + cost(i, j) + 5
                    if v < best[j]: best[j] = v; prev[j] = i
    if best[n] >= INF:
        return [[0.0, dur, ' '.join(txt)]]
    cuts = []; j = n
    while j > 0: cuts.append((prev[j], j)); j = prev[j]
    cuts.reverse()
    out = [[items[i][0], None, ' '.join(txt[i:j])] for i, j in cuts]
    out[0][0] = 0.0
    for k in range(len(out)):
        out[k][1] = out[k + 1][0] if k + 1 < len(out) else dur
    return out


def words_to_items(words, ranges):
    """words: [[t0, t1, word]] in source time; ranges: [(a, b)] kept source ranges in order.
    Returns [(t_out, word)] in output time: fillers dropped, stutters ("the the") removed, text censored."""
    def map_time(t):
        acc = 0.0
        for a, b in ranges:
            if t < a: return acc
            if t <= b: return acc + t - a
            acc += b - a
        return acc
    items = []; last = -1.0
    for t0, t1, w in words:
        mid = (t0 + t1) / 2
        if not any(a - 0.02 <= mid <= b + 0.02 for a, b in ranges): continue
        if bare(w) in FILLERS: continue
        if items and bare(w) == bare(items[-1][1]) and bare(w) in WEAK: continue
        t = max(map_time(t0), last + 0.02); last = t
        items.append((t, censor(w)))
    return items


def width_fn(font_path, size=CAP_SIZE):
    if not font_path:
        return None
    try:
        from PIL import ImageFont
        return ImageFont.truetype(font_path, size).getlength
    except Exception as ex:
        print(f'(Pillow/font unavailable: {ex}; using a {CHAR_LIMIT}-character line limit)', file=sys.stderr)
        return None


def build_captions(words, ranges, font_path=None, size=CAP_SIZE):
    """Returns (caps, items). caps: [[start, end, text]] in output time, snapped to the 30 fps grid."""
    dur = sum(b - a for a, b in ranges)
    items = words_to_items(words, ranges)
    caps = caption_groups_words(items, dur, width=width_fn(font_path, size))
    if not caps:
        return [], items
    for c in caps: c[0] = snap(c[0])
    caps[0][0] = 0.0
    for k in range(len(caps)): caps[k][1] = caps[k + 1][0] if k + 1 < len(caps) else snap(dur)
    caps = [c for c in caps if c[1] - c[0] > 1e-6]
    return caps, items


# ----------------------------------------------------------------------------- QA
def qa(caps, items, dur):
    probs = []
    if not caps:
        return ['no captions']
    if abs(caps[0][0]) > 1e-6: probs.append('first caption does not start on frame 0')
    if abs(caps[-1][1] - snap(dur)) > 1e-6: probs.append(f'last caption ends at {caps[-1][1]:.3f}, video ends {dur:.3f}')
    for i in range(len(caps) - 1):
        if abs(caps[i][1] - caps[i + 1][0]) > 1e-6: probs.append(f'gap/overlap between captions {i} and {i + 1}')
    frames = {round(snap(t) * FPS) for t, _ in items}
    for i, (a, b, t) in enumerate(caps):
        n = len(t.split())
        if not 3 <= n <= 5 and not (i == len(caps) - 1 or len(items) < 3):
            probs.append(f'caption {i} has {n} words: "{t}"')
        if '\n' in t: probs.append(f'caption {i} has two lines')
        if i > 0 and round(a * FPS) not in frames: probs.append(f'caption {i} "{t}" starts at {a:.3f}, not on a word')
        if any(censor(w) != w for w in t.split()): probs.append(f'uncensored word in "{t}"')
        last = t.split()[-1]
        if bare(last) in NEVER_END and not re.search(r'[.?!]["\'\u201d\u2019)\]]*$', last) and i < len(caps) - 1:
            probs.append(f'caption {i} "{t}" ends on a weak word')
        if b - a < 0.6: probs.append(f'caption {i} "{t}" is on screen only {b - a:.2f}s (flashes)')
    return probs


# ----------------------------------------------------------------------------- export
def ts_srt(t):
    ms = int(round(t * 1000)); return f'{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}'


def ts_ass(t):
    cs = int(round(t * 100)); return f'{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}'


def write_srt(caps, path):
    with open(path, 'w') as f:
        for i, (a, b, t) in enumerate(caps, 1):
            f.write(f'{i}\n{ts_srt(a)} --> {ts_srt(b)}\n{t}\n\n')


def write_ass(caps, path, font_name='Inter Tight', size=CAP_SIZE):
    """White text, soft dark shadow (blurred translucent outline + offset shadow), never wraps, ~57% down."""
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font_name},{size},&H00FFFFFF,&H00FFFFFF,&H70000000,&H60000000,0,0,0,0,100,100,0,0,1,3,3,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    with open(path, 'w') as f:
        f.write(head)
        for a, b, t in caps:
            f.write(f'Dialogue: 0,{ts_ass(a)},{ts_ass(b)},Cap,,0,0,0,,{{\\pos({W // 2},{int(H * CAP_Y)})\\blur4}}{t}\n')


def burn(media, ass, out, start=0.0, end=None):
    ffmpeg = tool('ffmpeg', 'FFMPEG')
    cut = ['-ss', f'{start:.3f}'] + (['-t', f'{end - start:.3f}'] if end else [])
    esc = ass.replace('\\', '/').replace(':', r'\:').replace("'", r"\'")
    vf = (f'fps={FPS},scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:black,'
          f'setsar=1,ass=\'{esc}\',format=yuv420p')
    subprocess.run([ffmpeg, '-v', 'error', '-y'] + cut + ['-i', media, '-vf', vf, '-map', '0:v', '-map', '0:a?',
                    '-c:v', 'libx264', '-crf', '19', '-c:a', 'aac', '-b:a', '192k', '-movflags', '+faststart', out], check=True)


# ----------------------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    t = sub.add_parser('transcribe'); t.add_argument('media'); t.add_argument('--out', required=True)
    t.add_argument('--start', type=float, default=0); t.add_argument('--end', type=float)
    t.add_argument('--name', action='append', default=[]); t.add_argument('--fix', action='append', default=[])
    t.add_argument('--no-snap', action='store_true'); t.add_argument('--model')
    b = sub.add_parser('build'); b.add_argument('words'); b.add_argument('--out', required=True)
    b.add_argument('--start', type=float); b.add_argument('--end', type=float)
    b.add_argument('--font'); b.add_argument('--font-name', default='Inter Tight'); b.add_argument('--srt'); b.add_argument('--ass')
    u = sub.add_parser('burn'); u.add_argument('media'); u.add_argument('ass'); u.add_argument('--out', required=True)
    u.add_argument('--start', type=float, default=0); u.add_argument('--end', type=float)
    q = sub.add_parser('qa'); q.add_argument('caps'); q.add_argument('words')
    q.add_argument('--start', type=float); q.add_argument('--end', type=float)
    a = ap.parse_args(argv)

    if a.cmd == 'transcribe':
        ws = transcribe(a.media, a.start, a.end, a.out, a.name, dict(f.split('=', 1) for f in a.fix), not a.no_snap, a.model)
        print(' '.join(w[2] for w in ws)); return 0
    if a.cmd == 'burn':
        burn(a.media, a.ass, a.out, a.start, a.end); print('wrote', a.out); return 0

    words = json.load(open(a.words))
    start = a.start if a.start is not None else (words[0][0] - 0.08 if words else 0)
    start = max(0.0, start)
    end = a.end if a.end is not None else (words[-1][1] + 0.25 if words else 0)
    if a.cmd == 'build':
        caps, items = build_captions(words, [(start, end)], a.font)
        json.dump(caps, open(a.out, 'w'), indent=1)
        if a.srt: write_srt(caps, a.srt)
        if a.ass: write_ass(caps, a.ass, a.font_name)
        for c in caps: print(f'{c[0]:6.2f}-{c[1]:6.2f}  {c[2]}')
    else:
        caps = json.load(open(a.caps)); items = words_to_items(words, [(start, end)])
    probs = qa(caps, items, end - start)
    print('QA:', 'OK' if not probs else '\n  ' + '\n  '.join(probs))
    return 1 if probs else 0


if __name__ == '__main__':
    sys.exit(main())
