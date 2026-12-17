#!/usr/bin/env python3
"""
Shoot Tracker sync for the Studio Hub (shoots.html).

    python3 scripts/sync_shoots.py --plan     # print the calendar windows to read (JSON)
    python3 scripts/sync_shoots.py            # normal run: count and write hub/shoots
    python3 scripts/sync_shoots.py --dry      # count and print the totals, write nothing
    python3 scripts/sync_shoots.py --events FILE [FILE ...] --dry   # count from given files

How a run works (the `shoot-tracker-sync` scheduled task does this every day)
  1. The task asks this script for the windows (--plan) and reads each one from
     the Anomaly - Filming calendar with the Google Calendar connector.
  2. Large connector results are saved to disk by Claude Code on their own;
     small ones the task saves into the inbox folder. This script picks up both,
     so no event is ever retyped by hand.
  3. The history from START is rebuilt on every run, so moved or deleted entries
     correct themselves: the last eight weeks are re-read every day and the whole
     year every Monday (older windows come from a local copy in between). The
     result is one Firestore doc, hub/shoots.

Clients: the text after "//" in a title is the client ("Sam - Listing // ABC (Site)"
  is ABC). Client names follow the Deal Tracker (the "2026 ACTUAL" and "2027 ACTUAL"
  tabs): client_aliases.json on this Mac maps calendar shorthand to the tracker's
  name, {"ABC": "ABC Homes"}. A client the tracker does not list keeps
  its calendar spelling and is marked on the page. The names and the aliases stay
  on this Mac, out of this public repo.

Counting rules (Daniel's brief, Dec 14 2026)
  1. A shoot counts when the title follows NAME - SHOOT: a crew name, then a dash.
     The space before the dash is optional ("Sam- Example" counts). A title that
     starts with a name and has no dash after it ("Sam Example") does not count
     and is listed under Needs a name (Daniel, Dec 14 2026: "only track events
     following the new format NAME - SHOOT").
  2. Joint titles (Sam + Montana, Sam & Daniel) count once for each person.
  3. "Eddie or Montana" counts for neither until one name is picked.
  4. Titles with a word starting HOLD, TENT, TRAINING, DELIVERY or SETUP are skipped
     (so "tentative" is skipped and "Content" is not).
  5. Only entries that have ended count. Eastern time, weeks run Monday to Sunday.
     The page applies the "has ended" test, so today's shoots appear as they finish.
  6. One calendar entry is one shoot, on the day it starts.

The repo is public: no sync key, no calendar id and no shoot data live in this
file. Never prints the sync key. Stdlib only.
"""
import argparse, glob, json, os, re, sys, time
import urllib.error, urllib.request
from datetime import datetime, date, timedelta, timezone
from zoneinfo import ZoneInfo

FIRESTORE = "https://firestore.googleapis.com/v1/projects/anomaly-post-pipeline/databases/(default)/documents"
STATE_DIR = os.path.expanduser("~/Library/Application Support/anomaly-shoots")
INBOX = os.path.join(STATE_DIR, "inbox")
STATE_PATH = os.path.join(STATE_DIR, "state.json")
CACHE_PATH = os.path.join(STATE_DIR, "events_cache.json")      # trimmed calendar entries from the last good run
PENDING_PATH = os.path.join(STATE_DIR, "pending.json")         # which windows the current run is re-reading
ALIASES_PATH = os.path.join(STATE_DIR, "client_aliases.json")
TRACKER_NAMES_PATH = os.path.join(STATE_DIR, "deal_tracker_clients.json")   # refreshed from the workbook when it can be read
DEAL_TRACKER = os.path.expanduser("~/Dropbox/Anomaly Creative LLC/Deal Tracker.xlsx")
TRACKER_TABS = ("2026 ACTUAL", "2027 ACTUAL")
KEY_PATH = os.path.join(STATE_DIR, "synckey")                  # opens hub/shoots only; matched by the Firestore rule
TOOL_RESULTS = os.path.expanduser("~/.claude/projects/*/*/tool-results/*list_events*.txt")
CALENDAR_NAME = "Anomaly - Filming"

ET = ZoneInfo("America/New_York")
START = date(2026, 1, 1)                  # history goes back to the start of 2026 (Daniel, Dec 14 2026)
DEFAULT_FROM = date(2026, 10, 5)          # a Monday: when NAME - SHOOT titles became the norm; the page opens here
REFRESH_DAYS = 56                         # windows touching the last eight weeks are re-read every day
CREW = ["Eddie", "Sam", "Montana", "Daniel"]   # Daniel added Dec 14 2026
INVITED = ["Eddie", "Sam", "Montana"]     # Needs a name looks at invites for these three; Daniel is invited to most things
STAFF = {"tyler", "jessica"}              # other people whose name can lead a title
CREW_DOMAIN = "anomalycreativestudio.com"
SKIP_RE = re.compile(r"\b(HOLD|TENT|TRAINING|DELIVERY|SETUP)", re.I)
WINDOW_DAYS = 42                          # about 140 entries: under the connector's 250 cap, large enough to be saved to disk
FRESH_MINUTES = 45
DOC_HARD_LIMIT = 1_000_000


