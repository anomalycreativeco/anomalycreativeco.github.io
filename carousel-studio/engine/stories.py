"""Find, write and grade carousel stories with Claude.

Three separate passes so the writer never grades its own work:
  find  - every thread in the transcript that can carry a carousel on its own
  write - one carousel per thread: hook, build, payoff, lines taken from the transcript
  grade - a separate pass scores each one 1-10 on the rubric
The API key comes from the runner (Keychain); with no key, `stub` mode returns fixtures so the
pipeline and the hub can be tested end to end.
"""
import json
import concurrent.futures as cf

MODEL = "claude-opus-5-5"
MIN_SLIDES = 4    # the floor; above it the story decides
MAX_SLIDES = 20   # Instagram's limit for one carousel

HOUSE_RULES = """You make split-screen Instagram carousels for Anomaly Creative & Co., a content agency.
Each slide is two video stills stacked, one transcript line on each.

Hard rules:
- The words on screen come from the transcript. You may trim filler ("like", "you know", false starts),
  tighten, join two nearby lines from the same speaker, and take small liberties so a line reads cleanly: a
  connecting word, a plainer word for the same thing, a change of tense or person. It must still be the
  speaker's own words and meaning: never add a claim, number, name or fact they did not say, and never drop a
  hedge or negative that changes the meaning ("probably", "not", "almost").
- One story per carousel: hook (slide 1 top) -> each line builds on the one before -> payoff on the last slide.
  Name the thread in one sentence first; every line must serve it or it is cut. Never a best-quotes grab bag.
- Slide 1 top is the hook: the most tension-filled line on this thread, a turn or contrast, a hard number if
  there is one, under about 12 words, never a line that describes the clip ("Today we talk about...").
- Length follows the story: as many slides as it takes to tell this thread well, never fewer than 4 (Instagram
  allows 20). There is no usual number. Don't pad with lines that repeat or wander, and don't cut the build
  short or skip a step the payoff depends on just to stay short.
- Lines are 4 to 14 words, plain, no AI-sounding phrasing.
- At most one highlight per slide, marked with {braces}, 1 to 3 words, on the punch only (the number, the
  surprise, the payoff). A slide with no real punch gets none. Never highlight setup lines.
- No captions, hashtags or post copy of any kind. Slides only.
Patterns to use when the transcript has them:
- Numbered framework: the video lays out N steps/parts -> "It has 4 parts..." then one part per slide
  (label top, plain meaning bottom).
- Contrast pairs: a repeated "not this / this" -> the same two-line frame every slide, flipped on the last.
"""


def _client(api_key):
    import anthropic
    return anthropic.Anthropic(api_key=api_key, max_retries=3, timeout=600)


def _ask(client, system, user, schema, effort="high", images=None):
    """One structured call: streamed, adaptive thinking, JSON out, server-side refusal fallback."""
    content = []
    for img in images or []:
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": img}})
    content.append({"type": "text", "text": user})
    with client.beta.messages.stream(
        model=MODEL, max_tokens=32000,
        betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        thinking={"type": "adaptive"},
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": content}],
    ) as stream:
        msg = stream.get_final_message()
    if msg.stop_reason == "refusal":
        raise RuntimeError("Claude declined this request")
    if msg.stop_reason == "max_tokens":
        raise RuntimeError("Claude's answer was cut off (max_tokens)")
    text = next(b.text for b in msg.content if b.type == "text")
    return json.loads(text), {"in": msg.usage.input_tokens, "out": msg.usage.output_tokens,
                              "cache_read": getattr(msg.usage, "cache_read_input_tokens", 0) or 0}


def transcript_text(segments, speakers=None):
    """'[123.4] (Josh) text' lines. speakers: {segment_index: label}."""
    out = []
    for i, s in enumerate(segments):
        who = (speakers or {}).get(i)
        out.append("[%.1f]%s %s" % (s["start"], " (%s)" % who if who else "", s["text"].strip()))
    return "\n".join(out)


def _system(client_cfg, cast_note, transcript, examples):
    rules = "\n".join("- " + r for r in (client_cfg.get("rules") or []))
    ex = ""
    if examples:
        ex = "\nHow this client's carousels were judged before (learn from these):\n" + "\n".join(
            "- %s: \"%s\" (%s)%s" % (e["decision"], e.get("hook", ""), e.get("topic", ""),
                                     " - " + ", ".join(e.get("reasons") or []) + (" - " + e["note"] if e.get("note") else "")
                                     if e["decision"] == "declined" else "") for e in examples[-25:])
    about = (client_cfg.get("bio") or "").strip()
    terms = list(client_cfg.get("terms") or []) + sorted(set((client_cfg.get("glossary") or {}).values()))
    misheard = "; ".join('"%s" means %s' % (k, v) for k, v in (client_cfg.get("glossary") or {}).items())
    vocab = ""
    if terms:
        vocab = ("Terms this client uses, spelled this way on screen: %s.\n" % ", ".join(terms)
                 + ("The transcript sometimes mishears them: %s. Use the correct term on screen; it counts as "
                    "what they said.\n" % misheard if misheard else "")
                 + "These are real terms from their field: never treat one as an error or a made-up word.\n")
    return (HOUSE_RULES + "\nClient: %s\n%s%s%s\nPeople in this video: %s\n%s\n\nTRANSCRIPT (seconds, speaker if known):\n%s"
            % (client_cfg.get("name", ""), ("About them: " + about + "\n") if about else "", vocab,
               ("Client rules:\n" + rules) if rules else "", cast_note, ex, transcript))


