#!/usr/bin/python3
"""Studio Connections service: runs on each studio Mac at login.

- Publishes this Mac to the hub (studioMacs/<id>): its name, its public key, and which connections
  are ready (never the keys themselves).
- Picks up what the hub sealed for this Mac (studioMacs/<id>/inbox): keys typed in the hub's
  Connections panel and Frame.io sign-in codes, opens them with this Mac's private key, saves them
  to the Keychain, deletes the message and re-checks.
- A small page at http://localhost:8760 for the one thing that must happen on the Mac itself:
  signing it in to the Studio Hub with Google (owner account). Keys can also be pasted there.

  /usr/bin/python3 studio-connections/service.py           run
  /usr/bin/python3 studio-connections/service.py --status  print what's ready and exit
"""
import json
import os
import sys
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "carousel-studio")]   # store.py: next to us when installed
import connections as C  # noqa: E402
import store as ST  # noqa: E402

PORT = int(os.environ.get("STUDIO_CONNECTIONS_PORT", "8760"))
APPS = {"mls": "~/Applications/MLS Studio", "carousels": "~/Applications/Carousel Studio"}
LOG = []
STATE = {"store": None, "checks": {}, "checked": 0, "last": None, "error": None}


def log(msg):
    line = time.strftime("%H:%M:%S ") + msg
    LOG.append(line)
    del LOG[:-200]
    print(line, flush=True)


def now_ms():
    return int(time.time() * 1000)


def store():
    """Firestore as the Google account this Mac signed in with. None until it has signed in."""
    if os.environ.get("STUDIO_CONNECTIONS_LOCALDB"):            # tests: a folder of JSON files instead
        STATE["store"] = STATE["store"] or ST.LocalStore(os.environ["STUDIO_CONNECTIONS_LOCALDB"])
        return STATE["store"]
    refresh = C.kc_get("firebase_refresh")
    if not refresh:
        STATE["store"] = None
        return None
    s = STATE["store"]
    if s is None or s.refresh != refresh:
        s = ST.FirestoreUserStore(refresh, lambda t: C.kc_set("firebase_refresh", t))
        STATE["store"] = s
    return s


def recheck():
    STATE["checks"] = C.check_all(STATE["store"])
    STATE["checked"] = time.time()


def publish(db):
    m = C.mac()
    db.set("studioMacs/" + m["id"], {
        "name": m["name"], "at": now_ms(), "version": C.VERSION, "publicKey": C.public_key(),
        "frameioClientId": C.frameio_client_id(), "connections": STATE["checks"],
        "apps": {k: os.path.isdir(os.path.expanduser(p)) for k, p in APPS.items()},
        "last": STATE["last"], "signedInAs": getattr(db, "email", None) or C.config().get("firebase_email") or ""})


def handle_inbox(db):
    m = C.mac()
    changed = False
    for mid, msg in db.list("studioMacs/%s/inbox" % m["id"]):
        name = None
        try:
            if msg.get("kind") == "check":
                name = "check"
            else:
                box = C.open_sealed(msg.get("box") or {})
                name = box.get("name")
                if box.get("mac") != m["id"]:
                    raise C.ConnectionError_("This was sealed for a different Mac.")
                if abs(now_ms() - int(box.get("at") or 0)) > 24 * 3600 * 1000:
                    raise C.ConnectionError_("This was sent more than a day ago. Send it again.")
                if name == "frameio_code":
                    C.frameio_exchange(box["value"])
                elif name in C.SECRETS or name in C.PLAIN:
                    C.set_value(name, (box.get("value") or "").strip())
                else:
                    raise C.ConnectionError_("Unknown setting %r" % name)
            STATE["last"] = {"name": name, "ok": True, "by": msg.get("by", ""), "at": now_ms()}
            log("updated %s (from %s)" % (name, msg.get("by", "hub")))
        except Exception as e:  # noqa
            STATE["last"] = {"name": name or msg.get("label") or "message", "ok": False, "error": str(e)[:300],
                             "by": msg.get("by", ""), "at": now_ms()}
            log("couldn't apply %s: %s" % (name or "message", e))
        db.delete("studioMacs/%s/inbox/%s" % (m["id"], mid))
        changed = True
    return changed


