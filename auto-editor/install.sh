#!/bin/zsh
# Install the Darkroom (Auto Editor) runner on the studio Mac (the M3). Run from the hub repo:
#   zsh auto-editor/install.sh
# Run it again after pulling a new version of the hub to update the copy.
# It copies the runner to ~/Applications (macOS keeps background apps out of the Desktop), with the
# Captioning Bot's engine beside it (the same code, not a second version), builds this app's own
# FFmpeg from the official source if this Mac doesn't have it yet, and starts the runner at login.
# It asks for no keys: those come from the Shared Connection and the Keychain, as for the Captioning Bot.
set -e
HERE="${0:A:h}"
REPO="${HERE:h}"
PY=/usr/bin/python3
APP="$HOME/Applications/Auto Editor"
DATA="$HOME/Library/Application Support/Anomaly Studio Hub/auto-editor"
mkdir -p "$APP/auto-editor" "$APP/captioning-bot" "$DATA/logs" "$HOME/Library/LaunchAgents" "$HOME/Movies/Auto Editor"

echo "1/4 Python packages (your user only)"
$PY -c "import faster_whisper, PIL, anthropic" 2>/dev/null || $PY -m pip install --user -q --upgrade faster-whisper pillow anthropic

echo "2/4 Copy to ~/Applications"
rsync -a --delete --exclude "__pycache__" --exclude "bin" "$HERE/" "$APP/auto-editor/"
rsync -a --delete --exclude "__pycache__" --exclude "bin" --exclude "ffmpeg" "$REPO/captioning-bot/" "$APP/captioning-bot/"
cp "$REPO/shared-connection/studio_connect.py" "$APP/captioning-bot/"   # the Shared Connection client
cp "$REPO/darkroom.html" "$REPO/logomark.png" "$REPO/logomark-white.png" "$APP/"

echo "3/4 FFmpeg (this app's own build; the Captioning Bot's is not touched)"
if [[ ! -x "$APP/auto-editor/bin/ffmpeg" ]]; then
  WORK=$(mktemp -d)
  zsh "$HERE/ffmpeg/build.sh" "$WORK" "$REPO/content-grabber/ffmpeg/source/ffmpeg-9.1.tar.xz" "$APP/auto-editor/bin"
  rm -rf "$WORK"
fi

echo "4/4 Start at login"
PLIST="$HOME/Library/LaunchAgents/com.anomaly.auto-editor.plist"
sed -e "s#__RUNNER__#$APP/auto-editor/runner.py#g" -e "s#__LOGS__#$DATA/logs#g" "$HERE/com.anomaly.auto-editor.plist" > "$PLIST"
launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"
sleep 4
curl -s http://localhost:8772/health && echo "\nDone. The Darkroom is running. Open it in the Studio Hub (Post > The Darkroom)."