THREADS = {"type": "object", "additionalProperties": False, "required": ["threads"], "properties": {"threads": {
    "type": "array", "items": {"type": "object", "additionalProperties": False,
                               "required": ["topic", "thread", "start", "end", "pattern"],
                               "properties": {"topic": {"type": "string"}, "thread": {"type": "string"},
                                              "start": {"type": "number"}, "end": {"type": "number"},
                                              "pattern": {"type": "string", "enum": ["story", "argument", "framework", "contrast"]}}}}}}

PANEL = {"type": "object", "additionalProperties": False, "required": ["text", "start", "end", "speaker"],
         "properties": {"text": {"type": "string"}, "start": {"type": "number"}, "end": {"type": "number"},
                        "speaker": {"type": "string"}}}
DRAFT = {"type": "object", "additionalProperties": False, "required": ["topic", "thread", "slides"], "properties": {
    "topic": {"type": "string"}, "thread": {"type": "string"},
    "slides": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["top", "bottom"],
                                          "properties": {"top": PANEL, "bottom": PANEL}}}}}
GRADES = {"type": "object", "additionalProperties": False, "required": ["grades"], "properties": {"grades": {
    "type": "array", "items": {"type": "object", "additionalProperties": False,
                               "required": ["index", "hook", "build", "payoff", "alone", "faithful", "reason"],
                               "properties": {"index": {"type": "integer"}, "hook": {"type": "integer"},
                                              "build": {"type": "integer"}, "payoff": {"type": "integer"},
                                              "alone": {"type": "integer"}, "faithful": {"type": "integer"},
                                              "reason": {"type": "string"}}}}}}
FACES = {"type": "object", "additionalProperties": False, "required": ["faces"], "properties": {"faces": {
    "type": "array", "items": {"type": "object", "additionalProperties": False,
                               "required": ["index", "ok", "gesture", "issue"],
                               "properties": {"index": {"type": "integer"}, "ok": {"type": "boolean"},
                                              "gesture": {"type": "boolean"}, "issue": {"type": "string"}}}}}}


def find_write_grade(api_key, client_cfg, segments, cast_note, speakers=None, examples=None, taken=None, log=print):
    """Returns (drafts, usage). Each draft: topic, thread, slides, score{...}, reason."""
    client = _client(api_key)
    system = _system(client_cfg, cast_note, transcript_text(segments, speakers), examples)
    usage = []
    taken_note = ("\nAlready made from this video, do not repeat: " + "; ".join(taken)) if taken else ""
    found, u = _ask(client, system,
                    "List every thread in this transcript that can carry a carousel on its own: a claim with its reason, "
                    "a story with an ending, a list or framework, or a repeated contrast. Each needs a strong hook line, "
                    "material that builds, and a payoff line, all spoken in the video. Skip housekeeping (channel news, "
                    "sponsor reads, greetings). Threads must not overlap. topic = 2 to 4 words, title case, plain "
                    "(e.g. 'Sleep and Hormones'). start/end = the seconds the material spans." + taken_note, THREADS)
    usage.append(u)
    threads = found["threads"]
    log("found %d threads" % len(threads))

    def write(th):
        d, u2 = _ask(client, system,
                     "Write the carousel for this thread.\nTopic: %s\nThread: %s\nPattern: %s\nMaterial around %.0f-%.0f s.\n"
                     "At least %d slides, at most %d; between those, as many as this thread needs to land, with no padding. For every panel give the exact text, the start/end seconds it is spoken (from the "
                     "transcript timestamps) and the speaker label%s. If the video has two people, slide 1 must have one "
                     "panel from each, each with their own real line.\nBefore you finish, read it as someone who never saw the "
                     "video: if any slide leans on something the carousel never shows (a decision, an event, what changed "
                     "between two slides), add the slide that says it, in the speaker's words."
                     % (th["topic"], th["thread"], th["pattern"], th["start"], th["end"], MIN_SLIDES, MAX_SLIDES,
                        " as shown in the transcript" if speakers else " ('main' if unsure)"), DRAFT)
        usage.append(u2)
        return d

    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        drafts = [f.result() for f in [ex.submit(write, th) for th in threads]]
    usage.append(grade(client, system, drafts))
    return drafts, usage


