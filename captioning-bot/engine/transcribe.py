"""Speech to text on the studio Mac, with a start and end time for every word.

faster-whisper (the same engine Carousel Studio uses). It is NOT primed with the client's terms:
on the Josh Holyfield test a long term list made it invent repeated lines and write "A-MOTS-C"
for AMPK. It listens plainly and Claude fixes the terms afterwards. Returns a flat list of words:
[{"w": "There", "s": 0.0, "e": 0.18}, ...]  (seconds)."""
import json
import os

_MODEL = {}


def _model(name):
    if name not in _MODEL:
        from faster_whisper import WhisperModel
        _MODEL[name] = WhisperModel(name, device="cpu", compute_type="int8")
    return _MODEL[name]


def transcribe(video, hotwords=None, model_name="turbo", progress=None, cache=None):
    """cache: a path to keep the result in, so a re-run with a new look doesn't listen again."""
    if cache and os.path.exists(cache):
        return json.load(open(cache))
    segments, info = _model(model_name).transcribe(
        video, word_timestamps=True, vad_filter=True, language="en",
        condition_on_previous_text=False,      # stops a misheard line from repeating itself down the video
        hotwords=", ".join(hotwords) if hotwords else None)
    words = []
    for seg in segments:
        for w in (seg.words or []):
            text = w.word.strip()
            if text and words and (text[0] in "-–" or not any(c.isalnum() for c in text)):
                words[-1]["w"] += text          # "-related" or a stray comma belongs to the word before
                words[-1]["e"] = round(float(w.end), 3)
            elif text:
                words.append({"w": text, "s": round(float(w.start), 3), "e": round(float(w.end), 3)})
        if progress and info.duration:
            progress(min(0.99, seg.end / info.duration))
    data = {"duration": float(info.duration), "words": words}
    if cache:
        tmp = cache + ".part"
        json.dump(data, open(tmp, "w"))
        os.replace(tmp, cache)
    return data
