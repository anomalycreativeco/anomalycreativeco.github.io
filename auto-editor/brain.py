"""The two places the Auto Editor asks Claude to think, and nothing else.

  pick_moments   reads a whole transcript and picks the moments worth cutting into clips
  write_edit     reads one clip's words and writes its graphics, each timed to a spoken word

Both return plain data. Claude never touches a file, a key or the network from here: it is given
numbered text and returns numbers and short strings, which the runner checks before using.
Same key, model and safety fallback as the Captioning Bot (captioning-bot/engine/correct.py).

Tyler's Clipper workflow can replace pick_moments later: anything that returns the same list of
{"range": [start, end], "hook", "why", "title"} works, the rest of the runner does not care."""
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
SENTENCE_END = re.compile(r"[.!?][\"')\]]*$")


class BrainError(Exception):
    """Shown in the hub as it is, so it is written in plain words."""


def sentences(words):
    """[{"n", "first", "last", "s", "e", "text"}] from timed words [{"w", "s", "e"}]."""
    out, start = [], 0
    for i, w in enumerate(words):
        if SENTENCE_END.search(w["w"]) or i == len(words) - 1 or (i + 1 < len(words) and words[i + 1]["s"] - w["e"] > 1.2):
            out.append({"n": len(out), "first": start, "last": i, "s": words[start]["s"], "e": w["e"],
                        "text": " ".join(x["w"] for x in words[start:i + 1])})
            start = i + 1
    return out


def _clock(t):
    return "%d:%04.1f" % (t // 60, t % 60)


def _ask(api_key, system, user, schema, effort="medium", max_tokens=16000):
    import anthropic
    client = anthropic.Anthropic(api_key=api_key, max_retries=3, timeout=240.0)
    try:
        resp = client.beta.messages.create(
            model=MODEL, max_tokens=max_tokens,
            betas=[FALLBACK_BETA], fallbacks="default",
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}])
    except anthropic.AuthenticationError:
        raise BrainError("The Claude key on the studio Mac was refused.")
    except anthropic.RateLimitError:
        raise BrainError("Claude is rate limited right now. Try again in a few minutes.")
    except anthropic.APIStatusError as e:
        raise BrainError("Claude returned an error (%s)." % e.status_code)
    except anthropic.APIConnectionError:
        raise BrainError("The studio Mac could not reach Claude.")
    if resp.stop_reason == "refusal":
        raise BrainError("Claude declined to read this transcript.")
    if resp.stop_reason == "max_tokens":
        raise BrainError("Claude's answer was cut off.")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except ValueError:
        raise BrainError("Claude's answer could not be read.")
    u = resp.usage
    usage = {"in": (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0)
             + (getattr(u, "cache_creation_input_tokens", 0) or 0), "out": u.output_tokens or 0, "model": resp.model}
    return data, usage


