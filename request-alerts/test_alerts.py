#!/usr/bin/python3
"""Checks for Client Request Alerts, against files on disk and a pretend Slack. Posts nothing."""
import os
import sys
import tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import runner as R

bad = 0


def ok(name, cond, extra=""):
    global bad
    bad += not cond
    print(("PASS " if cond else "FAIL ") + name + ("" if cond else "  " + str(extra)))


T0 = 1798640000.0
now = [T0]
root = tempfile.mkdtemp()
db = R.ST.LocalStore(root + "/db")
sent, down = [], [False]


def post(text, channel, thread=None):
    if down[0]:
        raise RuntimeError("Slack is down")
    sent.append((text, channel, thread))
    return {"channel": "C1", "ts": "ts%d" % len(sent)}


def job():
    return R.Alerts(db, post, root + "/state.json", clock=lambda: now[0])


L = "listingPortals/tok1"
db.set("hub/requestAlerts", {"channel": "#test-requests"})
db.set(L, {"clientName": "Bannister Properties"})
db.set(L + "/listingProps/a", {"name": "100 Example Rd", "availOn": "2027-04-01", "services": ["Interior Photo", "Aerial Photo"], "newPhotos": "Yes"})
db.set("ticketPortals/tok2", {"clientName": "Example Client", "abbr": "EX"})
n = [0]


def change(prop, name, text, side="client", by="Sharon", at=None):
    n[0] += 1
    db.set("%s/changes/c%03d" % (L, n[0]), {"prop": prop, "propName": name, "text": text, "by": by, "side": side, "at": R.iso(now[0] if at is None else at)})


change("a", "Old one", "Asked to put it up on Crexi", at=T0 - 5000)
j = job()
j.look()
ok("nothing from before the first run", not sent, sent)

now[0] += 100
for s in ("Website", "Crexi", "CoStar"):
    change("b", "620 Timber Dr E", "Asked to take it down from " + s)
    now[0] += 5
change("b", "620 Timber Dr E", "Cancelled the Website request")
now[0] += 20
j.look()
ok("waits while they're still clicking", not sent, sent)
now[0] += 60
j.look()
ok("one message, joined up, undone click left out", len(sent) == 1 and "Asked to take it down from Crexi and CoStar." in sent[0][0] and "Website request" not in sent[0][0], sent)
ok("goes to the set channel", sent[0][1] == "#test-requests")
print(sent[0][0])
j.look()
ok("never repeats", len(sent) == 1)
j = job()
j.look()
ok("never repeats after a restart", len(sent) == 1)

now[0] += 100
change("b", "620 Timber Dr E", "Taken down from Crexi", "team", "Maria")
change("b", "620 Timber Dr E", "Taken down from CoStar", "team", "Maria")
change("b", "620 Timber Dr E", "Updated the details", "team", "Maria")
now[0] += 90
j.look()
ok("done goes in the same thread, once", len(sent) == 2 and sent[1][2] == "ts1" and "Taken down from Crexi. Taken down from CoStar. Done by Maria." in sent[1][0], sent[1:])
print(sent[1][0])

now[0] += 100
change("c", "Never asked St", "Now live on Crexi", "team", "Maria")
change("d", "Flip Rd", "Asked to put it up on Crexi")
change("d", "Flip Rd", "Cancelled the Crexi request")
now[0] += 90
j.look()
ok("nothing for changes that cancel out or that nobody asked for", len(sent) == 2, sent[2:])

now[0] += 100
change("a", "100 Example Rd", "Added the property to Coming up")
now[0] += 90
j.look()
ok("new property carries its date and photo needs", "Available Apr 1, 2027. Wants interior photo and aerial photo. Needs new photos." in sent[-1][0], sent[-1])
print(sent[-1][0])
now[0] += 100
change("a", "100 Example Rd", "Marked it coming soon, available Apr 1, 2027")
now[0] += 90
j.look()
ok("date isn't said twice", sent[-1][0].count("Apr 1, 2027") == 1, sent[-1])

now[0] += 100
change("e", "<!channel> *x* <https://bad.example|click>", "Changed status to Leased", by="<@U1>")
now[0] += 90
j.look()
ok("client text can't ping or link", "<!" not in sent[-1][0] and "<@" not in sent[-1][0] and "<https://bad" not in sent[-1][0], sent[-1])

# private properties
k = len(sent)
db.set(L + "/listingPrivate/p", {"name": "99 Secret Rd", "status": "Coming soon", "createdAt": R.iso(now[0])})
now[0] += 400
j.look()
src = open(R.__file__).read().split('"""', 2)[2]
ok("private property: no message, and the code never reads it", len(sent) == k and "listingPrivate" not in src)

# Slack down, then back
now[0] += 100
change("b", "620 Timber Dr E", "Changed status to Leased")
now[0] += 90
down[0] = True
problem = j.look()
ok("Slack trouble is reported", "Slack is down" in problem, problem)
down[0] = False
j.look()
ok("and the message still goes out after", len(sent) == k + 1 and "Leased" in sent[-1][0])

# someone who keeps clicking
k = len(sent)
for _ in range(11):
    now[0] += 30
    change("b", "620 Timber Dr E", "Changed status to Sold")
    j.look()
ok("a long session isn't held past five minutes", len(sent) > k)

# website tickets
now[0] += 400
j.look()
k = len(sent)
tk = {"num": 12, "title": "Swap the homepage photo", "type": "Change a photo", "page": "/home", "urgency": "This week", "status": "submitted", "awaitingTeam": False, "createdAt": R.iso(now[0])}
db.set("ticketPortals/tok2/tickets/12", tk)
db.set("ticketPortals/tok2/tickets/12/private/contact", {"name": "Pat Client", "email": "pat@example.com"})
j.look()
ok("website request posts right away", len(sent) == k + 1 and "website request #12" in sent[-1][0] and "Swap the homepage photo" in sent[-1][0], sent[k:])
ok("no contact details in Slack", "pat@" not in sent[-1][0] and "Pat Client" not in sent[-1][0])
print(sent[-1][0])
now[0] += 500
db.update("ticketPortals/tok2/tickets/12", {"awaitingTeam": True, "lastClientAt": R.iso(now[0])})
j.look()
j.look()
ok("their answer goes in its thread, once", len(sent) == k + 2 and sent[-1][2] == "ts%d" % (k + 1) and "answered your question on #12" in sent[-1][0], sent[k + 1:])

# switches
db.set("hub/requestAlerts", {"channel": "#test-requests", "tickets": False})
now[0] += 100
db.set("ticketPortals/tok2/tickets/13", dict(tk, num=13, createdAt=R.iso(now[0])))
j.look()
ok("website requests can be switched off", len(sent) == k + 2)
db.set("hub/requestAlerts", {})
ok("no channel, no posts", j.look() == "No channel is set yet.")
ok("time text of different lengths compares right", R.secs("2026-12-30T15:00:00.5Z") > R.secs("2026-12-30T15:00:00Z"))
print("\n%s" % ("ALL PASSED" if not bad else "%d FAILED" % bad))
sys.exit(bool(bad))