def lead_names(title):
    """Names at the start of a title, whether they are joined by 'or', and whether a dash follows them."""
    t, pos, names, is_or = title.strip(), 0, [], False
    while True:
        m = re.match(r"\s*([A-Za-z]+)\b", t[pos:])
        if not m:
            break
        names.append(m.group(1).lower())
        pos += m.end()
        c = re.match(r"\s*(\+|&|,|/|and\b|or\b)", t[pos:], re.I)
        if not c:
            break
        if c.group(1).lower() == "or":
            is_or = True
        pos += c.end()
    return names, is_or, bool(re.match(r"\s*[-\u2013\u2014]", t[pos:]))


def parse_time(node):
    """(start or end node) -> aware datetime in Eastern, and whether it is all-day."""
    if node.get("dateTime"):
        return datetime.fromisoformat(node["dateTime"].replace("Z", "+00:00")).astimezone(ET), False
    y, m, d = (int(x) for x in node["date"].split("-"))
    return datetime(y, m, d, tzinfo=ET), True


def week_end(d):
    """The Sunday that closes d's Monday-to-Sunday week."""
    return d + timedelta(days=6 - d.weekday())


def windows(today):
    out, a = [], START
    horizon = week_end(today) + timedelta(days=1)
    while a < horizon:
        b = min(a + timedelta(days=WINDOW_DAYS), horizon)
        out.append((a, b))
        a = b
    return out, horizon


def plan(today, full):
    """Windows to read this run, as (start, end) dates. Everything when `full` or when there is no local copy."""
    wins, horizon = windows(today)
    have_cache = os.path.exists(CACHE_PATH)
    if not (full or today.weekday() == 0 or not have_cache):
        wins = [w for w in wins if w[1] > today - timedelta(days=REFRESH_DAYS)]
    # the newest stretch again as one wide window, so its result is large enough to be saved to disk
    tail = (max(START, horizon - timedelta(days=42)), horizon)
    return wins, tail


def slim(e):
    """Keep only what the counting needs."""
    return {"id": e["id"], "status": e.get("status", ""), "summary": e.get("summary", ""),
            "start": {k: v for k, v in e["start"].items() if k in ("date", "dateTime")},
            "end": {k: v for k, v in e["end"].items() if k in ("date", "dateTime")},
            "attendees": [{"email": a.get("email", "")} for a in e.get("attendees") or []]}


def merge_with_cache(fetched):
    """Fetched entries replace the local copy inside the windows this run re-read; the rest comes from the copy."""
    try:
        with open(PENDING_PATH) as fh:
            spans = [(date.fromisoformat(a), date.fromisoformat(b)) for a, b in json.load(fh)["windows"]]
        with open(CACHE_PATH) as fh:
            cached = json.load(fh)
    except (OSError, ValueError, KeyError):
        return fetched
    ids = {e["id"] for e in fetched}
    reread = lambda d: any(a <= d < b for a, b in spans)
    kept = [e for e in cached if e["id"] not in ids and not reread(parse_time(e["start"])[0].date())]
    return fetched + kept


