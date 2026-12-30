#!/usr/bin/python3
"""Client Request Alerts: tells the team in Slack when a client asks for something in the Hub.

Runs on the studio Mac (the M3) all the time. Once a minute it looks for:
  - listing requests   listingPortals/<client>/changes        (Property Listings)
  - website requests   ticketPortals/<client>/tickets         (Website Tickets)
and posts one message per client to the channel set in the hub (gear, Connections, "Client requests").

It never posts, counts or logs a private property (listingPortals/<client>/listingPrivate). Those are
for the owners only and show in the hub. Nothing in this file reads that collection. Keep it that way.

The bot holds no keys. Slack goes through the Shared Connection, and the hub sign-in is the one
Carousel Studio keeps in this Mac's Keychain (same as the Captioning Bot).

    /usr/bin/python3 runner.py            # run for good
    /usr/bin/python3 runner.py --once     # one look, then stop
    REQUEST_ALERTS_DRY=1 ...              # print messages instead of posting them
"""
import datetime
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
for _d in (os.path.join(os.path.dirname(HERE), "captioning-bot"), os.path.join(os.path.dirname(HERE), "shared-connection"), HERE):
    if os.path.isdir(_d) and _d not in sys.path:
        sys.path.insert(0, _d)
import store as ST                    # noqa: E402
import studio_connect as sc           # noqa: E402

sc.APP = "client-requests"
HUB = "https://anomalycreativeco.github.io/"
KC = "anomaly-studio-hub.carousel-studio"
DATA = os.path.expanduser("~/Library/Application Support/Anomaly Studio Hub/request-alerts")
EVERY = 60            # seconds between looks
SETTLE = 60           # wait this long after a client's last click, so five clicks make one message
SETTLE_MAX = 300      # but never hold a request longer than this
SETTINGS = "hub/requestAlerts"       # {channel, listings, tickets}; only owners can write it
STATUS = "hub/requestAlertsStatus"   # {at, error}: what the hub shows under the setting


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


# ---------------------------------------------------------------- small helpers
def secs(v):
    """Firestore time ("2026-12-30T15:04:05.123456Z") to seconds. Fractions vary in length, so never compare the text."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z$", v or "")
    if not m:
        return 0.0
    base = datetime.datetime.strptime(m[1], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc).timestamp()
    return base + float(m[2] or 0)


def iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def esc(v, cap=200):
    """Client text is only ever text in Slack: no @channel, no links, no formatting tricks."""
    v = re.sub(r"\s+", " ", str(v or "")).strip()
    v = v if len(v) <= cap else v[:cap - 1].rstrip() + "…"
    return v.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("*", "∗").replace("`", "'")


def and_list(a):
    return a[0] if len(a) == 1 else ", ".join(a[:-1]) + " and " + a[-1]


def nice_date(v):
    try:
        d = datetime.datetime.strptime(v or "", "%Y-%m-%d")
    except ValueError:
        return ""
    return d.strftime("%b ") + "%d, %d" % (d.day, d.year)


def since(db, col, field, cursor):
    """Documents in `col` whose time `field` is after the cursor, oldest first."""
    if isinstance(db, ST.LocalStore):
        rows = [(i, d) for i, d in db.list(col) if secs(d.get(field)) > secs(cursor)]
    else:
        parent, name = col.rsplit("/", 1)
        body = {"structuredQuery": {"from": [{"collectionId": name}], "limit": 200,
                                    "where": {"fieldFilter": {"field": {"fieldPath": field}, "op": "GREATER_THAN", "value": {"timestampValue": cursor}}},
                                    "orderBy": [{"field": {"fieldPath": field}, "direction": "ASCENDING"}]}}
        rows = [(d["document"]["name"].rsplit("/", 1)[1], {k: ST._dec(v) for k, v in d["document"].get("fields", {}).items()})
                for d in (db._req("POST", "%s/%s:runQuery" % (db.base, parent), body) or []) if "document" in d]
    return sorted(rows, key=lambda r: secs(r[1].get(field)))


def names(db, col):
    """Each client's link id and name, and nothing else: their records also hold logos, too big to fetch all day."""
    if isinstance(db, ST.LocalStore):
        rows = db.list(col)
    else:
        body = {"structuredQuery": {"from": [{"collectionId": col}], "select": {"fields": [{"fieldPath": "clientName"}, {"fieldPath": "abbr"}]}}}
        rows = [(d["document"]["name"].rsplit("/", 1)[1], {k: ST._dec(v) for k, v in d["document"].get("fields", {}).items()})
                for d in (db._req("POST", db.base + ":runQuery", body) or []) if "document" in d]
    return [(i, d.get("clientName") or d.get("abbr") or "A client") for i, d in rows]


