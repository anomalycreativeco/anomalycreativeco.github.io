"""Fix what speech-to-text got wrong, using what we know about the client, without losing timing.

Two passes over the timed words:
  1. The client's "heard -> correct" list is applied as written (no AI needed, always runs).
  2. Claude Opus 5.5 reads the numbered words with the client's field and terms and returns
     edits by word number. An edit replaces words first..last with new text; the new text keeps
     the start of `first` and the end of `last`, so every word on screen still has a real time.
Claude also marks natural phrase breaks, the words said by a second voice, and flags anything it
could not settle from the text."""
import json
import re

MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"

SYSTEM = """You proofread speech-to-text transcripts that will be burned onto short social videos as captions, for a video studio.

The transcript arrives as numbered words. The speaker's words are the source of truth: captions must show what was said, so never rephrase, tidy grammar, censor, or drop words. Your job is only to repair what the transcription software misheard or wrote in the wrong form, and it most often goes wrong on the client's specialist vocabulary. The client notes in the user message describe the field and list the correct spellings of its terms; a term that appears there should always come out in exactly that form (for example a compound heard as "SS31" or "SS 31" written "SS-31", or "mots c" written "MOTS-C"). Use your own knowledge of the field for terms the list does not cover.

Return four things.

edits: each replaces the words numbered first to last (inclusive) with `text`. Use one for a misheard or misspelled term, a term split across several words or joined into one, a wrong homophone that the context settles, or a number or unit written in the wrong form. Keep each edit as small as the fix needs, and leave punctuation attached to the same word it was on. Do not return an edit that changes nothing.

breaks: word numbers where a new caption should begin because a new phrase starts there (after a clause ends, before a conjunction that opens a new thought, at the start of a list item). The renderer already breaks at sentence ends and pauses and keeps captions short, so only add the ones that make reading easier, and never break inside a term, a number with its unit, or a name.

flags: places where you cannot tell from the text which of two real terms was said, or where the words make no sense and you cannot repair them. Leave those words as they are and say briefly what the doubt is, so a person can listen. Do not guess between two real drugs, products or names.

second: most videos have one speaker, and then this is empty. When the text makes it clear that another person is also heard (someone off camera asks the main speaker a question or calls out to them, and the main speaker answers), give the word ranges, first to last inclusive, said by that other person. The main speaker is the one who says most of the words. Mark only what the words themselves make clear; when you are not sure who said something, leave it with the main speaker."""

SCHEMA = {
    "type": "object",
    "properties": {
        "edits": {"type": "array", "items": {
            "type": "object",
            "properties": {"first": {"type": "integer"}, "last": {"type": "integer"}, "text": {"type": "string"}},
            "required": ["first", "last", "text"], "additionalProperties": False}},
        "breaks": {"type": "array", "items": {"type": "integer"}},
        "flags": {"type": "array", "items": {
            "type": "object",
            "properties": {"first": {"type": "integer"}, "last": {"type": "integer"}, "note": {"type": "string"}},
            "required": ["first", "last", "note"], "additionalProperties": False}},
        "second": {"type": "array", "items": {
            "type": "object",
            "properties": {"first": {"type": "integer"}, "last": {"type": "integer"}},
            "required": ["first", "last"], "additionalProperties": False}},
    },
    "required": ["edits", "breaks", "flags", "second"], "additionalProperties": False,
}


class CorrectionError(Exception):
    pass


def _core(word):
    return re.sub(r"^\W+|\W+$", "", word).lower()


def apply_heard(words, heard):
    """Pass 1: the client's own heard -> correct list. Matches whole words, any casing, and keeps
    the punctuation that was on the last word. Returns (words, [what was changed])."""
    rules = sorted(((k.lower().split(), v) for k, v in (heard or {}).items() if k.strip() and v.strip()),
                   key=lambda r: -len(r[0]))
    out, changes, i = [], [], 0
    while i < len(words):
        for pat, fixed in rules:
            n = len(pat)
            if i + n <= len(words) and [_core(w["w"]) for w in words[i:i + n]] == [re.sub(r"^\W+|\W+$", "", p) for p in pat]:
                lead = re.match(r"^\W*", words[i]["w"]).group(0)
                tail = re.search(r"\W*$", words[i + n - 1]["w"]).group(0)
                before = " ".join(w["w"] for w in words[i:i + n])
                new = _spread(lead + fixed + tail, words[i]["s"], words[i + n - 1]["e"])
                if before != " ".join(w["w"] for w in new):
                    changes.append({"heard": before, "fixed": " ".join(w["w"] for w in new), "at": words[i]["s"], "by": "list"})
                out.extend(new)
                i += n
                break
        else:
            out.append(dict(words[i]))
            i += 1
    return out, changes