# ---------------------------------------------------------------- 1. pick the moments
PICK_SYSTEM = """You are the clip picker for a video studio that turns long-form talking-head footage into short vertical clips.

You get a transcript as numbered sentences with their start times, how many clips are wanted and how long each should be, and notes about the client. Pick the strongest moments, and write the on-screen title for each.

PICKING
- A clip stands on its own: someone who never saw the rest understands it. It starts at the start of a sentence and ends at the end of one, on a payoff, never mid-thought. Clips never overlap.
- Start in the middle of an answer when that removes setup and the clip still stands alone. It should feel like walking into a conversation already under way.
- An explaining clip answers ONE strong viewer question or gives ONE useful tip: one mechanism, or one protocol answer, never three tips joined together.
- Rank highest the moments that both teach something specific and connect emotionally.
- A moment can qualify in one of two ways, and does not need both. "substance": it teaches or clearly explains something specific and named; name that thing in the hook even if that narrows the audience. "velocity": it is short and emotionally charged, a quotable statement of identity or conviction.
- Pass on general business or mindset talk unless it is an exceptionally strong standalone conviction clip with a clear point, a hook and a payoff.
- Never open on a greeting ("Hey guys, welcome back") or on credentials ("I'm a certified trainer with 15 years..."). Lead with value.
- If the footage does not hold as many good clips as asked for, return fewer. If the whole video is already about one clip long, return it as one clip.
- When you are asked for every good moment, go through the whole video and return every moment that could stand as a clip, including the ones you would grade only 5 or 6. The studio decides which to keep. Do not stop at a handful: a long video often holds ten or more.
- The client notes say which topics to favor and which to pass on for this client, and what the team sent back before. Follow them.

GRADES
Grade every clip you return from 1 to 10 on five things, the way a working editor would, not a harsh critic. A solid, clear moment that the studio would be glad to post is a 7 or an 8. Keep 9 and 10 for the standout. Give 5 or under only where there is a real flaw, such as a flat opening line or an ending that trails off. A clip needs either one clear idea or real feeling, not both, so do not mark a strong teaching clip down for being calm.
- opening: would the first line stop a stranger from scrolling.
- payoff: does it end on a clear payoff.
- alone: does it make full sense to someone who saw nothing else.
- idea: is it one specific, named idea, not several joined together.
- feeling: does it connect emotionally.

TITLES
The on-screen title is not a caption of what is said. It is the headline of the clip: a compressed promise that works with the sound off.
- Write three options per clip. Each is 10 words or fewer.
- When the title style is "howto": for about 3 of every 4 clips, write all three options as "How to X without Y". X is the result the viewer wants and this clip delivers. Y is a pain the viewer feels and does not want, which this clip removes, not a mistake to avoid. If the clip does not name that pain outright, use the pain its advice spares the viewer. X and Y must both be supported by the clip. For the remaining clips, the ones where that form fits least, write all three in whatever form fits the clip best.
- When the title style is "free", use whatever form fits each clip best.
- Never open a title with a problem-first call-out ("If you...", "If your..."). Rewrite it: "If your injections hurt..." becomes "How to inject without the pain".
- Never skip a clip because its title is hard.
- Only use what the speaker says. Never invent a claim or a number.

For each clip also give: first and last sentence number (inclusive); hook, the opening line as spoken; why, one plain sentence on why this moment works; kind, "substance" or "velocity"; and style, the one animation style from the list that suits the topic best, with styleWhy in a few plain words. Styles: clinical-flat (clean flat shapes, the default for most clips), explainer (science or how-something-works topics that need a scene every couple of seconds), signal (lists and numbers the speaker counts off), glass-lab (premium medical or lab feel), 3d-science (what happens inside the body)."""

GRADES = ("opening", "payoff", "alone", "idea", "feeling")
GOOD, LOW, MOST, SHORTEST = 7.0, 5.0, 20, 30.0            # under GOOD a clip is shown "below the bar", under LOW it is dropped. SHORTEST: no clip under this many seconds in that mode. "as many as are good": every clip graded this or better, and never more than this many

PICK_SCHEMA = {
    "type": "object",
    "properties": {"clips": {"type": "array", "items": {
        "type": "object",
        "properties": {"first": {"type": "integer"}, "last": {"type": "integer"}, "hook": {"type": "string"},
                       "why": {"type": "string"}, "kind": {"type": "string", "enum": ["substance", "velocity"]},
                       **{k: {"type": "integer"} for k in GRADES},
                       "title1": {"type": "string"}, "title2": {"type": "string"}, "title3": {"type": "string"},
                       "style": {"type": "string", "enum": ["clinical-flat", "explainer", "signal", "glass-lab", "3d-science"]},
                       "styleWhy": {"type": "string"}},
        "required": ["first", "last", "hook", "why", "kind", "title1", "title2", "title3", "style", "styleWhy"] + list(GRADES), "additionalProperties": False}}},
    "required": ["clips"], "additionalProperties": False,
}


def two_lines(title):
    """A one-line title -> two lines of about the same length, for the screen."""
    w = (title or "").split()
    if len(w) < 2:
        return [title or "", ""]
    best = min(range(1, len(w)), key=lambda k: abs(len(" ".join(w[:k])) - len(" ".join(w[k:]))))
    return [" ".join(w[:best]), " ".join(w[best:])]


def fallback_moments(words, want=1, lo=40.0, hi=65.0):
    """No Claude: the opening of the video, cut at a sentence end. Marked so a person checks it."""
    sents = sentences(words)
    if not sents:
        return []
    end = sents[0]
    for s in sents:
        if s["e"] - sents[0]["s"] > hi:
            break
        end = s
    return [{"range": [sents[0]["s"], end["e"]], "hook": sents[0]["text"][:140],
             "why": "Picked without Claude: this is simply the opening of the video. Check the range.", "title": ["", ""]}]


