"""Follow the speaker: where a vertical crop of horizontal footage should sit, moment by moment.

A podcast is shot wide, and the person talking is rarely in the middle of the picture. This reads the clip's faces
(the `faces` tool, built from faces.swift with this Mac's own face finder), works out who is speaking in each camera
shot, and returns the crop's position through the clip, so reel_edit can keep that person in the frame.

  one face in the shot        the crop sits on that face
  two or more faces           the crop sits on the one whose mouth is moving, and changes sides only when the other
                              person has clearly taken over (never for a laugh or a nod)
  the camera cuts             the crop changes on the same frame as the cut
  no face found               the crop stays where it was; with none in the whole clip, the middle, as before

Nothing here can stop a render: any failure returns None and the clip is framed on the middle.
"""
import hashlib
import json
import os
import statistics
import subprocess

RATE = 10            # faces are read this many times a second
SAME = 0.07          # two sightings this close together (parts of the frame's width) are the same person
HOLD = 1.6           # the crop stays on a speaker at least this long, in seconds
LISTEN = 1.5         # mouth movement is weighed over this many seconds
CUT = 14            # the picture changes this much (average brightness, 0 to 255) in one frame at a camera cut
DRIFT = 0.045        # the crop holds still until the face has moved this far (parts of the frame's width)


def faces_tool(ff):
    p = os.environ.get('FACES') or os.path.join(os.path.dirname(ff), 'faces')
    return p if os.path.exists(p) else None


def read_faces(tool, source, a, b):
    """-> (the faces at each sampled moment, the times the camera cuts: each the first frame of a new shot)."""
    r = subprocess.run([tool, source, '%.3f' % a, '%.3f' % (b - a), str(RATE)], capture_output=True, text=True, timeout=600)
    if r.returncode: raise RuntimeError(r.stderr.strip()[-200:])
    rows = [json.loads(l) for l in r.stdout.splitlines() if l.startswith('{')]
    jumps = [(x['t'], x['d']) for x in rows if 'd' in x]; cuts = []
    for t, d in jumps:                                   # a cut is one frame of big change; a pan or a flash of light is many in a row
        if d >= CUT and not any(u != t and abs(u - t) < 0.3 and e >= d * 0.6 for u, e in jumps): cuts.append(t)
    return [x for x in rows if 'faces' in x], cuts


def people(shot):
    """Group a shot's sightings into people by where they sit. Returns [{'x': middle, 'at': {sample index: face}}]."""
    found = []
    for i, s in enumerate(shot):
        for f in sorted(s['faces'], key=lambda f: -f['w']):
            if f['w'] < 0.025: continue                                   # a face in a poster or far in the background
            near = [p for p in found if abs(p['x'] - f['x']) < SAME and i not in p['at']]
            p = min(near, key=lambda p: abs(p['x'] - f['x'])) if near else None
            if not p: p = {'x': f['x'], 'at': {}}; found.append(p)
            p['at'][i] = f; p['x'] += (f['x'] - p['x']) * 0.2
    seen = max((len(p['at']) for p in found), default=0)
    return [p for p in found if len(p['at']) >= max(3, 0.3 * seen)]         # someone glimpsed for a moment is not followed


def talking(p, i, n):
    """How much this person's mouth is moving around sample i."""
    half = int(LISTEN * RATE / 2); m = [p['at'][k]['m'] for k in range(max(0, i - half), min(n, i + half + 1)) if k in p['at']]
    return sum(abs(x - y) for x, y in zip(m, m[1:])) / max(1, len(m) - 1) if len(m) > 3 else 0.0


def stretches(shot):
    """One shot -> [(first sample, last sample + 1, person)]: who the crop is on, in order."""
    ps = people(shot); n = len(shot)
    if not ps: return []
    if len(ps) == 1: return [(0, n, ps[0])]
    lead = [max(ps, key=lambda p: talking(p, i, n)) for i in range(n)]
    runs = []
    for i, p in enumerate(lead):
        if runs and runs[-1][2] is p: runs[-1][1] = i + 1
        else: runs.append([i, i + 1, p])
    changed = True
    while changed and len(runs) > 1:                                        # a short turn is folded into the longer one beside it
        changed = False
        for k, r in enumerate(runs):
            if r[1] - r[0] < HOLD * RATE:
                other = runs[k - 1] if k else runs[k + 1]
                other[0], other[1] = min(other[0], r[0]), max(other[1], r[1]); runs.pop(k); changed = True; break
        merged = []
        for r in runs:
            if merged and merged[-1][2] is r[2]: merged[-1][1] = r[1]
            else: merged.append(r)
        runs = merged
    return [tuple(r) for r in runs]