FILLER = re.compile(r"^[\"'“‘(]*(u+m+|u+h+m*)[^\w]*$", re.I)      # um, umm, uh, uhh, uhm; never "uh-huh"
LONE_I = re.compile(r"^([\"'“‘(]*)i(?=$|['’]\w|\W*$)")               # i, i'm, i'll, i, ; never "in" or "i.e."


def tidy(words, breaks=()):
    """House rules for every client: no ums or uhs on screen, and "I" is always a capital.
    Returns (words, breaks) with the breaks moved to match the words that are left."""
    out, moved, at, lift = [], {}, set(breaks or ()), False
    for i, w in enumerate(words):
        moved[i] = len(out)
        text = w["w"]
        if FILLER.match(text):
            end = re.search(r"[.!?]+$", text)
            if end and out and not re.search(r"[.!?]$", out[-1]["w"]):      # "good, um." still ends the sentence
                out[-1]["w"] = out[-1]["w"].rstrip(",;:") + end.group(0)
            opens = not out or re.search(r"[.!?]$", out[-1]["w"])
            lift = lift or bool(opens and text.strip("\"'“‘(")[:1].isupper())     # "Um, so" becomes "So"
            continue
        text = LONE_I.sub(lambda m: m.group(1) + "I", text)
        if lift:
            text, lift = re.sub(r"[a-z]", lambda m: m.group(0).upper(), text, count=1) if text[:1].islower() else text, False
        out.append(dict(w, w=text))
    return out, sorted({moved[b] for b in at if b in moved and 0 < moved[b] < len(out)})


def _spread(text, start, end):
    """New words over an old time span, each given time in proportion to its length."""
    parts = text.split()
    if not parts:
        return []
    total = float(sum(len(p) for p in parts))
    out, t = [], start
    for p in parts:
        d = (end - start) * len(p) / total
        out.append({"w": p, "s": round(t, 3), "e": round(t + d, 3)})
        t += d
    out[-1]["e"] = end
    return out


def client_notes(cfg):
    lines = ["Client: %s" % (cfg.get("name") or "General")]
    if cfg.get("about"):
        lines.append("Field and context: %s" % cfg["about"].strip())
    terms = [t for t in (cfg.get("terms") or []) if t.strip()]
    if terms:
        lines.append("Correct spellings of this client's terms: " + ", ".join(sorted(terms, key=str.lower)))
    heard = cfg.get("heard") or {}
    if heard:
        lines.append("Known mishearings (heard = correct): " + "; ".join("%s = %s" % kv for kv in sorted(heard.items())))
    if not terms and not cfg.get("about"):
        lines.append("No client notes yet. Fix ordinary transcription mistakes only.")
    return "\n".join(lines)


def ask_claude(words, cfg, api_key, effort="medium"):
    import anthropic
    client = anthropic.Anthropic(api_key=api_key, max_retries=3, timeout=180.0)
    numbered = "\n".join("%d %s" % (i, w["w"]) for i, w in enumerate(words))
    try:
        resp = client.beta.messages.create(
            model=MODEL, max_tokens=16000,
            betas=[FALLBACK_BETA], fallbacks="default",      # a false-positive safety decline retries on another model
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": SCHEMA}},
            system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": "%s\n\nTranscript, one numbered word per line:\n%s" % (client_notes(cfg), numbered)}],
        )
    except anthropic.AuthenticationError:
        raise CorrectionError("The Claude key on the studio Mac was refused. Check it in the hub under Connections.")
    except anthropic.RateLimitError:
        raise CorrectionError("Claude is rate limited right now.")
    except anthropic.APIStatusError as e:
        raise CorrectionError("Claude returned an error (%s)." % e.status_code)
    except anthropic.APIConnectionError:
        raise CorrectionError("The studio Mac could not reach Claude.")
    if resp.stop_reason == "refusal":
        raise CorrectionError("Claude declined to read this transcript.")
    if resp.stop_reason == "max_tokens":
        raise CorrectionError("Claude's answer was cut off.")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except ValueError:
        raise CorrectionError("Claude's answer could not be read.")
    u = resp.usage
    usage = {"in": (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0)
             + (getattr(u, "cache_creation_input_tokens", 0) or 0), "out": u.output_tokens or 0, "model": resp.model}
    return data, usage