def pick_moments(words, request, client_name, api_key):
    """Returns ([{"range": [s, e], "hook", "why", "title": [l1, l2]}], usage)."""
    sents = sentences(words)
    if not sents:
        return [], None
    every = bool(request.get("allGood"))
    want = MOST if every else max(1, min(12, int(request.get("clips") or 1)))
    lo, hi = float(request.get("minLength") or 40), float(request.get("maxLength") or 65)
    if every:
        lo = max(SHORTEST, lo)
    total = sents[-1]["e"] - sents[0]["s"]
    if total <= hi + 10 and want == 1 and not api_key:
        return fallback_moments(words, 1, lo, hi), None
    if not api_key:
        return fallback_moments(words, want, lo, hi), None
    notes = [n for n in ("Hook to look for: %s" % request["hook"] if request.get("hook") else "",
                         "Must include: %s" % request["mustInclude"] if request.get("mustInclude") else "",
                         "Avoid: %s" % request["avoid"] if request.get("avoid") else "",
                         "Notes from the editor: %s" % request["notes"] if request.get("notes") else "") if n]
    user = "Client: %s\nClips wanted: %s\nLength of each: %d to %d seconds\nThe video runs %s.\nTitle style: %s\n%s\n\nTranscript:\n%s" % (
        client_name, "every good moment, up to %d" % MOST if every else "%d (fewer is fine)" % want, lo, hi, _clock(total), "free" if request.get("titleStyle") == "free" else "howto", "\n".join(notes),
        "\n".join("%d  %s  %s" % (s["n"], _clock(s["s"]), s["text"]) for s in sents))
    data, usage = _ask(api_key, PICK_SYSTEM, user, PICK_SCHEMA)
    out, taken = [], []
    for c in data.get("clips") or []:
        a, b = c.get("first"), c.get("last")
        if not (isinstance(a, int) and isinstance(b, int) and 0 <= a <= b < len(sents)):
            continue
        rng = [sents[a]["s"], sents[b]["e"]]
        if rng[1] - rng[0] < 5 or any(rng[0] < y and x < rng[1] for x, y in taken):
            continue
        taken.append(rng)
        titles = [" ".join((c.get(k) or "").split()[:10])[:90] for k in ("title1", "title2", "title3")]
        titles = [t for t in titles if t]
        score = {k: max(1, min(10, int(c.get(k) or 1))) for k in GRADES}
        score["total"] = round((score["opening"] + score["payoff"] + score["alone"] + max(score["idea"], score["feeling"])) / 4, 1)      # one clear idea or real feeling: the better of the two counts
        if every and (score["total"] < LOW or rng[1] - rng[0] < min(SHORTEST, total) - 2):
            continue
        out.append({"score": score, "below": every and score["total"] < GOOD, "range": rng, "hook": (c.get("hook") or "")[:200], "why": (c.get("why") or "")[:300], "titles": titles,
                    "title": two_lines(titles[0] if titles else ""), "kindOf": c.get("kind") or "",
                    "suggest": c.get("style") or "", "suggestWhy": (c.get("styleWhy") or "")[:80]})
    out = sorted(sorted(out, key=lambda c: -c["score"]["total"])[:want], key=lambda c: c["range"][0])      # the best ones, then in the order they are said
    return out, usage


# ---------------------------------------------------------------- 2. write one edit
ICONS = "moon heart bolt check cross plus dumbbell clock drop sun person people brain doc chart up down lock warn question money building pill calendar search chat fire target phone food shield sad smile".split()
TYPES = "stat people chips count list strike versus compare trend meter level timeline note word name hero photo reveal blocks hologram page behind".split()
# The special scenes, and where each may be used. Anything else is dropped from the answer.
SPECIAL = {"reveal": lambda look, tier: True, "blocks": lambda look, tier: True,
           "hologram": lambda look, tier: look in ("explainer", "glass-lab", "3d-science") and tier != "basic",
           "page": lambda look, tier: look in ("explainer", "clinical-flat", "signal") and tier != "basic",
           "behind": lambda look, tier: look in ("signal", "glass-lab") and tier == "premium"}
