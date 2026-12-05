"""Copy checks: every on-screen line against what was actually said, plus the house rules.

A line is matched to the stretch of transcript near its timing that it fits best, so lines
joined from two nearby sentences still check correctly. Light rewording is allowed (a connecting
word, a plainer word, a change of tense): a few unsaid words per line are reported as "reworded".
Unsaid numbers or names, or more than a light touch, are errors ("added"); hedges or negatives
that were trimmed are flagged too.
"""
import difflib
import re

HEDGES = {"not", "no", "never", "don't", "dont", "doesn't", "isn't", "can't", "won't", "didn't", "wasn't",
          "probably", "maybe", "might", "think", "believe", "quote", "sometimes", "usually", "most",
          "some", "may", "could", "possibly", "likely", "unless", "except", "only", "almost", "nearly",
          "about", "around", "kind", "sort", "pretty", "fairly", "generally", "often", "rarely"}
ABBREV = {"dr.", "mr.", "mrs.", "ms.", "st.", "jr.", "sr.", "vs."}
NUMS = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
        "eight": "8", "nine": "9", "ten": "10", "eleven": "11", "twelve": "12", "fifteen": "15", "twenty": "20",
        "thirty": "30", "forty": "40", "fifty": "50", "hundred": "100", "percent": "%"}


def norm(w):
    w = w.lower().replace("{", "").replace("}", "").replace("’", "'")
    w = re.sub(r"[^a-z0-9'%-]", "", w).strip("-'")
    return NUMS.get(w, w)


def toks(w):
    """One written word as the tokens it is compared by. Letters and digits split apart, so the transcript's
    "BPC 157", "BPC157" and "BPC-157" all read as bpc 157, and "50%" as 50 % (same as "50 percent")."""
    w = w.lower().replace("{", "").replace("}", "").replace("’", "'")
    return [NUMS.get(t, t) for t in re.findall(r"[a-z]+(?:'[a-z]+)*|[0-9]+(?:\.[0-9]+)?|%", w)]


def words_of(transcript):
    """Flat list of {w, s, e} from a faster-whisper transcript json."""
    out = []
    for seg in transcript.get("segments", []):
        for w in seg.get("words") or []:
            for k, n in enumerate(toks(w["w"])):     # "BPC-157" spoken as one word becomes bpc, 157
                out.append({"w": w["w"] if k == 0 else "", "n": n, "s": w["s"], "e": w["e"]})
    return out


def plain(text):
    return " ".join(text.replace("{", "").replace("}", "").split())


def as_heard(text, glossary):
    """The client's terms: {heard: correct}, e.g. {"caspeptin": "kisspeptin", "BPC one fifty seven": "BPC-157"}.
    The screen shows the correct spelling; to compare with the transcript, put back what Whisper heard."""
    for heard, correct in sorted((glossary or {}).items(), key=lambda kv: -len(kv[1] or "")):
        if heard and correct:
            text = re.sub(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(correct), lambda m: heard, text, flags=re.I)
    return text


