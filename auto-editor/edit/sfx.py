"""Code-made sound effects for reel_edit.py: quiet synthesized ticks, pops, whooshes and similar.
No sample files and no music. build() writes a 16-bit stereo WAV that is silent except for the effects.
Needs only numpy and the standard library. Run this file directly for the self-test (it plays nothing)."""
import math
import wave
import numpy as np

KINDS = ('tick', 'pop', 'whoosh', 'flip', 'hit', 'paper', 'rise')
PEAK_DB = {'tick': -32, 'pop': -28, 'whoosh': -25.5, 'flip': -28, 'hit': -25, 'paper': -32, 'rise': -29}  # own peak, dBFS
LEN = {'tick': .014, 'pop': .08, 'whoosh': .4, 'flip': .15, 'hit': .26, 'paper': .13, 'rise': .5}  # seconds
KNEE, CEIL = 10 ** (-24 / 20), 10 ** (-20.5 / 20)  # soft limit: untouched below KNEE, can never reach CEIL
_cache = {}

def _ss(x):
    """Smoothstep ramp from 0 to 1."""
    x = np.clip(x, 0, 1)
    return x * x * (3 - 2 * x)

def _env(t, attack, tau, release):
    """Click-free envelope: smooth attack from zero, exponential decay, smooth release to zero at the last sample."""
    return _ss(t / attack) * np.exp(-t / tau) * _ss((t[-1] - t) / release)

def _osc(freq, sr):
    """Sine whose pitch follows the per-sample frequency array."""
    return np.sin(2 * np.pi * np.cumsum(freq) / sr)

def _noise(n, sr, seed, fc, width):
    """Seeded noise shaped by a gaussian band around fc Hz (fc=0 gives low-passed noise)."""
    f = np.fft.rfftfreq(n, 1 / sr)
    spec = np.fft.rfft(np.random.default_rng(seed).standard_normal(n))
    return np.fft.irfft(spec * np.exp(-.5 * ((f - fc) / width) ** 2), n)

def _make(kind, sr):
    """One effect as an (n, 2) float array, normalized to its own peak level."""
    n = int(LEN[kind] * sr)
    t = np.arange(n) / sr
    u, seed, pan = t / t[-1], 1000 + KINDS.index(kind), 0.0
    if kind == 'tick':  # very short soft click with a little pitch
        m = _osc(np.full(n, 2100.0), sr) * _env(t, .0008, .0025, .004)
    elif kind == 'pop':  # rounded blip, pitch bends down quickly from 800 to 280 Hz
        m = _osc(280 + 520 * np.exp(-t / .018), sr) * _env(t, .004, .022, .02)
    elif kind == 'whoosh':  # noise band whose center sweeps up then down, drifting left to right
        m = _noise(n, sr, seed, 0, 380) * _osc(450 + 1900 * np.sin(np.pi * u) ** 2, sr) * np.sin(np.pi * u) ** 2
        pan = np.linspace(-.3, .3, n)
    elif kind == 'flip':  # two quick noise flutters, the second a little higher and softer
        e1 = np.sin(np.pi * np.clip(t / .06, 0, 1)) ** 2
        e2 = np.sin(np.pi * np.clip((t - .08) / (t[-1] - .08), 0, 1)) ** 2
        m = _noise(n, sr, seed, 1500, 600) * e1 + .8 * _noise(n, sr, seed + 50, 2100, 700) * e2
    elif kind == 'hit':  # soft low thump (150 down to 60 Hz) with a short tail and a faint dull onset
        body = _osc(60 + 90 * np.exp(-t / .03), sr)
        m = (body + .2 * _noise(n, sr, seed, 300, 200) * np.exp(-t / .01)) * _env(t, .005, .06, .05)
    elif kind == 'paper':  # dry rustle: bright noise with an uneven, crinkly loudness
        rough = np.abs(_noise(n, sr, seed + 50, 0, 60))
        m = _noise(n, sr, seed, 5500, 2200) * (.3 + rough / rough.max()) * _ss(t / .01) * _ss((t[-1] - t) / .04)
    else:  # rise: gentle upward sweep, 420 to about 1190 Hz, with a faint octave on top
        f = 420 * 2 ** (1.5 * u)
        m = (_osc(f, sr) + .25 * _osc(2 * f, sr)) * _ss(t / .12) * _ss((t[-1] - t) / .15)
    st = np.stack([m * (1 - pan), m * (1 + pan)], 1)
    return st * (10 ** (PEAK_DB[kind] / 20) / np.abs(st).max())

