#!/bin/zsh
# Content Grabber: install or update the helper on this Mac.
#   curl -fsSL https://anomalycreativeco.github.io/content-grabber/install.sh | zsh
# Puts the helper in ~/Applications/Content Grabber, fetches its two tools (FFmpeg from this site,
# yt-dlp from the yt-dlp project's GitHub releases, both checked against known checksums), and
# sets it to start by itself at login. Needs only macOS's own Python. Safe to run again.
set -e
BASE="${IGDL_BASE:-https://anomalycreativeco.github.io/content-grabber}"
DEST="$HOME/Applications/Content Grabber"
PY=/usr/bin/python3
if ! $PY -c "import sys" 2>/dev/null; then
  echo ""
  echo "Your Mac needs Apple's command line developer tools first."
  echo "A box should have appeared: click Install and wait until it says it is done."
  echo "Then paste the same line here again."
  exit 1
fi
mkdir -p "$DEST"
if [[ "$BASE" == http* ]]; then
  curl -fsSL "$BASE/server.py?t=$(date +%s)" -o "$DEST/server.py.part"
else
  cp "$BASE/server.py" "$DEST/server.py.part"
fi
$PY -c "import sys; compile(open(sys.argv[1], encoding='utf-8').read(), 'server.py', 'exec')" "$DEST/server.py.part"
mv "$DEST/server.py.part" "$DEST/server.py"
IGDL_BASE="$BASE" exec $PY "$DEST/server.py" --install