def apply_edits(words, data):
    """Apply Claude's edits. An edit that is out of range, overlaps another, or rewrites more than
    a term's worth of words is not applied; it is turned into a flag for a person instead."""
    n = len(words)
    edits, flags, used = [], [], set()
    for e in sorted(data.get("edits") or [], key=lambda e: e.get("first", 0)):
        a, b, text = e.get("first"), e.get("last"), (e.get("text") or "").strip()
        ok = isinstance(a, int) and isinstance(b, int) and 0 <= a <= b < n and not (set(range(a, b + 1)) & used)
        if ok and (b - a > 4 or len(text.split()) > (b - a + 1) + 3 or not text):
            flags.append({"at": words[a]["s"], "heard": " ".join(w["w"] for w in words[a:b + 1]),
                          "note": "Claude wanted to change this to \"%s\", which is more than a spelling fix, so it was left alone." % text})
            ok = False
        if ok and text != " ".join(w["w"] for w in words[a:b + 1]):
            used |= set(range(a, b + 1))
            edits.append((a, b, text))
    for f in data.get("flags") or []:
        a, b = f.get("first"), f.get("last")
        if isinstance(a, int) and isinstance(b, int) and 0 <= a <= b < n:
            flags.append({"at": words[a]["s"], "heard": " ".join(w["w"] for w in words[a:b + 1]), "note": f.get("note", "")})
    # words said by a second voice carry sp=2; whoever says most of the words is the main speaker
    other = set()
    for r in data.get("second") or []:
        a, b = r.get("first"), r.get("last")
        if isinstance(a, int) and isinstance(b, int) and 0 <= a <= b < n:
            other |= set(range(a, b + 1))
    if len(other) * 2 > n:
        other = set(range(n)) - other
    words = [dict(w, sp=2) if k in other else w for k, w in enumerate(words)]
    out, changes, index_map, i = [], [], {}, 0
    by_start = {a: (b, text) for a, b, text in edits}
    while i < n:
        index_map[i] = len(out)
        if i in by_start:
            b, text = by_start[i]
            new = _spread(text, words[i]["s"], words[b]["e"])
            if words[i].get("sp"):
                new = [dict(w, sp=words[i]["sp"]) for w in new]
            changes.append({"heard": " ".join(w["w"] for w in words[i:b + 1]), "fixed": text, "at": words[i]["s"], "by": "claude"})
            out.extend(new)
            for j in range(i, b + 1):
                index_map[j] = index_map[i]
            i = b + 1
        else:
            out.append(dict(words[i]))
            i += 1
    inside = {j for a, b, _ in edits for j in range(a + 1, b + 1)}
    breaks = sorted({index_map[k] for k in (data.get("breaks") or []) if isinstance(k, int) and 0 < k < n and k not in inside})
    return out, breaks, changes, flags


def correct(words, cfg, api_key=None, effort="medium"):
    """Returns {"words", "breaks", "changes", "flags", "usage", "ai"}. Without a key, or if Claude
    cannot be reached, the client's list is still applied and `ai` says why Claude was skipped."""
    words, changes = apply_heard(words, cfg.get("heard"))
    words, _ = tidy(words)
    result = {"words": words, "breaks": [], "changes": changes, "flags": [], "usage": None, "ai": "ok"}
    if not api_key:
        result["ai"] = "No Claude key on the studio Mac, so only the client's own list was applied."
        return result
    if not words:
        return result
    try:
        data, usage = ask_claude(words, cfg, api_key, effort)
    except CorrectionError as e:
        result["ai"] = "%s Only the client's own list was applied." % e
        return result
    fixed, breaks, more, flags = apply_edits(words, data)
    fixed, breaks = tidy(fixed, breaks)
    result.update(words=fixed, breaks=breaks, changes=changes + more, flags=flags, usage=usage)
    return result
