"""Starting looks. Client looks are kept in the hub (Firestore), not in this file; these are
what a new client starts from and what the studio Mac uses when the hub can't be reached."""

GENERAL = {
    "name": "General",
    "font": "Avenir Next Heavy", "size": 72, "letterSpacing": 0, "wordSpacing": 100,
    "text": "#FFFFFF", "outline": 5, "outlineColor": "#000000", "shadow": 6,
    "highlight": {"mode": "color", "color": "#F7C531"},     # none | color | box
    "position": 70,            # how far down the footage the captions sit, in percent
    "wordsPerLine": 3, "lines": 1, "maxWidth": 86,
    "casing": "asis",          # asis | upper | lower
    "punctuation": "hide",     # hide | keep
}


def merged(look):
    out = dict(GENERAL)
    out.update(look or {})
    out["highlight"] = dict(GENERAL["highlight"], **((look or {}).get("highlight") or {}))
    return out