def build(events, dur, path, sr=48000):
    """events: [(t_seconds, kind)] or [(t_seconds, kind, gain_db_offset)]. Writes a 16-bit stereo WAV of length dur to path,
    silent except for the effects. Returns the peak level in dBFS (float, or None if there are no events)."""
    n = max(0, int(round(dur * sr)))
    mix, used = np.zeros((n, 2)), 0
    for ev in events:
        t, kind = ev[0], ev[1]
        i = int(round(t * sr)) if t >= 0 else -1
        if kind not in KINDS or i < 0 or i >= n:
            continue  # unknown kind, negative time, or starts after the end
        if (kind, sr) not in _cache:
            _cache[(kind, sr)] = _make(kind, sr)
        s = _cache[(kind, sr)] * 10 ** ((ev[2] if len(ev) > 2 else 0) / 20)
        if i + len(s) > n:  # runs past the end: trim, then fade the last 5 ms down to zero
            s = s[:n - i]
            k = min(len(s), int(.005 * sr))
            s[-k:] *= np.linspace(1, 0, k + 1)[1:, None]
        mix[i:i + len(s)] += s
        used += 1
    a = np.abs(mix)
    over = a > KNEE  # soft limit: overlapping effects are squeezed smoothly so the sum stays under -20 dBFS
    mix[over] = np.sign(mix[over]) * (KNEE + (CEIL - KNEE) * np.tanh((a[over] - KNEE) / (CEIL - KNEE)))
    pcm = np.round(mix * 32767).astype('<i2')
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    peak = int(np.abs(pcm).max()) if n else 0
    return 20 * math.log10(peak / 32767) if used and peak else None

def _selftest():
    import os, tempfile
    def read(p):
        with wave.open(p, 'rb') as w:
            assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (2, 2, 48000)
            return np.frombuffer(w.readframes(w.getnframes()), '<i2').reshape(-1, 2) / 32767
    with tempfile.TemporaryDirectory() as d:
        p, peaks, spans = os.path.join(d, 't.wav'), {}, {}
        for k in KINDS:
            peaks[k] = pk = build([(.5, k)], 2.0, p)
            raw = open(p, 'rb').read()
            x = read(p)
            on = np.flatnonzero(np.abs(x).max(1) > 0)
            spans[k] = span = (on[-1] - on[0] + 1) / 48000
            print('%-7s peak %6.2f dBFS   non-silent %.3f s' % (k, pk, span))
            assert len(x) == 96000 and -34 <= pk <= -24 and abs(pk - PEAK_DB[k]) < .1, k
            assert on[0] >= 24000 and span <= LEN[k] + 1e-4, k
            edge = max(np.abs(x[on[0]]).max(), np.abs(x[on[-1]]).max())
            assert edge < .1 * np.abs(x).max(), k  # starts and ends at (near) zero: no clicks
            build([(.5, k)], 2.0, p)
            assert open(p, 'rb').read() == raw, k  # deterministic
            if k == 'whoosh':  # moves left to right
                h = on[0] + len(on) // 2
                a, b = (x[on[0]:h] ** 2).sum(0), (x[h:on[-1]] ** 2).sum(0)
                assert a[0] > a[1] and b[1] > b[0]
        assert .3 <= spans['whoosh'] <= .45 and abs(spans['rise'] - .5) < .02 and spans['tick'] < .02
        assert max(peaks['tick'], peaks['paper']) < min(peaks['hit'], peaks['whoosh'])
        assert build([], 1.0, p) is None and build([(-1, 'tick'), (.2, 'zap'), (5, 'pop')], 1.0, p) is None
        assert not read(p).any()
        assert build([(.8, 'rise'), (.99, 'whoosh'), (.9999, 'hit')], 1.0, p) is not None  # trimmed at the end
        x = read(p)
        assert len(x) == 48000 and not x[-1].any() and np.abs(x[-5:]).max() < .002 < np.abs(x[-480:]).max()
        assert abs(build([(0, 'tick', -6)], 1.0, p) - (peaks['tick'] - 6)) < .2
        rng = np.random.default_rng(7)
        busy = [(float(t), KINDS[int(i)]) for t, i in zip(rng.uniform(0, 9.9, 26), rng.integers(0, 7, 26))]
        busy += [(5.0, 'hit'), (5.0, 'whoosh'), (5.0, 'hit', 3), (5.01, 'pop')]  # a deliberate pile-up
        pk = build(busy, 10.0, p)
        print('busy track, %d events in 10 s: peak %.2f dBFS' % (len(busy), pk))
        assert len(read(p)) == 480000 and -24 < pk <= -20
        pile = build([(1.0, 'hit', 6)] * 40, 3.0, p)
        print('pile-up of 40 loud hits at once: peak %.2f dBFS' % pile)
        assert pile <= -20
    print('SFX OK')

if __name__ == '__main__':
    _selftest()