SPECIAL_HELP = {
    "reveal": 'reveal    a "?" tile that flips to the answer. text = the answer (one to three words, as the speaker says it), label = "" or a two to four word plain label under the tile, word1 = the spoken word the flip lands on. Use it when the speaker sets up a question or a "the real reason is" and then names the answer.',
    "blocks": "blocks    cubes that build up to a number the speaker says. a = the number (a whole number from 3 to 24), label = what is being counted, prefix and suffix around the number. Only for a count of things, never a percentage or a dose.",
    "hologram": "hologram  always full screen: the thing being talked about as a slowly turning cloud of points in the dark. icon picks the shape: brain, heart, person (the body), pill (a DNA helix, for a compound, peptide, gene or molecule), drop (a cell). text = its name as the speaker says it. Optional live counter: label and a (with prefix, suffix), only for a number the speaker says. Use it once, on the organ, body system or compound the clip is about.",
    "page": 'page      always full screen: a research page with a highlighter over one line. text = the finding in the speaker\'s own words (up to about ten words), label = the small heading ("Study", "Trial", "Label", "Guideline"). Only when the speaker cites a study, a trial, a paper, a label or a guideline.',
    "behind": "behind    one huge word that sits behind the speaker's head and shoulders. text = one word, the concrete term the line hinges on (a name, a thing, a number word), exactly as said. At most one per clip, lasting 1.5 to 2.5 seconds, and not in the first second.",
}

EDIT_SYSTEM = """You are the motion graphics editor for a video studio. You are given one short talking-head clip as numbered words, and you write the graphics that play over it. A program draws them; you only choose what appears, on which word, and for how long. The look and tier of this edit are named in the notes; the program draws every type in that look's own materials, so you choose types for what is said, not for how they look.

Everything below "The graphics" is the house guide for this look: which type suits which kind of line, the three modes, and how to keep an edit lively. Follow it. Your answer uses a fixed form, so the guide's field names are replaced by the ones here. Every graphic has every field; put "" or 0 or false or [] in the ones its type does not use.

- type, mode ("over", "panel" or "full").
- at: the NUMBER of the word the graphic lands on, from the numbered list. Pick the word where the idea is actually said, not earlier.
- dur: seconds on screen.
- The other fields mean, per type:
  stat      a = the number, prefix and suffix around it (suffix "%" draws a bar), label, icon, bad = true for a bad number
  people    a = n, b = of (for "3 in 5": a 3, b 5), text
  chips, count    items: label and icon each; text = optional title
  list      items: label each; text = title; bad = true draws crosses instead of ticks
  timeline  items: label each; icon
  compare   items: label and value each; text = title; suffix = unit
  strike    text = the wrong idea, label = the right one (or ""), word1 = the spoken word the strike lands on, word2 = the spoken word the right one appears on
  versus    text = the crossed-out choice, label = the ticked one
  trend     down = true for a falling line; label = the big figure (like "2x"); text
  meter, level    a = from, b = to (0 to 100), icon, text
  note      label = the small kicker (like "Study"), text, icon
  word      text
  name      text = the name, label = the role
  hero      icon, text, and one or two more icons as items (icon only)
  photo     label
- In items, "word" is the spoken word that item appears on, written exactly as in the list, said at or after the graphic's own word. Use "" if it is never said aloud.
- Icons: moon heart bolt check cross plus dumbbell clock drop sun person people brain doc chart up down lock warn question money building pill calendar search chat fire target phone food shield sad smile.

Rules that are checked by a program after you answer, so respect them now:
- Something new about every 3 to 5 seconds of the clip, and never more than 7 seconds with nothing on screen, including the first 7 and the last 7 seconds.
- Each graphic lasts between 1.5 and 3.5 seconds, and there is at least half a second between the end of one and the start of the next. Check your "at" times against the word times before you answer.
- Mostly "over". No more than a third may be "full", none of those in the first second or the final second, and at least 2 seconds of speaker between two "full" graphics.
- Never the same type twice in a row. In a clip of 30 seconds or more, use at least five different types.
- Only numbers, names and claims the speaker actually says. Text on screen is short: a few words in Title Case, not a sentence.
- Every graphic shows something a viewer can point at: a number, a named thing (a product, a compound, a body part, a place), a step, a symptom, or two named things side by side. Never put an abstract takeaway or a turn of phrase on screen. "Same Lever", "Different Mechanisms", "Working Synergistically", "The Real Problem", "Here's Why" are all wrong: they are commentary, and they read as filler. If the speaker says two things work differently, show the two things by name, not the words "different mechanisms".
- "word" is the rarest type: at most one per clip, and only for a concrete term the speaker stresses, in the speaker's exact words. When a stretch has nothing concrete in it, show again the named thing the speaker is still talking about (as "hero", "chips" or "note"), not a summary of the point.
- Titles and kickers on cards are plain labels taken from the speaker's words ("Two Peptides", "Healing Stages"), never a verdict or a slogan.
- Do not use "name" unless the words give the speaker's name. Do not use "photo" unless the editor's notes ask for one.

"""