def norm(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def tracker_clients():
    """Client names from the Deal Tracker. Falls back to the last list read when the workbook can't be opened."""
    try:
        import openpyxl, warnings
        warnings.simplefilter("ignore")
        wb = openpyxl.load_workbook(DEAL_TRACKER, data_only=True, read_only=True)
        names = sorted({str(r[0]).strip() for tab in TRACKER_TABS if tab in wb.sheetnames
                        for r in wb[tab].iter_rows(min_row=2, max_col=1, values_only=True)
                        if r and r[0] and str(r[0]).strip() and not str(r[0]).startswith("Miscellaneous")})
        if names:
            with open(TRACKER_NAMES_PATH, "w") as fh:
                json.dump(names, fh)
            return names
    except Exception:
        pass
    try:
        with open(TRACKER_NAMES_PATH) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return []


def client_of(title, aliases):
    """('key', 'Name') from the text after //, or ('', '') when the title names no client."""
    if "//" not in title:
        return "", ""
    name = title.rsplit("//", 1)[1]
    name = re.split(r"\s+w/\s", name, 1)[0]
    name = re.sub(r"\s*\([^)]*\)\s*", " ", name).strip(" -")
    name = re.sub(r"\s+", " ", name)
    key = re.sub(r"[^a-z0-9]", "", name.lower())
    if key in aliases:
        name = aliases[key]
        key = re.sub(r"[^a-z0-9]", "", name.lower())
    return key, name


def load_events(paths):
    events, used = {}, 0
    for p in paths:
        try:
            with open(p) as fh:
                doc = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(doc, list):
            doc = {"events": doc, "summary": CALENDAR_NAME}
        if not isinstance(doc, dict) or doc.get("summary", CALENDAR_NAME) != CALENDAR_NAME:
            continue
        if doc.get("nextPageToken"):
            print("Skipped a calendar result that was cut off at the connector's limit.")
            continue
        used += 1
        for e in doc.get("events") or []:
            if e.get("id") and e.get("start") and e.get("end"):
                events[e["id"]] = slim(e)
    return list(events.values()), used


def build(events, today):
    horizon = week_end(today)
    shoots, needs = [], []
    try:
        with open(ALIASES_PATH) as fh:
            aliases = {re.sub(r"[^a-z0-9]", "", k.lower()): v for k, v in json.load(fh).items()}
    except (OSError, ValueError):
        aliases = {}
    tracker = {norm(n): n for n in tracker_clients()}
    for e in events:
        if e.get("status") == "cancelled":
            continue
        title = (e.get("summary") or "").strip()
        st, allday = parse_time(e["start"])
        en, _ = parse_time(e["end"])
        d = st.date()
        if d < START or d > horizon or not title:
            continue
        if SKIP_RE.search(title):
            continue
        names, is_or, dashed = lead_names(title)
        crew = [c for c in CREW if c.lower() in names]
        invited = sorted({c for c in INVITED for a in e.get("attendees") or []
                          if (a.get("email") or "").lower() == f"{c.lower()}@{CREW_DOMAIN}"},
                         key=INVITED.index)
        row = {"d": str(d), "s": "" if allday else st.strftime("%-I:%M %p"),
               "e": int(en.timestamp()), "t": title[:160]}
        fixable = d >= DEFAULT_FROM      # older entries predate the format; listing them would bury the real ones
        if not (crew and dashed and not is_or) and not fixable:
            continue
        if is_or and crew:
            needs.append({**row, "why": "or", "who": crew})
        elif crew and dashed:
            shoots.append({**row, "p": crew, "c": client_of(title, aliases)})
        elif crew:
            needs.append({**row, "why": "nodash", "who": crew})
        elif invited and not (names and names[0] in STAFF):
            needs.append({**row, "why": "noname", "who": invited})
    # one display name per client: the spelling used most often
    spellings = {}
    for s in shoots:
        k, name = s["c"]
        if k:
            spellings.setdefault(k, {}).setdefault(name, 0)
            spellings[k][name] += 1
    off = set()
    for s in shoots:
        k = s.pop("c")[0]
        if k:
            s["c"] = tracker.get(k) or max(spellings[k].items(), key=lambda kv: (kv[1], kv[0]))[0]
            if k not in tracker:
                off.add(s["c"])
    key = lambda r: (r["d"], r["e"], r["t"])
    return sorted(shoots, key=key), sorted(needs, key=key), sorted(off)


def totals(shoots, upto, now_ts):
    out = {}
    for c in CREW:
        mine = [s for s in shoots if c in s["p"] and str(DEFAULT_FROM) <= s["d"] <= str(upto) and s["e"] <= now_ts]
        out[c] = (len(mine), len({s["d"] for s in mine}))
    return out


def week_counts(events):
    out = {}
    for e in events:
        d = parse_time(e["start"])[0].date()
        k = str(d - timedelta(days=d.weekday()))
        out[k] = out.get(k, 0) + 1
    return out


def guard(events, today):
    """Refuse to publish a history with a hole in it (a calendar window that was not read)."""
    if not events:
        return "no calendar entries were found"
    weeks = week_counts(events)
    this_week = str(today - timedelta(days=today.weekday()))
    try:
        with open(STATE_PATH) as fh:
            prev = json.load(fh).get("weeks", {})
    except (OSError, ValueError):
        prev = {}
    for wk, n in prev.items():
        if wk < this_week and n >= 4 and weeks.get(wk, 0) == 0:
            return f"the week of {wk} had {n} entries last run and has none now"
    old = sum(n for wk, n in prev.items() if wk < this_week)
    new = sum(n for wk, n in weeks.items() if wk < this_week)
    if old and new < old * 0.85:
        return f"only {new} past entries were read, {old} last run"
    if not prev and min(weeks) > str(START + timedelta(days=14)):
        return "the start of the history (January 2026) is missing"
    return ""


def unread_window(fetched, today):
    """A window this run was asked to re-read that came back with nothing, or ''."""
    try:
        with open(PENDING_PATH) as fh:
            spans = json.load(fh)["windows"]
    except (OSError, ValueError, KeyError):
        return "no reading plan was made (run --plan first)"
    days = [str(parse_time(e["start"])[0].date()) for e in fetched]
    this_week = str(today - timedelta(days=today.weekday()))
    for a, b in spans:
        if a < this_week and not any(a <= d < b for d in days):
            return f"the calendar window {a} to {b} was not read"
    return ""


def http_json(url, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode() or "{}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--full", action="store_true", help="with --plan: re-read every window")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--events", nargs="*")
    args = ap.parse_args()

    now = datetime.now(ET)
    today = now.date()
    os.makedirs(INBOX, exist_ok=True)

    if args.plan:
        # a new run starts clean: anything left in the inbox is from an earlier run
        for p in glob.glob(os.path.join(INBOX, "*.json")):
            os.remove(p)
        wins, tail = plan(today, args.full)
        with open(PENDING_PATH, "w") as fh:
            json.dump({"windows": [[str(a), str(b)] for a, b in wins]}, fh)
        print(json.dumps({"inbox": INBOX, "windows": [{"startTime": f"{a}T00:00:00", "endTime": f"{b}T00:00:00"}
                                                      for a, b in wins + [tail]]}, indent=1))
        return 0

    if args.events:
        paths = args.events
    else:
        cutoff = time.time() - FRESH_MINUTES * 60
        if os.path.exists(PENDING_PATH):          # only results read after this run's plan
            cutoff = max(cutoff, os.path.getmtime(PENDING_PATH))
        paths = [p for p in glob.glob(TOOL_RESULTS) if os.path.getmtime(p) >= cutoff]
        paths += glob.glob(os.path.join(INBOX, "*.json"))
    events, used = load_events(paths)
    fetched = len(events)
    hole = "" if args.events else unread_window(events, today)
    if not args.events:
        events = merge_with_cache(events)
    print(f"Read {fetched} calendar entries from {used} file(s); {len(events)} in the history.")

    problem = "" if args.events else (hole or guard(events, today))
    if not events:
        problem = problem or "no calendar entries were found"
    if problem:
        print(f"NOT WRITTEN: {problem}. The hub keeps showing the last good sync.")
        return 2

    shoots, needs, off = build(events, today)
    last_full = today - timedelta(days=today.weekday() + 1)      # the Sunday before this week
    weeks = max(1, ((last_full - DEFAULT_FROM).days + 1) // 7)
    print(f"{DEFAULT_FROM} through {last_full} ({weeks} weeks):")
    for c, (n, days) in totals(shoots, last_full, now.timestamp()).items():
        print(f"  {c:8s} {n:4d} shoots   {n / weeks:4.1f} per week   {days:3d} days with a shoot")
    print(f"  Needs a name: {len(needs)}")
    print(f"  Clients not in the Deal Tracker: {', '.join(off) or 'none'}")

    data = json.dumps({"v": 1, "from": str(START), "def": str(DEFAULT_FROM), "crew": CREW, "shoots": shoots, "needs": needs, "offTracker": off},
                      separators=(",", ":"), ensure_ascii=False)
    assert len(data.encode()) < DOC_HARD_LIMIT, "hub/shoots would exceed the 1 MiB Firestore document cap"
    if args.dry:
        print("Dry run: nothing written.")
        return 0

    try:
        with open(KEY_PATH) as fh:
            key = fh.read().strip()
    except OSError:
        key = ""
    if not key:
        print("NOT WRITTEN: no sync key on this Mac.")
        return 3
    body = {"fields": {"syncKey": {"stringValue": key}, "at": {"integerValue": str(int(time.time() * 1000))},
                       "data": {"stringValue": data}}}
    try:
        http_json(f"{FIRESTORE}/hub/shoots", method="PATCH", body=body)
    except urllib.error.HTTPError as err:
        if err.code == 403:
            print("NOT WRITTEN: Firestore refused the write (403). The hub/shoots rule is not published yet.")
        else:
            print(f"NOT WRITTEN: Firestore answered {err.code}.")
        return 4
    except urllib.error.URLError as err:
        print(f"NOT WRITTEN: could not reach Firestore ({err.reason}).")
        return 4
    with open(STATE_PATH, "w") as fh:
        json.dump({"at": int(time.time()), "weeks": week_counts(events)}, fh)
    with open(CACHE_PATH, "w") as fh:
        json.dump(events, fh)
    if os.path.exists(PENDING_PATH):
        os.remove(PENDING_PATH)
    for p in glob.glob(os.path.join(INBOX, "*.json")):
        os.remove(p)
    print("Written to hub/shoots.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