def align(text, words, start, end, glossary=None, reach=25.0):
    """Best match of `text` among the words spoken around [start, end]."""
    text = as_heard(text, glossary)
    src = []                                  # (token, looks like a name or number the speaker didn't say?)
    ws = text.split()
    for j, w in enumerate(ws):
        bare = re.sub(r"^[^A-Za-z0-9]+", "", w.replace("{", ""))
        prev = ws[j - 1].rstrip("}\"')") if j else ""
        sentence_start = j == 0 or (prev.endswith((".", "?", "!", ":")) and prev.lower() not in ABBREV)
        name = bool(bare) and bare[0].isupper() and not sentence_start and bare.lower() not in ("i", "i'm", "i've", "i'll", "i'd")
        for t in toks(w):
            src.append((t, name or t[0].isdigit()))
    toks_ = [t for t, _ in src]
    if not toks_:
        return {"ok": False, "error": "empty line"}
    region = [i for i, w in enumerate(words) if start - reach <= w["s"] <= end + reach] or list(range(len(words)))
    if not region:
        return {"ok": False, "error": "no transcript"}
    lo, hi = region[0], region[-1] + 1
    seq = [w["n"] for w in words[lo:hi]]
    span = int(len(toks_) * 2.2) + 6
    best = None
    for i in range(0, max(1, len(seq) - len(toks_) // 2)):
        win = seq[i:i + span]
        sm = difflib.SequenceMatcher(None, win, toks_, autojunk=False)
        matched = sum(b.size for b in sm.get_matching_blocks())
        mid = words[lo + min(i + span // 2, hi - lo - 1)]["s"]
        key = (matched, -abs(mid - (start + end) / 2))
        if best is None or key > best[0]:
            best = (key, i, sm)
    _, i0, sm = best
    blocks = [b for b in sm.get_matching_blocks() if b.size]
    if not blocks:
        return {"ok": False, "error": "not found in transcript", "added": toks_, "dropped": [], "hedges": []}
    a0, a1 = i0 + blocks[0].a, i0 + blocks[-1].a + blocks[-1].size
    matched_t = set()
    for b in blocks:
        matched_t.update(range(b.b, b.b + b.size))
    matched_s = set()
    for b in blocks:
        matched_s.update(range(i0 + b.a, i0 + b.a + b.size))
    added = [toks_[k] for k in range(len(toks_)) if k not in matched_t]
    factual = {toks_[k] for k in range(len(toks_)) if k not in matched_t and src[k][1]}
    dropped = [seq[k] for k in range(a0, a1) if k not in matched_s]
    fixed = []
    for a in list(added):
        if a in dropped:                 # same word, matched out of order
            added.remove(a)
            dropped.remove(a)
            continue
        close = difflib.get_close_matches(a, dropped, n=1, cutoff=0.72)
        if close:
            fixed.append({"said": close[0], "shown": a})
            added.remove(a)
            dropped.remove(close[0])
    hedges = [d for d in dropped if d in HEDGES]
    # light rewording: a few ordinary words (never a number or a name) are fine; past that it's not their line
    allowance = max(2, round(0.25 * len(toks_)))
    plain_adds = [a for a in added if a not in factual]
    reworded = []
    if len(plain_adds) <= allowance:
        reworded = plain_adds
        added = [a for a in added if a in factual]
    said = " ".join(words[lo + k]["w"] for k in range(a0, a1) if words[lo + k]["w"])
    return {"ok": not added and not hedges, "added": added, "reworded": reworded, "dropped": dropped, "hedges": hedges, "fixed": fixed,
            "joined": len(dropped) > 12, "said": said,
            "start": round(words[lo + a0]["s"], 2), "end": round(words[lo + a1 - 1]["e"], 2)}


def align_parts(text, words, start, end, glossary=None):
    """Like align(), but a line joined from two sentences is matched one sentence at a time."""
    whole = align(text, words, start, end, glossary)
    parts = [p for p in re.split(r"(?<=[.?!])\s+", text.strip()) if p.strip()]
    if whole.get("ok") or len(parts) < 2:
        return whole
    rs = [align(p, words, start, end, glossary) for p in parts]
    if any(r.get("error") for r in rs):
        return whole
    added = sum((r["added"] for r in rs), [])
    if len(added) >= len(whole.get("added", [])):
        return whole
    hedges = sum((r["hedges"] for r in rs), [])
    return {"ok": not added and not hedges, "added": added, "reworded": sum((r.get("reworded", []) for r in rs), []),
            "dropped": sum((r["dropped"] for r in rs), []),
            "hedges": hedges, "fixed": sum((r["fixed"] for r in rs), []), "joined": True,
            "said": " ... ".join(r["said"] for r in rs), "start": min(r["start"] for r in rs), "end": max(r["end"] for r in rs)}


def highlights(text):
    return re.findall(r"\{([^}]*)\}", text)


def lint_carousel(slides, look, cast=None, client_rules=None):
    """House rules that don't need the transcript. Returns a list of {slide, panel, level, msg}."""
    from render import fit_text
    issues = []
    for n, sl in enumerate(slides):
        hl_count = 0
        for pos in ("top", "bottom"):
            p = sl.get(pos) or {}
            text = p.get("text", "")
            wc = len(plain(text).split())
            hls = highlights(text)
            hl_count += len(hls)
            for h in hls:
                if not 1 <= len(h.split()) <= 3:
                    issues.append({"slide": n, "panel": pos, "level": "error", "msg": "Highlight should be 1 to 3 words"})
            if wc < 3 or wc > 16:
                issues.append({"slide": n, "panel": pos, "level": "warn", "msg": "%d words (aim for 4 to 14)" % wc})
            size, lines = fit_text(text, look)
            if len(lines) > look["lines"] or size < look["size"] - 12:
                issues.append({"slide": n, "panel": pos, "level": "warn", "msg": "Too long to fit at the client's size"})
        if hl_count > 1:
            issues.append({"slide": n, "panel": None, "level": "error", "msg": "More than one highlight on this slide"})
    if slides and cast:
        people = cast.get("people") or []
        s1 = slides[0]
        if len(people) >= 2:
            sp = {s1.get("top", {}).get("speaker"), s1.get("bottom", {}).get("speaker")}
            if len(sp - {None}) < 2:
                issues.append({"slide": 0, "panel": None, "level": "error", "msg": "Slide 1 must show both people, each with their own line"})
    return issues


def check_carousel(slides, words, look, cast=None, glossary=None):
    """Align every panel (updating start/end to the real timing) and lint the carousel."""
    report = []
    for n, sl in enumerate(slides):
        for pos in ("top", "bottom"):
            p = sl.get(pos)
            if not p or p.get("image"):
                continue
            r = align_parts(p["text"], words, float(p.get("start", 0)), float(p.get("end", p.get("start", 0))), glossary)
            if r.get("start") is not None:
                p["start"], p["end"] = r["start"], r["end"]
            report.append({"slide": n, "panel": pos, **{k: v for k, v in r.items() if k not in ("start", "end")}})
    return report, lint_carousel(slides, look, cast)