_S, _N, _B = {"type": "string"}, {"type": "number"}, {"type": "boolean"}
_ITEM = {"type": "object", "properties": {"label": _S, "icon": _S, "value": _N, "word": _S},
         "required": ["label", "icon", "value", "word"], "additionalProperties": False}
_G = {"type": {"type": "string", "enum": TYPES}, "mode": {"type": "string", "enum": ["over", "panel", "full"]},
      "at": {"type": "integer"}, "dur": _N, "text": _S, "label": _S, "icon": _S, "a": _N, "b": _N,
      "prefix": _S, "suffix": _S, "bad": _B, "down": _B, "word1": _S, "word2": _S, "items": {"type": "array", "items": _ITEM}}
# every field is required: the API rejects a form with many optional fields as too complex
EDIT_SCHEMA = {
    "type": "object",
    "properties": {"graphics": {"type": "array", "items": {
        "type": "object", "properties": _G, "required": list(_G), "additionalProperties": False}}},
    "required": ["graphics"], "additionalProperties": False,
}


def _core(w):
    return re.sub(r"[^a-z0-9]", "", (w or "").lower())


def clean_graphics(raw, words, look=None):
    """Claude's answer -> graphics reel_edit.py accepts. `words` are this clip's words (source time).
    Anything that does not check out is dropped or trimmed rather than passed on."""
    out = []
    for g in raw or []:
        at, ty = g.get("at"), g.get("type")
        if ty not in TYPES or not isinstance(at, int) or not 0 <= at < len(words):
            continue
        said_after = {_core(w["w"]) for w in words[at:]} - {""}
        txt = lambda k: (g.get(k) or "").strip()[:60] if isinstance(g.get(k), str) else ""
        num = lambda k: g.get(k) if isinstance(g.get(k), (int, float)) and not isinstance(g.get(k), bool) else 0
        icon = g.get("icon") if g.get("icon") in ICONS else None
        said = lambda k: g.get(k) if _core(g.get(k)) in said_after else None
        n = {"type": ty, "start": round(words[at]["s"], 3), "dur": max(1.2, min(3.5, float(num("dur") or 2.5))), "said": words[at]["w"]}
        if g.get("mode") in ("over", "panel", "full"):
            n["mode"] = g["mode"]
        items = [it for it in (g.get("items") or []) if isinstance(it, dict)][:4]
        iw = lambda it: [it["word"]] if _core(it.get("word")) in said_after else []
        ii = lambda it: it.get("icon") if it.get("icon") in ICONS else "check"
        lab = lambda it: (it.get("label") or "").strip()[:40]
        f = {}
        if ty in SPECIAL and not (look and SPECIAL[ty](look[0], look[2])):
            continue
        if ty == "reveal":
            f = {"text": txt("text"), "kicker": txt("label"), "hit_word": said("word1")}
        elif ty == "blocks":
            if not 3 <= num("a") <= 24: continue
            f = {"value": int(num("a")), "label": txt("label"), "prefix": txt("prefix"), "suffix": txt("suffix"), "tone": "bad" if g.get("bad") else None}
        elif ty == "hologram":
            f = {"icon": icon or "target", "text": txt("text"), "label": txt("label") if num("a") else None, "value": num("a") or None, "prefix": txt("prefix"), "suffix": txt("suffix")}
            n["mode"] = "full"
        elif ty == "page":
            f = {"text": txt("text"), "kicker": txt("label") or "Study"}; n["mode"] = "full"
        elif ty == "behind":
            f = {"text": txt("text").split()[0] if txt("text") else ""}; n.pop("mode", None); n["dur"] = min(2.5, n["dur"])
        elif ty == "stat":
            f = {"value": num("a"), "prefix": txt("prefix"), "suffix": txt("suffix"), "label": txt("label"), "icon": icon, "tone": "bad" if g.get("bad") else None}
        elif ty == "people":
            f = {"n": int(num("a")), "of": int(num("b")) or 5, "text": txt("text")}
        elif ty in ("chips", "count"):
            f = {"items": [[ii(it), lab(it)] + iw(it) for it in items if lab(it)], "text": txt("text")}
        elif ty in ("list", "timeline"):
            f = {"items": [[lab(it)] + iw(it) for it in items if lab(it)][:3 if ty == "list" else 4], "text": txt("text"),
                 "mark": "cross" if g.get("bad") and ty == "list" else None, "icon": icon if ty == "timeline" else None}
        elif ty == "compare":
            f = {"items": [[lab(it), it.get("value") if isinstance(it.get("value"), (int, float)) else 0] + iw(it) for it in items if lab(it)],
                 "text": txt("text"), "unit": txt("suffix")}
        elif ty == "strike":
            f = {"wrong": txt("text"), "right": txt("label"), "hit_word": said("word1"), "right_word": said("word2") if txt("label") else None}
        elif ty == "versus":
            f = {"left": txt("text"), "right": txt("label")}
        elif ty == "trend":
            f = {"dir": "down" if g.get("down") else "up", "big": txt("label"), "text": txt("text")}
        elif ty in ("meter", "level"):
            f = {"from": num("a"), "to": num("b"), "icon": icon, "text": txt("text")}
        elif ty == "note":
            f = {"kicker": txt("label"), "text": txt("text"), "icon": icon}
        elif ty == "word":
            f = {"text": txt("text")}
        elif ty == "name":
            f = {"name": txt("text"), "role": txt("label")}
        elif ty == "hero":
            f = {"icon": icon or "check", "text": txt("text"), "also": [it["icon"] for it in items if it.get("icon") in ICONS][:2]}
        elif ty == "photo":
            f = {"label": txt("label") or txt("text")}
        if "items" in f and len(f["items"]) < 2:
            continue
        if ty in ("strike", "versus", "word", "name", "reveal", "page", "behind", "hologram") and not (f.get("wrong") or f.get("left") or f.get("text") or f.get("name")):
            continue
        n.update({k: v for k, v in f.items() if v not in (None, "", [])})
        if n.get("mode") == "panel" and n.get("text") and ty in ("stat", "list", "chips", "count", "compare", "timeline", "meter", "level", "people", "trend"):
            n["title"] = n.pop("text")      # a panel has one title line; "text" would print it twice
        out.append(n)
    out.sort(key=lambda g: g["start"])
    return out