# ---------------------------------------------------------------- what the messages say
ASK = re.compile(r"^Asked to (put it up on|take it down from|add it to|take it out of) (.+)$")
CANCEL = re.compile(r"^Cancelled the (.+) request$")
DONE = re.compile(r"^(Now live on|Taken down from|Added to|Removed from) (.+)$")
NEW = re.compile(r"^(Added the property|Marked it coming soon)")


def say(texts):
    """A property's change lines, joined up: four clicks on four sites become one sentence. Undone clicks drop out."""
    asks, rest = [], []
    for t in texts:
        a, c = ASK.match(t), CANCEL.match(t)
        if a:
            asks = [x for x in asks if x[1] != a[2]] + [(a[1], a[2])]
        elif c and any(x[1] == c[1] for x in asks):
            asks = [x for x in asks if x[1] != c[1]]
        elif t not in rest:
            rest.append(t)
    verbs = []
    for v, _ in asks:
        if v not in verbs:
            verbs.append(v)
    out = rest + ["Asked to %s %s" % (v, and_list([s for w, s in asks if w == v])) for v in verbs]
    return ". ".join(out) + "." if out else ""


def details(p):
    """What the team needs to know about a new property or one that's coming up."""
    done = (p.get("servicesDone") or "").split("|")
    need = [s for s in p.get("services") or [] if s not in done]
    bits = []
    if nice_date(p.get("availOn")):
        bits.append("Available " + nice_date(p["availOn"]))
    if need:
        bits.append("Wants " + and_list([s.lower() for s in need]))
    if p.get("newPhotos") == "Yes":
        bits.append("Needs new photos")
    return " ".join(b + "." for b in bits)


def listing_message(client, rows, prop_of):
    """(text, property ids) for one client's listing changes, or (None, []) when they all cancelled out."""
    order, by = [], {}
    for _, d in rows:
        if d.get("prop") not in by:
            order.append(d.get("prop"))
        by.setdefault(d.get("prop"), []).append(d)
    lines, ids = [], []
    for pid in order:
        said = say([d.get("text") or "" for d in by[pid]])
        if not said:
            continue
        extra = ""
        if any(NEW.match(d.get("text") or "") or "services wanted" in (d.get("text") or "") for d in by[pid]):
            extra = details(prop_of(pid) or {})
            if "available" in said:
                extra = re.sub(r"^Available [^.]+\. ?", "", extra)
        lines.append("• *%s*: %s" % (esc(by[pid][-1].get("propName")), " ".join(x for x in (esc(said, 500), esc(extra, 400)) if x)))
        ids.append(pid)
    if not lines:
        return None, []
    who = and_list(sorted({esc(d.get("by"), 60) for _, d in rows if d.get("by")}) or ["the client"])
    return "*%s* listing request from %s\n%s\n<%slistings.html|Open Property Listings>" % (esc(client), who, "\n".join(lines), HUB), ids


def ticket_message(client, t):
    meta = " · ".join(esc(x, 120) for x in (t.get("type"), t.get("page"), t.get("urgency")) if x)
    return "*%s* website request #%s\n*%s*%s\n<%stickets.html|Open Website Tickets>" % (esc(client), t.get("num"), esc(t.get("title"), 140), "\n" + meta if meta else "", HUB)