def grade(client, system, drafts):
    """The separate grading pass: scores each draft 1-10 on the rubric, in place. Returns usage."""
    listing = "\n\n".join("#%d %s\nThread: %s\n%s" % (i, d["topic"], d.get("thread") or d["topic"], "\n".join(
        "Slide %d: %s / %s" % (k + 1, s["top"]["text"], s["bottom"]["text"]) for k, s in enumerate(d["slides"])))
        for i, d in enumerate(drafts))
    graded, u = _ask(client, system,
                     "You are grading carousels someone else wrote from this transcript. Score each 1-10:\n"
                     "hook = stops the scroll (tension, turn, hard number, short; low if it describes the clip)\n"
                     "build = one thread, each line leads to the next, nothing off-topic; low if it is padded with repeats or "
                     "if it skips a step the payoff needs\n"
                     "payoff = lands what the hook promised, a clear takeaway\n"
                     "alone = makes sense to someone who never saw the video\n"
                     "faithful = the meaning matches what was said and it is clearly their words (light rewording for flow is fine)\n"
                     "Be strict: 7 means good enough to post. reason = one short sentence on the weakest part.\n\n"
                     + listing, GRADES)
    by = {g["index"]: g for g in graded["grades"]}
    for i, d in enumerate(drafts):
        g = by.get(i) or {}
        parts = {k: int(g.get(k, 0)) for k in ("hook", "build", "payoff", "alone", "faithful")}
        d["score"] = dict(parts, total=round(sum(parts.values()) / 5.0, 1))
        d["reason"] = g.get("reason", "")
    return u


def grade_existing(api_key, client_cfg, segments, cast_note, carousels, speakers=None, examples=None):
    """Rate carousels that were made before Carousel Studio (imports). Mutates and returns them."""
    client = _client(api_key)
    system = _system(client_cfg, cast_note, transcript_text(segments, speakers), examples)
    u = grade(client, system, carousels)
    return carousels, [u]


def face_check(api_key, jpegs_b64):
    """Second look at the pinned panels, as they will be cropped. Returns [{index, ok, gesture, issue}]."""
    client = _client(api_key)
    res, _ = _ask(client, "You check stills for a social media carousel.",
                  "Image i is panel %s. For each: ok = the person is clearly the subject (not small in a corner with a desk, "
                  "paper or table filling the panel), calm face, eyes open, mouth closed or naturally smiling, "
                  "no grimace, no hand on the face, not mid-blink, not a title card, no caption or subtitle text burned into "
                  "the picture (writing on a whiteboard or paper behind them is fine). gesture = the person is pointing, "
                  "counting on fingers, holding something up, or making a hand sign that means something specific "
                  "(hands resting or a small natural movement is not a gesture). issue = a few words, or ''."
                  % ", ".join(str(i) for i in range(len(jpegs_b64))), FACES, effort="low", images=jpegs_b64)
    return res["faces"]


ANGLES = {"type": "object", "additionalProperties": False, "required": ["angles"], "properties": {"angles": {
    "type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["index", "ok", "issue"],
                               "properties": {"index": {"type": "integer"}, "ok": {"type": "boolean"},
                                              "issue": {"type": "string"}}}}}}


def angle_check(api_key, pairs_b64):
    """One look per camera angle (two stills each): can this shot carry a carousel panel? Returns [{index, ok, issue}]."""
    client = _client(api_key)
    imgs = [im for pair in pairs_b64 for im in pair]
    groups = "; ".join("angle %d = images %s" % (i, ", ".join(str(sum(len(x) for x in pairs_b64[:i]) + k)
                                                             for k in range(len(pr)))) for i, pr in enumerate(pairs_b64))
    res, _ = _ask(client, "You check camera shots from a video for a social media carousel.",
                  "Each image is one carousel panel exactly as it will be cropped from a camera angle of one video (%s). "
                  "For each angle: ok = the person is clearly the subject of the panel: head and shoulders well inside the "
                  "picture, roughly centred, taking up a good share of it, facing roughly toward the camera. Not ok: the "
                  "person small or pushed into a corner or edge while a desk, paper, table, product or empty space fills "
                  "most of the panel; writing at a desk or on paper; at a whiteboard; a cutaway; cut off by the edge. "
                  "issue = a few words, or ''." % groups, ANGLES, effort="low", images=imgs)
    return res["angles"]


def stub_drafts(fixtures):
    """No API key: use existing plans (e.g. the imported carousels) as drafts, with neutral scores."""
    out = []
    for f in fixtures:
        slides = [{"top": dict(s["top"]), "bottom": dict(s["bottom"])} for s in f["slides"]]
        for s in slides:
            for p in s.values():
                p.setdefault("speaker", "main")
        out.append({"topic": f["topic"], "thread": f.get("thread", f["topic"]), "slides": slides,
                    "score": {"hook": 8, "build": 8, "payoff": 8, "alone": 8, "faithful": 8, "total": 8.0},
                    "reason": "Sample score (no API key on this Mac)"})
    return out