def write_edit(words, request, brand, client_name, api_key, problems=None, previous=None, comments=None, look=None):
    """words: this clip's words in source time. Returns (graphics, usage)."""
    if not api_key:
        raise BrainError("There is no Claude key on the studio Mac, so the graphics could not be written. Captioned Clips still work.")
    guide = open(os.path.join(HERE, "edit", "GRAPHICS.md")).read()
    t0 = words[0]["s"]
    listing = "\n".join("%d  %5.1fs  %s" % (i, w["s"] - t0, w["w"]) for i, w in enumerate(words))
    want = request.get("graphics")
    extra = [k for k in SPECIAL if look and SPECIAL[k](look[0], look[2])]
    special = ("Look: %s, %s tier. Besides the everyday types, these special scenes are available in this look. Use one where the words truly call for it, "
               "never to fill a gap, and no more than two special scenes in a clip:\n  %s\nDo not use any other special type: %s." % (
                   look[0], look[2], "\n  ".join(SPECIAL_HELP[k] for k in extra), ", ".join(k for k in SPECIAL if k not in extra) or "none")) if look else \
        "Do not use these types: %s." % ", ".join(SPECIAL)
    notes = [n for n in ("Client: %s" % client_name, special,
                         "The clip runs about %d seconds." % round(words[-1]["e"] - t0),
                         "Number of graphics the editor asked for: %s" % want if want else "",
                         "This client has no warning color, so do not use tone \"bad\"." if not brand.get("warning") else "",
                         "Must include: %s" % request["mustInclude"] if request.get("mustInclude") else "",
                         "Avoid: %s" % request["avoid"] if request.get("avoid") else "",
                         "Notes from the editor: %s" % request["notes"] if request.get("notes") else "") if n]
    user = "%s\n\nWords, numbered, with the second each is said:\n%s" % ("\n".join(notes), listing)
    if problems:
        user += "\n\nYour last answer was checked and these problems were found. Fix every one and return the full list again:\n- %s\n\nYour last answer:\n%s" % (
            "\n- ".join(problems[:20]), json.dumps(previous or [])[:6000])
    if comments:
        user += ("\n\nA person on the team watched the last version of this edit and left the comments below. Their comments outrank "
                 "every rule above, including how many graphics to use and how long the screen may go without one. Do exactly what "
                 "they ask. Keep everything they did not mention as it was. Return the full list again.\n- %s" % "\n- ".join(comments[:20]))
        if not problems:
            user += "\n\nThe last version:\n%s" % json.dumps(previous or [])[:6000]
    data, usage = _ask(api_key, EDIT_SYSTEM + guide, user, EDIT_SCHEMA)
    return clean_graphics(data.get("graphics"), words, look), usage