def loop():
    moved = C.migrate()
    if moved:
        log("moved in from the apps: " + ", ".join(moved))
    m = C.mac()
    log("Studio Connections %s on %s (%s)" % (C.VERSION, m["name"], m["id"]))
    C.public_key()
    last_pub = 0
    while True:
        try:
            if time.time() - STATE["checked"] > 600:
                recheck()
                last_pub = 0
            db = store()
            if db:
                if handle_inbox(db):
                    recheck()
                    last_pub = 0
                if time.time() - last_pub > 60:
                    publish(db)
                    last_pub = time.time()
            STATE["error"] = None
        except Exception as e:  # noqa
            if STATE["error"] != str(e):
                log("problem: %s" % e)
                traceback.print_exc()
            STATE["error"] = str(e)
        time.sleep(4)


# ---------------------------------------------------------------- the local page
PAGE = r"""<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Studio Connections</title>
<style>
body{margin:0;background:#0b0c0c;color:#eef1f1;font:16px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text",sans-serif}
main{max-width:720px;margin:0 auto;padding:40px 24px}
h1{font-size:30px;margin:0 0 4px}.sub{color:#9aa3a3;margin:0 0 24px}
.card{background:#161818;border-radius:16px;padding:20px 22px;margin:0 0 16px}
h2{font-size:18px;margin:0 0 12px}
.row{display:flex;align-items:center;gap:12px;padding:10px 0;border-top:1px solid #222}
.row:first-of-type{border-top:0}.row b{min-width:110px}.muted{color:#9aa3a3}
.dot{width:10px;height:10px;border-radius:50%;background:#555;flex:none}.dot.ok{background:#5bd08a}.dot.bad{background:#e7735b}
label{display:block;font-weight:600;margin:14px 0 6px}
input{width:100%;box-sizing:border-box;background:#0f1111;border:1px solid #2a2d2d;border-radius:10px;color:#eef1f1;padding:11px 12px;font:15px ui-monospace,Menlo,monospace}
button{background:#F7C531;color:#111;border:0;border-radius:999px;padding:10px 18px;font-weight:700;font-size:15px;cursor:pointer}
button.ghost{background:#222;color:#eef1f1}
pre{background:#0f1111;border-radius:10px;padding:12px;max-height:220px;overflow:auto;font-size:12.5px;color:#b8c0c0;white-space:pre-wrap}
a{color:#F7C531}
</style></head><body><main>
<h1>Studio Connections</h1>
<p class=sub id=sub>Loading…</p>
<div class=card><h2>This Mac</h2><div id=conn></div>
<p class="muted" style="margin:12px 0 0">Keys and the Frame.io sign-in are managed from any computer in the <a href="https://anomalycreativeco.github.io/#connections" target=_blank>Studio Hub → gear → Connections</a>. They reach this Mac encrypted to it, and stay in its Keychain.</p></div>
<div class=card><h2>Studio Hub sign-in</h2>
<p class=muted style="margin:0 0 12px">Once per Mac, here on the Mac itself. Use an owner account (info@ or daniel@).</p>
<button id=gsign>Sign in with Google</button> <span id=gmsg class=muted></span></div>
<div class=card><h2>Paste a key here instead</h2>
<p class=muted style="margin:0">Leave a box empty to keep what's there.</p>
<label>Claude API key</label><input id=anthropic_api_key autocomplete=off>
<label>Slack bot token (xoxb-…)</label><input id=slack_bot_token autocomplete=off>
<label>Frame.io client ID</label><input id=frameio_client_id autocomplete=off>
<label>Frame.io client secret</label><input id=frameio_client_secret autocomplete=off>
<p style="margin:16px 0 0"><button id=save>Save</button> <span id=msg class=muted></span></p></div>
<div class=card><h2>Log</h2><pre id=log></pre></div>
</main>
<script>
const $=s=>document.querySelector(s),H={'Content-Type':'application/json','X-Studio-Connections':'1'};
const NAMES={hub:'Studio Hub',claude:'Claude',frameio:'Frame.io',slack:'Slack'};
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
async function load(){
  const r=await fetch('/api/status',{headers:H});if(!r.ok)return;const s=await r.json();
  $('#sub').textContent=`${s.mac.name} · Studio Connections ${s.version}`+(s.error?` · ${s.error}`:'');
  $('#conn').innerHTML=Object.keys(NAMES).map(k=>{const c=(s.checks||{})[k]||{};return `<div class=row><span class="dot ${c.ready?'ok':c.detail?'bad':''}"></span><b>${NAMES[k]}</b><span class=muted>${esc(c.detail||'Checking…')}</span></div>`;}).join('');
  $('#log').textContent=(s.log||[]).slice(-60).join('\n');
}
$('#save').onclick=async()=>{const body={};for(const k of ['anthropic_api_key','slack_bot_token','frameio_client_id','frameio_client_secret']){const v=$('#'+k).value.trim();if(v)body[k]=v;}
  const r=await fetch('/api/set',{method:'POST',headers:H,body:JSON.stringify(body)});
  $('#msg').textContent=r.ok?'Saved. Checking…':'Could not save';document.querySelectorAll('input').forEach(i=>i.value='');setTimeout(load,2500);};
load();setInterval(load,4000);
</script>
<script type=module>
import {initializeApp} from "https://www.gstatic.com/firebasejs/10.12.2/firebase-app.js";
import {getAuth,signInWithPopup,GoogleAuthProvider} from "https://www.gstatic.com/firebasejs/10.12.2/firebase-auth.js";
const app=initializeApp({apiKey:"AIzaSyDqSNiF9EP_rV2rDRo1lf7IFqrKVPQ6tgw",authDomain:"anomaly-post-pipeline.firebaseapp.com",projectId:"anomaly-post-pipeline",appId:"1:657647176747:web:cee710794e2b04a3572e6e"});
const auth=getAuth(app),m=document.querySelector('#gmsg');
document.querySelector('#gsign').onclick=async()=>{
  try{const u=(await signInWithPopup(auth,new GoogleAuthProvider())).user;
    if(!/@anomalycreativestudio[.]com$/i.test(u.email||'')){m.textContent='Use a studio account.';return;}
    const r=await fetch('/api/hub-signin',{method:'POST',headers:{'Content-Type':'application/json','X-Studio-Connections':'1'},body:JSON.stringify({refresh:u.refreshToken,email:u.email})});
    m.textContent=r.ok?'Signed in as '+u.email:'Could not save the sign-in';
  }catch(e){m.textContent='Sign-in failed: '+(e.code||e.message);}
};
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = (json.dumps(body) if ctype == "application/json" else body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _guard(self):
        """Only this page on this Mac: a custom header (another site can't send it without asking first,
        and nothing here answers that) and a localhost Host (no DNS-rebinding tricks)."""
        host = (self.headers.get("Host") or "").split(":")[0]
        if self.headers.get("X-Studio-Connections") != "1" or host not in ("localhost", "127.0.0.1"):
            self._send(403, {"error": "forbidden"})
            return False
        return True

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/":
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if u.path == "/api/status":
            if not self._guard():
                return
            return self._send(200, {"version": C.VERSION, "mac": C.mac(), "checks": STATE["checks"],
                                    "error": STATE["error"], "log": LOG[-80:]})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._guard():
            return
        u = urllib.parse.urlparse(self.path)
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if u.path == "/api/set":
            for k, v in body.items():
                if (k in C.SECRETS or k in C.PLAIN) and isinstance(v, str) and v.strip():
                    C.set_value(k, v.strip())
                    log("updated %s (on this Mac)" % k)
            STATE["checked"] = 0
            return self._send(200, {"ok": True})
        if u.path == "/api/hub-signin":
            if body.get("refresh") and str(body.get("email", "")).lower().endswith("@anomalycreativestudio.com"):
                C.kc_set("firebase_refresh", body["refresh"])
                C.update_config(firebase_email=body["email"])
                STATE["store"], STATE["checked"] = None, 0
                log("signed in to the hub as " + body["email"])
                return self._send(200, {"ok": True})
            return self._send(400, {"error": "studio account needed"})
        self._send(404, {"error": "not found"})


def main():
    if "--status" in sys.argv:
        C.migrate()
        print(json.dumps({"mac": C.mac(), "checks": C.check_all(store())}, indent=1))
        return
    threading.Thread(target=loop, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    log("page at http://localhost:%d" % PORT)
    srv.serve_forever()


if __name__ == "__main__":
    main()
