#!/bin/zsh
# Content Grabber release check. Run before every commit that changes the helper:
#   zsh content-grabber/release.sh "One line on what changed, written for the team"
# The version lives in ONE place (APP_VERSION in server.py). This script refuses to go on if the
# helper changed without a version bump or does not parse, then writes version.json from it:
# the version, the note, and the checksum of every file a Mac downloads. Every installed helper and
# the hub page read version.json from the hub site, so a release without it reaches nobody.
set -e
cd "${0:A:h}"
# The yt-dlp release new installs start from (helpers update it themselves afterwards).
# Values come from https://github.com/yt-dlp/yt-dlp/releases (file yt-dlp_macos, list SHA2-256SUMS).
YTDLP_VERSION="2026.12.12"
YTDLP_SHA256="1f5896e8d8f6a29c97ce1b9831923284cbe852d086a52b9d7286065e5bbed619"
YTDLP_BYTES=37929376

NOTE="$1"
[[ -n "$NOTE" ]] || { echo "Give a one-line note: zsh release.sh \"What changed\""; exit 1; }
V=$(sed -n 's/^APP_VERSION = "\([^"]*\)".*/\1/p' server.py)
[[ -n "$V" ]] || { echo "Could not read APP_VERSION from server.py"; exit 1; }
# Compared with what is PUBLISHED (origin/main), so work that was committed but never pushed can be re-released as is.
OLD=$(git show origin/main:content-grabber/version.json 2>/dev/null | /usr/bin/python3 -c 'import sys,json; print(json.load(sys.stdin).get("version",""))' 2>/dev/null || true)
if [[ "$OLD" == "$V" ]] && ! git diff --quiet origin/main -- server.py bin/ffmpeg 2>/dev/null; then
  echo "The helper changed but the published version is already $V. Bump APP_VERSION in server.py."; exit 1
fi
[[ -x bin/ffmpeg ]] || { echo "bin/ffmpeg is missing. Build it: zsh ffmpeg/build.sh /path/to/work"; exit 1; }
FFV=$(bin/ffmpeg -hide_banner -version | sed -n 's/^ffmpeg version \([^ ]*\).*/\1/p')
/usr/bin/python3 - "$V" "$NOTE" "$FFV" "$YTDLP_VERSION" "$YTDLP_SHA256" "$YTDLP_BYTES" <<'PY'
import hashlib, json, os, sys, time
v, note, ffv, ytv, ytsha, ytbytes = sys.argv[1:7]
compile(open("server.py", encoding="utf-8").read(), "server.py", "exec")
sha = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
out = {"version": v, "notes": note, "released": time.strftime("%Y-%m-%d"),
       "files": {"server.py": sha("server.py")},
       "tools": {"ffmpeg": {"version": ffv, "path": "bin/ffmpeg", "sha256": sha("bin/ffmpeg"), "bytes": os.path.getsize("bin/ffmpeg")},
                 "yt-dlp": {"version": ytv, "url": "https://github.com/yt-dlp/yt-dlp/releases/download/%s/yt-dlp_macos" % ytv, "sha256": ytsha, "bytes": int(ytbytes)}}}
json.dump(out, open("version.json", "w"), indent=1)
print("version.json -> %s: %s" % (v, note))
print("  ffmpeg %s  %s" % (ffv, out["tools"]["ffmpeg"]["sha256"][:16]))
print("  yt-dlp %s  %s" % (ytv, ytsha[:16]))
PY