# ----------------------------------------------------------------------------- The Fifth Horseman: hook text
HOOK_SYSTEM = """You typeset the hook of a short vertical video: the first few seconds, where the speaker's own opening words appear on screen as they are said. A program draws them. You only decide how the words are grouped and which ones are big.

You get the clip's opening words, numbered, with the second each is said.

1. Decide where the hook ends. It is the opening thought: one or two sentences, ending where a sentence ends, between 3 and 8 seconds in. If the first sentence runs past 8 seconds, end at the nearest natural pause before that.
2. Split every word of the hook, in order and with none skipped, into stacks. A stack is one phrase of 1 to 5 words that is on screen together, so break where the speaker's phrasing breaks. A new stack about every 0.5 to 1.5 seconds.
3. In each stack pick the big line: one word, or two words that belong together ("But wait", "North Idaho", "Lake Norman"). It is the word that carries the meaning: a noun, a name, a number, a strong verb or adjective. Never an article, a preposition, a pronoun or "is/are/was" on its own, unless the stack has nothing else. The other words of the stack are drawn small above and below it.
4. accent: true on the stacks whose big line the whole hook hinges on. At most half of the stacks, and at least one.
5. turn: true on at most one stack, the one where the line pivots or lands its surprise ("not", "but", "never", "wouldn't", "until", "except", the answer to the question). false everywhere if there is no such moment.

The words are shown exactly as spoken. You never write, fix or add a word: you only give word numbers."""
HOOK_SCHEMA = {"type": "object", "properties": {"stacks": {"type": "array", "items": {"type": "object", "properties": {
    "first": {"type": "integer"}, "last": {"type": "integer"}, "bigFirst": {"type": "integer"}, "bigLast": {"type": "integer"}, "accent": _B, "turn": _B},
    "required": ["first", "last", "bigFirst", "bigLast", "accent", "turn"], "additionalProperties": False}}},
    "required": ["stacks"], "additionalProperties": False}


def clean_hook(raw, words):
    """Claude's answer -> the hook reel_edit.py draws: every word once, in order, in source time. None if it does not hold up."""
    stacks, at, turned = [], 0, False
    for st in (raw or [])[:14]:
        a, b = st.get("first"), st.get("last")
        if not isinstance(a, int) or not isinstance(b, int) or a != at or b < a or b >= len(words):
            break                                            # a gap, an overlap or a word that is not there: stop at the last good stack
        b = min(b, a + 5)
        x, y = st.get("bigFirst"), st.get("bigLast")
        x = x if isinstance(x, int) and a <= x <= b else b
        y = min(y, x + 1) if isinstance(y, int) and x <= y <= b else x
        turn = bool(st.get("turn")) and not turned
        turned = turned or turn
        stacks.append({"words": [[words[i]["w"], round(words[i]["s"], 3)] for i in range(a, b + 1)], "big": [x - a, y - a], "accent": bool(st.get("accent")), "turn": turn})
        at = b + 1
        if words[b]["e"] - words[0]["s"] > 8.5:
            break
    if not stacks or at < 2:
        return None
    if not any(s["accent"] for s in stacks):
        stacks[-1]["accent"] = True
    end = words[at - 1]["e"] + 0.12
    if at < len(words):
        end = min(end, words[at]["s"] - 0.02) if words[at]["s"] - words[at - 1]["e"] < 0.14 else end
    return {"stacks": stacks, "end": round(max(end, words[0]["s"] + 1.2), 3)}