def path(samples, cuts, a, b):
    """[(from, to, x at from, x at to)] in the video's own time: the middle of the crop, as a part of the frame's width."""
    edges = [a] + [c for c in cuts if a + 0.2 < c < b - 0.2] + [b]; out = []
    for s0, s1 in zip(edges, edges[1:]):
        shot = [s for s in samples if s0 - 1e-3 <= s['t'] < s1 - 1e-3]
        if not shot: continue
        turns = stretches(shot)
        for k, (i, j, p) in enumerate(turns):
            t0 = s0 if k == 0 else shot[i]['t']; t1 = s1 if k == len(turns) - 1 else shot[j]['t']
            xs = [(shot[q]['t'], p['at'][q]['x']) for q in range(i, j) if q in p['at']]
            if not xs: continue
            held = statistics.median(x for t, x in xs if t <= xs[0][0] + 2.0); marks = [(t0, held)]; t = t0 + 1.0
            # the crop holds still, and moves only when the person has clearly shifted (leaned in, changed seats): then it eases over a second
            while t < t1 - 0.5:
                near = [x for tt, x in xs if abs(tt - t) <= 1.0]
                if near and abs(statistics.median(near) - held) > DRIFT:
                    if marks[-1][0] < t - 1.0: marks.append((t - 1.0, held))
                    held = statistics.median(near); marks.append((t, held))
                t += 1.0
            marks.append((t1, held))
            out += [(u, v, x, y) for (u, x), (v, y) in zip(marks, marks[1:]) if v > u + 1e-6]
    filled = []                                                             # a stretch with no face keeps the framing before it
    for seg in out:
        if filled and seg[0] > filled[-1][1] + 1e-3: filled.append((filled[-1][1], seg[0], filled[-1][3], filled[-1][3]))
        elif not filled and seg[0] > a + 1e-3: filled.append((a, seg[0], seg[2], seg[2]))
        filled.append(seg)
    if filled and filled[-1][1] < b - 1e-3: filled.append((filled[-1][1], b, filled[-1][3], filled[-1][3]))
    return filled


def expression(segs, out_w, start):
    """The crop's left edge, as an FFmpeg expression of time counted from `start` in the video. iw is the scaled footage's width.
    The crop is set on the video's own frames, before the clip is cut together, so it changes on the very frame the camera does."""
    part = lambda s: ('%.4f' % s[2]) if abs(s[3] - s[2]) < 1e-4 else '(%.4f+%.6f*(t-%.4f))' % (s[2], (s[3] - s[2]) / (s[1] - s[0]), s[0] - start)
    last = len(segs) - 1
    cx = '+'.join('gte(t,%.4f)*lt(t,%.4f)*%s' % (-1e6 if k == 0 else s[0] - start - 0.004, 1e6 if k == last else s[1] - start - 0.004, part(s)) for k, s in enumerate(segs))
    return "clip((%s)*iw-%d/2,0,iw-%d)" % (cx, out_w, out_w)


def follow(ff, source, ranges, out_w, start, cache_dir=None):
    """(the crop expression for this clip, its framings) or None to frame on the middle. Kept beside the clip, so a second render does not look again."""
    try:
        a, b = ranges[0][0], ranges[-1][1]
        key = hashlib.md5(json.dumps([source, round(a, 3), round(b, 3), RATE, 5]).encode()).hexdigest()[:12]
        saved = os.path.join(cache_dir, 'follow_%s.json' % key) if cache_dir and os.path.isdir(cache_dir) else None
        if saved and os.path.exists(saved): segs = json.load(open(saved))
        else:
            tool = faces_tool(ff)
            if not tool: return None
            seen, cuts = read_faces(tool, source, a, b)
            segs = [list(s) for s in path(seen, cuts, a, b)]
            joined = []
            for s in segs:                                                  # the same framing on both sides of a cut is one framing
                if joined and abs(joined[-1][3] - s[2]) < 0.004 and joined[-1][2] == joined[-1][3] and s[2] == s[3]: joined[-1][1] = s[1]
                else: joined.append(s)
            segs = joined
            if saved: json.dump(segs, open(saved, 'w'))
        return (expression(segs, out_w, start), segs) if segs else None
    except Exception as e:
        print('follow: framed on the middle (%s)' % str(e)[:160])
        return None


if __name__ == '__main__':
    import sys
    ff, source, a, b = sys.argv[1], sys.argv[2], float(sys.argv[3]), float(sys.argv[4])
    r = follow(ff, source, [(a, b)], 1080, a)
    for s in (r[1] if r else []): print('%7.2f to %7.2f   x %.3f to %.3f' % tuple(s))
