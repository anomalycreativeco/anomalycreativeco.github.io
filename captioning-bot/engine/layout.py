"""Turn timed words into caption pages (what is on screen at one moment) for a look.

A page is {"s", "e", "lines": [[word, ...], ...]} where each word is {"w", "s", "e"}, plus
"sp": 2 when a second voice says it (a page never mixes two speakers).
Pages break at the end of a sentence, at a pause, and where Claude marked a natural phrase
break; a long phrase is split into even pieces so no page is left with one stray word."""
import math
import re

SENTENCE_END = re.compile(r"[.!?][\"')\]]*$")
SOFT_END = re.compile(r"[,;:][\"')\]]*$")
PAUSE = 0.55          # seconds of silence that always starts a new page
HOLD = 0.35           # how long a page stays after its last word when nothing follows straight away


# Curse words are starred out on screen for every client (Daniel, 2026-12-28): fuck -> f*ck, shit -> sh**.
# The saved words keep the real spelling; only what is drawn changes. Longest stems first.
CURSES = (("motherfuck", "motherf*ck"), ("bullshit", "bullsh**"), ("asshole", "a**hole"), ("bastard", "b*stard"),
          ("goddamn", "g*ddamn"), ("bitch", "b*tch"), ("pussy", "p***y"), ("fuck", "f*ck"), ("shit", "sh**"),
          ("cunt", "c*nt"), ("dick", "d*ck"), ("cock", "c*ck"), ("piss", "p*ss"))
WHOLE_CURSES = {"ass": "a**", "asses": "a**es", "badass": "bada**", "dumbass": "dumba**", "jackass": "jacka**",
                "smartass": "smarta**", "kickass": "kicka**"}
NOT_CURSES = re.compile(r"^(dick(ens|inson|son|erson|ey|ie)|cock(pit|tail|tails|pits|roach|roaches|atoo|er|ney|erel)|"
                        r"(pea|wood|game|shuttle|wea?ther|han|hitch|bab)cock.*|pussy(cat|foot|willow).*|scunthorpe)$", re.I)
_LETTERS = re.compile(r"[A-Za-z']+")


def censor(text):
    """Star out a curse word, keeping the capitals and any punctuation around it."""
    def fix(m):
        word = m.group(0)
        low = word.lower().replace("'", "")
        if "'" in word and low not in WHOLE_CURSES:      # keep endings like fuckin' working
            low = word.lower()
        if NOT_CURSES.match(low) or word == "Dick":      # the name, as whisper writes it
            return word
        new = WHOLE_CURSES.get(low)
        if new is None:
            new = word.lower()
            for stem, starred in CURSES:
                new = new.replace(stem, starred)
            if new == word.lower():
                return word
        elif "'" in word:
            return word
        if len(new) != len(word):
            return new.upper() if word.isupper() else new
        return "".join(c if c == "*" else (o if o.lower() == c else c) for c, o in zip(new, word))
    return _LETTERS.sub(fix, text)


def style_word(text, look):
    """Apply the look's casing and punctuation choice to one word."""
    if look.get("censor") is not False:
        text = censor(text)
    if look.get("punctuation") == "hide":
        text = re.sub(r"[.,;:!?\"“”]+$", "", text)
        text = re.sub(r"^[\"“”]+", "", text)
    casing = look.get("casing", "asis")
    if casing == "upper":
        text = text.upper()
    elif casing == "lower":
        text = text.lower()
    return text


def _phrases(words, breaks):
    """Split the word stream where a new page must start."""
    out, cur = [], []
    for i, w in enumerate(words):
        if cur and (i in breaks or w["s"] - words[i - 1]["e"] > PAUSE or SENTENCE_END.search(words[i - 1]["w"])
                    or w.get("sp") != words[i - 1].get("sp")):
            out.append(cur)
            cur = []
        cur.append(w)
    if cur:
        out.append(cur)
    return out


def _even_split(phrase, cap):
    """Split one phrase into pages of at most `cap` words, evenly, leaning on commas."""
    n = len(phrase)
    if n <= cap:
        return [phrase]
    k = math.ceil(n / cap)
    pages, start = [], 0
    for j in range(1, k + 1):
        end = round(n * j / k)
        if j < k:
            # a comma one word either side of the even cut makes a nicer break
            for cand in (end, end - 1, end + 1):
                if start < cand < n and cand - start <= cap and n - cand <= cap * (k - j) \
                        and SOFT_END.search(phrase[cand - 1]["w"]):
                    end = cand
                    break
        pages.append(phrase[start:end])
        start = end
    return [p for p in pages if p]


def _lines(page_words, n_lines):
    if n_lines <= 1 or len(page_words) < 3:
        return [page_words]
    # two lines: split where the two halves are closest in length (characters)
    best, cut = None, 1
    for c in range(1, len(page_words)):
        a = sum(len(w["w"]) + 1 for w in page_words[:c])
        b = sum(len(w["w"]) + 1 for w in page_words[c:])
        if best is None or abs(a - b) < best:
            best, cut = abs(a - b), c
    return [page_words[:cut], page_words[cut:]]


def paginate(words, look, breaks=()):
    per_line = max(1, int(look.get("wordsPerLine", 3)))
    n_lines = max(1, min(2, int(look.get("lines", 1))))
    cap = per_line * n_lines
    styled = []
    for w in words:
        t = style_word(w["w"], look)
        if t:
            styled.append({"w": t, "s": w["s"], "e": w["e"], "raw": w["w"], "sp": w.get("sp")})
    # sentence ends are judged on the spoken text, before punctuation is hidden
    probe = [{"w": w["raw"], "s": w["s"], "e": w["e"], "sp": w["sp"]} for w in styled]
    pages = []
    idx = 0
    for phrase in _phrases(probe, set(breaks)):
        block = styled[idx: idx + len(phrase)]
        idx += len(phrase)
        for chunk in _even_split(block, cap):
            pages.append({"s": chunk[0]["s"], "e": chunk[-1]["e"], "lines": _lines(chunk, n_lines), "sp": chunk[0]["sp"]})
    for i, p in enumerate(pages):
        nxt = pages[i + 1]["s"] if i + 1 < len(pages) else None
        p["e"] = p["e"] + HOLD if nxt is None or nxt - p["e"] > HOLD + 0.25 else nxt
    return pages


def starting_at(words, breaks, start):
    """The words still to be captioned when captions begin at `start` seconds, with their breaks.
    A word mostly still to come at that moment stays. So does the one before it when it is still
    being said, or has just opened the sentence, so a line never starts without its first word."""
    if start <= 0:
        return words, list(breaks or [])
    n = next((i for i, w in enumerate(words) if (w["s"] + w["e"]) / 2.0 >= start), len(words))
    if 0 < n < len(words):
        w = words[n - 1]
        opens = n == 1 or SENTENCE_END.search(words[n - 2]["w"])
        if not SENTENCE_END.search(w["w"]) and (w["e"] > start or (opens and w["s"] >= start - 0.4)):
            n -= 1
    kept = [dict(w) for w in words[n:]]
    if kept:
        kept[0]["s"] = max(kept[0]["s"], start)
        kept[0]["e"] = max(kept[0]["e"], kept[0]["s"])
    return kept, [b - n for b in (breaks or []) if b > n]


def to_srt(pages):
    def ts(t):
        ms = int(round(t * 1000))
        return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)
    out = []
    for i, p in enumerate(pages, 1):
        text = "\n".join(" ".join(w["w"] for w in line) for line in p["lines"])
        out.append("%d\n%s --> %s\n%s\n" % (i, ts(p["s"]), ts(p["e"]), text))
    return "\n".join(out)