def fallback_hook(words):
    """Without Claude: the first sentence in stacks of three words, the longest word of each made big."""
    n = next((i + 1 for i, w in enumerate(words) if SENTENCE_END.search(w["w"]) and w["e"] - words[0]["s"] >= 2.5), min(len(words), 12))
    n = max(2, min(n, 18)); raw = []
    for a in range(0, n, 3):
        b = min(n - 1, a + 2); k = max(range(a, b + 1), key=lambda i: len(_core(words[i]["w"])))
        raw.append({"first": a, "last": b, "bigFirst": k, "bigLast": k, "accent": a == 0, "turn": False})
    return clean_hook(raw, words)


def write_hook(words, brand, client_name, api_key, comments=None, previous=None):
    """words: this clip's words in source time. Returns (hook, usage)."""
    first = [w for w in words if w["s"] - words[0]["s"] <= 11][:60]
    if not api_key:
        return fallback_hook(first), None
    t0 = first[0]["s"]
    user = "Client: %s\n\nThe opening words, numbered, with the second each is said:\n%s" % (
        client_name, "\n".join("%d  %5.2fs  %s" % (i, w["s"] - t0, w["w"]) for i, w in enumerate(first)))
    if comments:
        user += ("\n\nA person on the team watched the last version and left the comments below. Do exactly what they ask and keep the rest as it was.\n- %s"
                 "\n\nThe last version:\n%s" % ("\n- ".join(comments[:20]), json.dumps(previous or {})[:4000]))
    data, usage = _ask(api_key, HOOK_SYSTEM, user, HOOK_SCHEMA)
    return clean_hook(data.get("stacks"), first) or fallback_hook(first), usage


# ----------------------------------------------------------------------------- Black Bars: the title in the top bar
BARS_SYSTEM = """You write the title that sits above a short talking-head video for its whole length. The video plays in a band across the middle of a black frame and the title is typed in the black above it, in a light typeface with one phrase in bold.

You get the clip's working title, if it has one, and what the speaker says.

1. text: the title, 5 to 11 words, sentence case, no full stop, no quotation marks, no emoji, no hashtags. If a working title is given and it is a fair description of the clip, use it word for word. Otherwise write one in the studio's usual shape: "How to [the result the viewer wants] without [the cost or mistake they fear]", or a plain first-person line when the clip is a story ("I gave AI 24 weeks to make me stage-ready"). Only promise what the speaker actually says. No invented numbers, names or claims.
2. bold: the one phrase inside text, copied exactly, that a person scrolling past must catch: 2 to 5 words in a row. It is the result ("support injury healing", "build resilience") or the surprising part ("without tobacco's cancer risk"), never just "How to"."""
BARS_SCHEMA = {"type": "object", "properties": {"text": _S, "bold": _S}, "required": ["text", "bold"], "additionalProperties": False}


def clean_bar_title(raw, fallback=""):
    text = " ".join(str((raw or {}).get("text") or "").replace('"', "").split()).rstrip(".") or " ".join((fallback or "").split())
    bold = " ".join(str((raw or {}).get("bold") or "").split())
    if not text:
        return None
    if bold.lower() not in text.lower() or len(bold.split()) > 6:
        bold = ""
    return {"text": " ".join(text.split()[:14]), "bold": bold}


def write_bar_title(title, words, client_name, api_key, comments=None, previous=None):
    """title: the clip's working title as one line (may be empty). Returns ({"text", "bold"}, usage)."""
    plain = clean_bar_title({"text": title}) or {"text": " ".join(w["w"] for w in words[:8]), "bold": ""}
    if not api_key:
        return plain, None
    user = "Client: %s\n\nWorking title: %s\n\nWhat the speaker says:\n%s" % (client_name, title or "(none)", " ".join(w["w"] for w in words)[:6000])
    if comments:
        user += ("\n\nA person on the team watched the last version and left the comments below. If a comment is about the title, do exactly what it asks; otherwise keep the last title as it was.\n- %s"
                 "\n\nThe last title:\n%s" % ("\n- ".join(comments[:20]), json.dumps(previous or {})[:1000]))
    data, usage = _ask(api_key, BARS_SYSTEM, user, BARS_SCHEMA, effort="low", max_tokens=2000)
    return clean_bar_title(data, title) or plain, usage