# ---------------------------------------------------------------- the job
class Alerts:
    def __init__(self, db, post, state_file, clock=time.time):
        self.db, self.post, self.file, self.clock = db, post, state_file, clock
        self.clients = {}
        try:
            self.state = json.load(open(state_file))
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault("cursor", {})     # "<collection>|<field>" -> last time handled
        self.state.setdefault("threads", {})    # property or ticket -> the message it was posted in
        self.state.setdefault("start", iso(clock()))   # nothing from before the first run is ever posted
        self.save()

    def save(self):
        old = self.clock() - 90 * 86400
        self.state["threads"] = {k: v for k, v in self.state["threads"].items() if v.get("at", 0) > old}
        os.makedirs(os.path.dirname(self.file), exist_ok=True)
        tmp = self.file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.file)

    def fresh(self, col, field):
        key = "%s|%s" % (col, field)
        return key, since(self.db, col, field, self.state["cursor"].get(key) or self.state["start"])

    def handled(self, key, at):
        """Saved straight after each post, so a restart never repeats a message."""
        self.state["cursor"][key] = at
        self.save()

    def remember(self, name, sent):
        self.state["threads"][name] = {"channel": sent.get("channel"), "ts": sent.get("ts"), "at": self.clock()}

    def listings(self, token, client, channel):
        col = "listingPortals/%s/changes" % token
        key, rows = self.fresh(col, "at")
        if not rows:
            return
        now, first, last = self.clock(), secs(rows[0][1]["at"]), secs(rows[-1][1]["at"])
        if now - last < SETTLE and now - first < SETTLE_MAX:
            return      # still clicking
        asked = [r for r in rows if r[1].get("side") == "client"]
        text, ids = listing_message(client, asked, lambda pid: self.db.get("listingPortals/%s/listingProps/%s" % (token, pid))) if asked else (None, [])
        if text:
            sent = self.post(text, channel)
            for pid in ids:
                self.remember("%s/%s" % (token, pid), sent)
        self.handled(key, rows[-1][1]["at"])
        # when someone at Anomaly finishes the work, say so under the request, so two people don't do it
        done = {}
        for _, d in rows:
            if d.get("side") == "team" and (DONE.match(d.get("text") or "") or (d.get("text") or "").startswith("Finished ")):
                done.setdefault((d.get("prop"), d.get("propName"), d.get("by")), []).append(d["text"])
        for (pid, name, by), texts in done.items():
            th = self.state["threads"].get("%s/%s" % (token, pid))
            if th and th.get("ts"):
                self.post("*%s*: %s. Done by %s." % (esc(name), esc(". ".join(dict.fromkeys(texts)), 400), esc(by, 60)), th["channel"], th["ts"])

    def tickets(self, token, client, channel):
        col = "ticketPortals/%s/tickets" % token
        key, rows = self.fresh(col, "createdAt")
        for i, t in rows:
            self.remember("%s/%s" % (token, i), self.post(ticket_message(client, t), channel))
            self.handled(key, t["createdAt"])
        key, rows = self.fresh(col, "lastClientAt")
        for i, t in rows:
            if t.get("awaitingTeam"):
                th = self.state["threads"].get("%s/%s" % (token, i)) or {}
                self.post("*%s* answered your question on #%s, %s\n<%stickets.html|Open Website Tickets>" % (esc(client), t.get("num"), esc(t.get("title"), 140), HUB),
                          th.get("channel") or channel, th.get("ts"))
            self.handled(key, t["lastClientAt"])

    def look(self):
        """One look at every client. One client's problem never stops the others."""
        s = self.db.get(SETTINGS) or {}
        channel, errors = (s.get("channel") or "").strip(), []
        if not channel:
            return "No channel is set yet."
        for on, col, fn in ((s.get("listings", True), "listingPortals", self.listings), (s.get("tickets", True), "ticketPortals", self.tickets)):
            if not on:
                continue
            at, known = self.clients.get(col, (0, []))
            if self.clock() - at > 600:      # a new client is picked up within ten minutes
                known = names(self.db, col)
                self.clients[col] = (self.clock(), known)
            for token, client in known:
                try:
                    fn(token, client, channel)
                except Exception as e:  # noqa: tried again next minute, from the same place
                    errors.append(str(e)[:200])
        return errors[0] if errors else ""


def slack(text, channel, thread=None):
    if os.environ.get("REQUEST_ALERTS_DRY"):
        print("--- to %s%s\n%s\n" % (channel, " (thread)" if thread else "", text), flush=True)
        return {"channel": channel, "ts": "dry"}
    return sc.slack_post(text, channel=channel, thread_ts=thread)


def hub():
    r = subprocess.run(["security", "find-generic-password", "-s", KC, "-a", "firebase_refresh", "-w"], capture_output=True, text=True)
    if r.returncode or not r.stdout.strip():
        raise SystemExit("This Mac isn't signed in to the hub yet. Sign in on Carousel Studio's settings page first.")

    def keep(token):      # Google may rotate the sign-in; keep the one copy on this Mac current
        subprocess.run(["security", "add-generic-password", "-U", "-s", KC, "-a", "firebase_refresh", "-w", token], check=True, capture_output=True)
    return ST.FirestoreUserStore(r.stdout.strip(), keep)


def main():
    db = hub()
    job = Alerts(db, slack, os.path.join(DATA, "state.json"))
    log("watching for client requests")
    told, last = 0, None
    while True:
        try:
            problem = job.look()
        except Exception as e:  # noqa: offline, or the hub is unreachable
            problem = str(e)[:200]
        if problem != last:
            log(problem or "ok")
        if problem != last or time.time() - told > 900:
            try:
                db.set(STATUS, {"at": ST.now_ms(), "error": problem})
                told = time.time()
            except Exception as e:  # noqa
                log("couldn't write status: %s" % str(e)[:200])
        last = problem
        if "--once" in sys.argv:
            return
        time.sleep(EVERY)


if __name__ == "__main__":
    main()
